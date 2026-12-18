"""Full and partial sales returns with GST credit notes, stock restoration and audit."""
import re
from uuid import uuid4

from sqlalchemy import select

from app.extensions import db
from app.models import (
    BusinessSettings, Product, Sale, SaleItem, SalesReturn, SalesReturnItem,
    REFUND_PENDING, utcnow,
)
from app.services import audit, idempotency, inventory, tenancy
from app.services.clock import business_today
from app.services.errors import ConflictError, FormValidator, NotFoundError, ValidationError
from app.services.transactions import atomic_write

SCOPE = "sales_return.create"
_QTY_KEY = re.compile(r"^qty_([0-9]{1,18})$")


def _proportional(amount: int, qty: int, total_qty: int) -> int:
    """Half-up proportional amount for a cumulative quantity."""
    if qty <= 0 or total_qty <= 0:
        return 0
    return (int(amount) * int(qty) * 2 + int(total_qty)) // (2 * int(total_qty))


def returned_quantity_map(sale: Sale) -> dict[int, int]:
    rows = db.session.execute(
        select(SalesReturnItem.sale_item_id, db.func.coalesce(db.func.sum(SalesReturnItem.quantity), 0))
        .join(SalesReturn, SalesReturn.id == SalesReturnItem.return_id)
        .where(SalesReturn.tenant_id == sale.tenant_id, SalesReturn.sale_id == sale.id)
        .group_by(SalesReturnItem.sale_item_id)
    ).all()
    return {int(item_id): int(qty or 0) for item_id, qty in rows}


def returnable_lines(sale: Sale) -> list[dict]:
    returned = returned_quantity_map(sale)
    lines = []
    for item in sale.items:
        already = returned.get(item.id, 0)
        remaining = max(0, int(item.quantity) - already)
        lines.append({
            "item": item, "returned": already, "remaining": remaining,
            "max_taxable_paise": _proportional(item.taxable_paise, already, item.quantity),
        })
    return lines


def _credit_note_number(sales_return: SalesReturn, business_date) -> str:
    year = business_date.year if business_date.month >= 4 else business_date.year - 1
    fy = f"{str(year)[-2:]}{str(year + 1)[-2:]}"
    return f"CN-{fy}-{sales_return.id:06d}"


def _request_hash(sale: Sale, quantities: dict[int, int], reason: str, business_date) -> str:
    return idempotency.payload_hash({
        "sale_id": sale.id, "reason": reason, "business_date": str(business_date),
        "quantities": sorted(quantities.items()),
    })


@atomic_write
def create_return(sale_id: int, form, actor, idempotency_key: str | None = None) -> tuple[SalesReturn, bool]:
    tenant_id = tenancy.current_tenant_id()
    sale = db.session.get(Sale, sale_id)
    if sale is None or sale.tenant_id != tenant_id:
        raise NotFoundError("Sale not found.")
    if sale.status != "completed":
        raise ConflictError("Voided sales cannot be returned. Record a new sale if goods are resold.")

    validator = FormValidator(form)
    reason = validator.text("reason", "Return reason", required=True, max_len=300)
    if reason and len(reason) < 3:
        validator.errors["reason"] = "Please give a short reason (3+ characters)."
    date_raw = str(form.get("business_date", "") or "").strip()
    if date_raw:
        business_date = validator.date("business_date", "Return date", required=True)
    else:
        business_date = business_today(BusinessSettings.get(tenant_id).timezone)
    if business_date and business_date < sale.business_date:
        validator.errors["business_date"] = "Return date cannot be before the original sale date."

    requested: dict[int, int] = {}
    items_by_id = {item.id: item for item in sale.items}
    for key in form.keys():
        match = _QTY_KEY.fullmatch(str(key))
        if not match:
            continue
        item_id = int(match.group(1))
        raw = str(form.get(key, "") or "").strip()
        if raw in ("", "0"):
            continue
        item = items_by_id.get(item_id)
        if item is None:
            validator.errors["items"] = "One of the selected lines does not belong to this sale."
            continue
        try:
            qty = int(raw)
        except ValueError:
            validator.errors[f"qty_{item_id}"] = "Enter a whole quantity."
            continue
        if qty < 0:
            validator.errors[f"qty_{item_id}"] = "Quantity cannot be negative."
            continue
        if qty > 0:
            requested[item_id] = qty

    returned = returned_quantity_map(sale)
    for item_id, qty in requested.items():
        item = items_by_id[item_id]
        available = int(item.quantity) - returned.get(item_id, 0)
        if qty > available:
            validator.errors[f"qty_{item_id}"] = f"Only {available} {item.unit} can still be returned."
    if not validator.errors and not requested:
        validator.errors["items"] = "Enter a return quantity for at least one line."
    validator.raise_if_errors()

    key = (idempotency_key or "").strip() or uuid4().hex[:32]
    record = None
    if 8 <= len(key) <= 80:
        record, replay = idempotency.reserve(key, SCOPE, _request_hash(sale, requested, reason, business_date))
        if replay is not None:
            existing = get_return_or_404(replay["return_id"])
            db.session.commit()
            return existing, False
    try:
        # Re-read latest returned quantities inside the write lock to prevent concurrent over-return.
        returned = returned_quantity_map(sale)
        computed = []
        totals = {"taxable": 0, "cgst": 0, "sgst": 0, "igst": 0}
        for item_id, qty in sorted(requested.items()):
            item = items_by_id[item_id]
            already = returned.get(item_id, 0)
            if qty > int(item.quantity) - already:
                raise ConflictError(f"Return quantity for {item.product_name} exceeds the remaining sold quantity.")
            qty_total = int(item.quantity)
            new_cum = already + qty
            line = {"item": item, "quantity": qty}
            field_map = [("taxable", "taxable_paise"), ("cgst", "cgst_paise"), ("sgst", "sgst_paise"), ("igst", "igst_paise")]
            for short, attr in field_map:
                delta = _proportional(getattr(item, attr), new_cum, qty_total) - _proportional(getattr(item, attr), already, qty_total)
                line[attr] = max(0, delta)
                totals[short] += line[attr]
            computed.append(line)

        total = totals["taxable"] + totals["cgst"] + totals["sgst"] + totals["igst"]
        sales_return = SalesReturn(
            tenant_id=tenant_id, branch_id=sale.branch_id, sale_id=sale.id,
            credit_note_no=f"PENDING-{uuid4().hex[:16]}", business_date=business_date,
            reason=reason, taxable_paise=totals["taxable"], cgst_paise=totals["cgst"],
            sgst_paise=totals["sgst"], igst_paise=totals["igst"], total_paise=total,
            refund_status=REFUND_PENDING, amount_refunded_paise=0, created_by=actor.id,
        )
        db.session.add(sales_return)
        db.session.flush()
        sales_return.credit_note_no = _credit_note_number(sales_return, business_date)

        for line in computed:
            item = line["item"]
            db.session.add(SalesReturnItem(
                return_id=sales_return.id, sale_item_id=item.id, product_id=item.product_id,
                product_name=item.product_name, sku=item.sku, hsn_code=item.hsn_code, unit=item.unit,
                quantity=line["quantity"], gst_rate_bps=item.gst_rate_bps,
                taxable_paise=line["taxable_paise"], cgst_paise=line["cgst_paise"],
                sgst_paise=line["sgst_paise"], igst_paise=line["igst_paise"],
            ))
            product = db.session.get(Product, item.product_id)
            if product is None:
                raise NotFoundError(f"Product {item.product_name} no longer exists; cannot restore stock.")
            inventory.change_stock(
                product, line["quantity"], "sales_return",
                reference_type="sales_return", reference_id=sales_return.id,
                reason=f"Sales return {sales_return.credit_note_no}",
            )

        audit.log_event(
            "sales_return.created", "sales_return", sales_return.id,
            f"Credit note {sales_return.credit_note_no} for {sale.invoice_no or sale.reference}: "
            f"{sum(l['quantity'] for l in computed)} unit(s), {total / 100:.2f} INR",
            details={
                "sale_id": sale.id, "credit_note_no": sales_return.credit_note_no,
                "reason": reason, "total_paise": total,
                "items": [{"sale_item_id": l["item"].id, "quantity": l["quantity"]} for l in computed],
            },
            user_id=actor.id,
        )
        if record is not None:
            idempotency.finish(record, {"return_id": sales_return.id})
        db.session.commit()
        return sales_return, True
    except Exception:
        db.session.rollback()
        raise


def get_return_or_404(return_id: int) -> SalesReturn:
    row = db.session.get(SalesReturn, return_id)
    if row is None or row.tenant_id != tenancy.current_tenant_id():
        raise NotFoundError("Sales return not found.")
    return row


def list_returns(limit: int = 200) -> list[SalesReturn]:
    return db.session.scalars(
        select(SalesReturn).where(SalesReturn.tenant_id == tenancy.current_tenant_id())
        .order_by(SalesReturn.id.desc()).limit(limit)
    ).all()
