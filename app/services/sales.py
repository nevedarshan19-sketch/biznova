"""GST-aware sales: creation, listing helpers and controlled voiding."""
import re
from uuid import uuid4

from sqlalchemy import update

from app.extensions import db
from app.models import BusinessSettings, Product, Sale, SaleItem, utcnow
from app.models.transactions import (
    PAYMENT_PAID, PAYMENT_PARTIAL, PAYMENT_UNPAID, STATUS_COMPLETED, STATUS_VOIDED,
)
from app.services import audit, gst, idempotency, inventory, tenancy
from app.services.transactions import atomic_write
from app.services.errors import (
    ConflictError, FormValidator, NotFoundError, ValidationError,
)
from app.services.money import (
    MAX_TOTAL_PAISE, MAX_TRANSACTION_LINES, MAX_UNIT_PRICE_PAISE,
    MoneyError, money_input, parse_paise, parse_product_id, parse_quantity,
)

_ITEM_KEY_RE = re.compile(r"items\[([0-9]+)\]\[(product_id|variant_id|quantity|price)\]")
SCOPE = "sale.create"


def collect_items(form) -> dict[int, dict[str, str]]:
    rows: dict[int, dict[str, str]] = {}
    for key in form.keys():
        match = _ITEM_KEY_RE.fullmatch(key)
        if match:
            if len(match.group(1)) > 6:
                raise ValidationError("Invalid product line index.", {"items": "Reload this form."})
            index, field = int(match.group(1)), match.group(2)
            if field in rows.get(index, {}) or (
                hasattr(form, "getlist") and len(form.getlist(key)) != 1
            ):
                raise ValidationError("Duplicate product line fields.", {"items": "Reload this form."})
            rows.setdefault(index, {})[field] = form.get(key)
            if len(rows) > MAX_TRANSACTION_LINES:
                raise ValidationError(
                    "A transaction may contain at most 100 product lines.",
                    {"items": "Remove extra lines (maximum 100)."},
                )
        elif str(key).startswith("items["):
            raise ValidationError("Invalid product line.", {"items": "Reload this form."})
    return dict(sorted(rows.items()))


def _new_reference(business_date) -> str:
    return uuid4().hex.upper()


def _payload_hash(raw, rows: dict[int, dict[str, str]]) -> str:
    canonical = {
        "customer_name": str(raw.get("customer_name", "") or "").strip(),
        "customer_gstin": str(raw.get("customer_gstin", "") or "").strip().upper(),
        "place_of_supply": str(raw.get("place_of_supply", "") or "").strip(),
        "business_date": str(raw.get("business_date", "") or "").strip(),
        "notes": str(raw.get("notes", "") or "").strip(),
        "discount": str(raw.get("discount", "") or ""),
        "amount_paid": str(raw.get("amount_paid", "") or ""),
        "payment_method": str(raw.get("payment_method", "") or "").strip().lower(),
        "items": [
            {
                "product_id": str(row.get("product_id", "") or "").strip(),
                "variant_id": str(row.get("variant_id", "") or "").strip(),
                "quantity": str(row.get("quantity", "") or "").strip(),
                "price": "" if row.get("price") is None else str(row["price"]),
            }
            for row in rows.values()
        ],
    }
    return idempotency.payload_hash(canonical)


def _invoice_number(sale: Sale, business_date) -> str:
    settings = BusinessSettings.get(sale.tenant_id)
    prefix = re.sub(r"[^A-Za-z0-9-]", "", settings.invoice_prefix or "INV")[:8] or "INV"
    year = business_date.year if business_date.month >= 4 else business_date.year - 1
    fy = f"{str(year)[-2:]}{str(year + 1)[-2:]}"
    return f"{prefix}-{fy}-{sale.id:06d}"


def _payment_state(total: int, paid: int) -> str:
    if paid <= 0:
        return PAYMENT_UNPAID
    if paid < total:
        return PAYMENT_PARTIAL
    return PAYMENT_PAID


@atomic_write
def create_sale(raw, user_id: int | None, idempotency_key: str):
    """Create a GST sale atomically. Returns (sale, created)."""
    tenant_id = tenancy.current_tenant_id()
    branch_id = tenancy.current_branch_id()
    rows = collect_items(raw)
    request_hash = _payload_hash(raw, rows)
    record, replay = idempotency.reserve(idempotency_key, SCOPE, request_hash)
    if replay is not None:
        sale = get_sale_or_404(replay["sale_id"])
        db.session.commit()
        return sale, False

    try:
        validator = FormValidator(raw)
        customer_name = validator.text("customer_name", "Customer name", required=False, max_len=120)
        customer_gstin = validator.text("customer_gstin", "Customer GSTIN", required=False, max_len=15)
        place_raw = validator.text("place_of_supply", "Place of supply", required=False, max_len=2)
        notes = validator.text("notes", "Notes", required=False, max_len=500)
        business_date = validator.date("business_date", "Business date", required=True)
        discount = validator.money("discount", "Discount", required=False, allow_blank=True, default=0)
        paid = validator.money("amount_paid", "Amount paid", required=False, allow_blank=True, default=0)
        raw_payment_method = str(raw.get("payment_method", "") or "").strip().lower()
        payment_method = ""
        if raw_payment_method:
            payment_method = validator.choice(
                "payment_method", "Payment method", {"cash", "upi", "razorpay", "other", "bank"},
            ) or ""

        settings = BusinessSettings.get(tenant_id)
        try:
            tax_meta = gst.tax_summary(customer_gstin, settings.state_code, place_raw)
        except ValueError as exc:
            field = "customer_gstin" if "GSTIN" in str(exc) else "place_of_supply"
            validator.errors[field] = str(exc)
            tax_meta = {"gstin": None, "place_of_supply": settings.state_code or "27", "inter_state": False}

        if not rows:
            raise ValidationError(
                "Add at least one product to the sale.", {"items": "Add at least one product."}
            )

        parsed_items = []
        seen_products: set[int] = set()
        subtotal = 0
        for index, row in rows.items():
            try:
                product_id = parse_product_id(row.get("product_id"))
            except ValueError:
                validator.errors[f"items.{index}.product_id"] = "Choose a valid product."
                continue
            if product_id in seen_products:
                validator.errors[f"items.{index}.product_id"] = (
                    "This product is already on the sale. Combine the quantities into one line."
                )
                continue
            seen_products.add(product_id)

            product = db.session.get(Product, product_id)
            if product is None or product.tenant_id != tenant_id:
                validator.errors[f"items.{index}.product_id"] = "Product not found."
                continue
            if product.is_archived:
                validator.errors[f"items.{index}.product_id"] = (
                    f"{product.name} is archived and cannot be sold."
                )
                continue

            try:
                quantity = parse_quantity(row.get("quantity"), "Quantity", minimum=1)
            except ValueError as exc:
                validator.errors[f"items.{index}.quantity"] = str(exc)
                quantity = None

            price_raw = row.get("price")
            price_raw = "" if price_raw is None else str(price_raw)
            if price_raw:
                try:
                    unit_price = parse_paise(price_raw, "Unit price")
                except MoneyError as exc:
                    validator.errors[f"items.{index}.price"] = str(exc)
                    unit_price = None
            else:
                unit_price = product.selling_price_paise

            if unit_price is not None and (
                type(unit_price) is not int or not 0 <= unit_price <= MAX_UNIT_PRICE_PAISE
            ):
                validator.errors[f"items.{index}.price"] = "Unit price is outside the supported range."
                unit_price = None
            if quantity is not None and unit_price is not None:
                line_total = quantity * unit_price
                subtotal += line_total
                if subtotal > MAX_TOTAL_PAISE:
                    validator.errors["items"] = "Sale subtotal cannot exceed 10^15 paise."
                parsed_items.append(
                    {
                        "product": product,
                        "quantity": quantity,
                        "unit_price_paise": unit_price,
                        "line_total_paise": line_total,
                        "index": index,
                    }
                )

        discount_value = discount or 0
        if discount_value > subtotal:
            validator.errors["discount"] = "Discount cannot be more than the sale subtotal."
        validator.raise_if_errors()

        shares = gst.allocate_discount([item["line_total_paise"] for item in parsed_items], discount_value)
        taxable_total = cgst_total = sgst_total = igst_total = grand_total = 0
        for item, share in zip(parsed_items, shares):
            product = item["product"]
            calc = gst.calculate_line(
                item["quantity"], item["unit_price_paise"], int(product.gst_rate_bps or 0),
                bool(product.tax_inclusive), tax_meta["inter_state"], share,
            )
            item.update(calc)
            taxable_total += calc["taxable_paise"]
            cgst_total += calc["cgst_paise"]
            sgst_total += calc["sgst_paise"]
            igst_total += calc["igst_paise"]
            grand_total += calc["total_paise"]
        if grand_total > MAX_TOTAL_PAISE:
            validator.errors["items"] = "Sale total cannot exceed 10^15 paise."
            validator.raise_if_errors()
        paid_value = paid or 0
        if paid_value > grand_total:
            validator.errors["amount_paid"] = "Amount paid cannot exceed the invoice total."
            validator.raise_if_errors()
        # Cash received at the counter creates a real captured Payment row in
        # this same transaction. UPI / Razorpay / other digital methods are
        # never marked paid from this form; verification happens on the
        # Payments page. A blank method keeps the legacy settled-sale import
        # behaviour intact for API callers that do not use the method picker.
        use_cash_payment = payment_method == "cash" and paid_value > 0
        applied_paid = paid_value if (not payment_method or payment_method == "cash") else 0
        if use_cash_payment:
            applied_paid = 0

        sale = Sale(
            tenant_id=tenant_id,
            branch_id=branch_id,
            reference=_new_reference(business_date),
            customer_name=customer_name or None,
            customer_gstin=tax_meta["gstin"],
            customer_state_code=tax_meta["gstin"][:2] if tax_meta["gstin"] else None,
            place_of_supply=tax_meta["place_of_supply"],
            business_date=business_date,
            notes=notes or None,
            subtotal_paise=subtotal,
            discount_paise=discount_value,
            taxable_paise=taxable_total,
            cgst_paise=cgst_total,
            sgst_paise=sgst_total,
            igst_paise=igst_total,
            total_paise=grand_total,
            amount_paid_paise=applied_paid,
            payment_status=_payment_state(grand_total, applied_paid),
            created_by=user_id,
        )
        db.session.add(sale)
        db.session.flush()
        sale.invoice_no = _invoice_number(sale, business_date)
        db.session.flush()

        for item in parsed_items:
            product = item["product"]
            db.session.add(
                SaleItem(
                    sale_id=sale.id,
                    product_id=product.id,
                    product_name=product.name,
                    sku=product.sku,
                    hsn_code=product.hsn_code,
                    unit=product.unit,
                    quantity=item["quantity"],
                    unit_price_paise=item["unit_price_paise"],
                    line_total_paise=item["line_total_paise"],
                    discount_share_paise=item["discount_share_paise"],
                    gst_rate_bps=int(product.gst_rate_bps or 0),
                    tax_inclusive=bool(product.tax_inclusive),
                    taxable_paise=item["taxable_paise"],
                    cgst_paise=item["cgst_paise"],
                    sgst_paise=item["sgst_paise"],
                    igst_paise=item["igst_paise"],
                )
            )
            inventory.change_stock(
                product, -item["quantity"], "sale",
                reference_type="sale", reference_id=sale.id,
            )

        cash_payment = None
        if use_cash_payment:
            from app.services import payments as payment_service
            cash_payment = payment_service.add_cash_payment_record(
                sale, paid_value, payment_date=business_date, actor_id=user_id,
                idempotency_key=f"cash-{uuid4().hex}",
            )
            audit.log_event(
                "cash.payment_recorded", "payment", cash_payment.id,
                f"Recorded cash payment of {money_input(paid_value)} with sale {sale.invoice_no} ({cash_payment.provider_order_id})",
                details={
                    "sale_id": sale.id, "invoice_no": sale.invoice_no, "amount_paise": paid_value,
                    "payment_date": business_date.isoformat(), "reference": cash_payment.provider_order_id,
                    "method": "CASH", "provider": "cash", "source": "sale_form",
                },
                user_id=user_id,
            )
        audit.log_event(
            "sale.created", "sale", sale.id,
            f"Recorded sale {sale.invoice_no} for {money_input(sale.total_paise)}",
            details={
                "reference": sale.reference, "invoice_no": sale.invoice_no,
                "items": len(parsed_items), "total_paise": sale.total_paise,
                "tax_paise": sale.cgst_paise + sale.sgst_paise + sale.igst_paise,
                "payment_method": payment_method or "legacy_unrecorded",
                "cash_payment_id": cash_payment.id if cash_payment else None,
                "cash_payment_reference": cash_payment.provider_order_id if cash_payment else None,
            },
            user_id=user_id,
        )
        idempotency.finish(record, {
            "sale_id": sale.id, "reference": sale.reference, "invoice_no": sale.invoice_no,
        })
        db.session.commit()
        return sale, True
    except Exception:
        db.session.rollback()
        raise


def get_sale_or_404(sale_id: int) -> Sale:
    sale = db.session.get(Sale, sale_id)
    if sale is None or sale.tenant_id != tenancy.current_tenant_id():
        raise NotFoundError("Sale not found.")
    return sale


@atomic_write
def void_sale(sale_id: int, reason: str, user_id: int | None) -> Sale:
    reason = (reason or "").strip()
    if len(reason) < 3:
        raise ValidationError(
            "Please give a short reason for voiding this sale.",
            {"reason": "Please give a short reason (3+ characters)."},
        )
    if len(reason) > 300:
        raise ValidationError("Reason is too long.", {"reason": "Maximum 300 characters."})

    sale = get_sale_or_404(sale_id)
    if sale.status == STATUS_VOIDED:
        raise ConflictError("This sale has already been voided.")
    if sale.returns:
        raise ConflictError("Sales with recorded returns must be handled through returns, not voided.")
    if sale.amount_paid_paise > 0 or any(p.status in ("captured", "pending", "created") for p in sale.payments):
        raise ConflictError("Reverse or remove recorded payments before voiding this sale.")

    try:
        result = db.session.execute(
            update(Sale)
            .where(
                Sale.id == sale.id, Sale.tenant_id == tenancy.current_tenant_id(),
                Sale.status == STATUS_COMPLETED,
            )
            .values(status=STATUS_VOIDED, voided_at=utcnow(), void_reason=reason)
        )
        if result.rowcount != 1:
            raise ConflictError("This sale has already been voided.")

        sale = get_sale_or_404(sale_id)
        db.session.expire(sale, ["status", "voided_at", "void_reason"])

        for item in sale.items:
            product = db.session.get(Product, item.product_id)
            if product is None:
                raise NotFoundError(
                    f"Product for line '{item.product_name}' no longer exists; cannot restore stock."
                )
            inventory.change_stock(
                product, item.quantity, "sale_void",
                reference_type="sale", reference_id=sale.id, reason=reason,
            )

        audit.log_event(
            "sale.voided", "sale", sale.id, f"Voided sale {sale.invoice_no or sale.reference}",
            details={"reference": sale.reference, "reason": reason}, user_id=user_id,
        )
        db.session.commit()
        return sale
    except Exception:
        db.session.rollback()
        raise
