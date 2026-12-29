"""TallyPrime voucher/master exports with validation, preview and duplicate detection.

XML follows Tally's documented ENVELOPE / IMPORTDATA / TALLYMESSAGE import
structure and must be validated against the user's TallyPrime release before
live accounting use. Excel/CSV exports contain the same mapped data for review.
"""
import csv
import hashlib
import io
import json
from datetime import date, datetime, timezone as dt_timezone
from decimal import Decimal
from xml.sax.saxutils import escape

from openpyxl import Workbook
from sqlalchemy import select

from app.extensions import db
from app.models import (
    BusinessSettings, Expense, Payment, Purchase, Refund, Sale, SalesReturn,
    TallyExport, TallyLedgerMapping, STATUS_ACTIVE, STATUS_COMPLETED,
    utcnow,
)
from app.services import audit, gst_reports, tenancy
from app.services.errors import FormValidator, NotFoundError, ValidationError

EXPORT_KINDS = {
    "sales": "Sales vouchers",
    "purchases": "Purchase vouchers",
    "receipts": "Receipt vouchers",
    "payments": "Payment vouchers (expenses & refunds)",
    "credit-notes": "Credit note vouchers (sales returns)",
    "journals": "Journal vouchers (credit notes as journals)",
    "masters": "Ledger & stock item masters",
    "gst-summary": "GST working paper summary",
}
EXPORT_FORMATS = ("xml", "xlsx", "csv")
MAPPING_TYPES = ("party", "expense", "tax", "ledger")
GST_LEDGERS = {
    "cgst_output": "Output CGST", "sgst_output": "Output SGST", "igst_output": "Output IGST",
    "cgst_input": "Input CGST", "sgst_input": "Input SGST", "igst_input": "Input IGST",
}
MIMETYPES = {
    "xml": "application/xml; charset=utf-8",
    "csv": "text/csv; charset=utf-8",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}


def _rupees(paise: int) -> str:
    return f"{Decimal(int(paise)) / 100:.2f}"


def _tally_date(day: date) -> str:
    return day.strftime("%Y%m%d")


def _tally_qty(qty: int, unit: str) -> str:
    uqc = gst_reports.UQC.get((unit or "pc").lower(), "NOS")
    return f"{qty} {uqc}"


def _mappings(tenant_id: int, mapping_type: str | None = None) -> dict[tuple[str, str], TallyLedgerMapping]:
    stmt = select(TallyLedgerMapping).where(TallyLedgerMapping.tenant_id == tenant_id)
    if mapping_type:
        stmt = stmt.where(TallyLedgerMapping.mapping_type == mapping_type)
    rows = db.session.scalars(stmt).all()
    return {(row.mapping_type, row.source_name.lower()): row for row in rows}


def mapped_ledger(mappings, mapping_type: str, source: str | None, default: str) -> str:
    if not source:
        return default
    row = mappings.get((mapping_type, source.strip().lower()))
    return row.tally_name if row else default


def _party_name(name: str | None, fallback: str) -> str:
    cleaned = (name or "").strip()
    return cleaned if cleaned else fallback


def _validate_range(start, end):
    if type(start) is not date or type(end) is not date or start > end:
        raise ValidationError("Choose a valid export period.")
    if (end - start).days > 730:
        raise ValidationError("Export periods are limited to two years.")


# --------------------------------------------------------------------------- voucher builders

class _Voucher(dict):
    pass


def _make_voucher(vtype: str, day: date, number: str, party: str, narration: str, entries: list[dict], inventory: list[dict] | None = None, *, party_gstin: str | None = None, place_of_supply: str | None = None) -> dict:
    """entries: [{ledger, amount_paise, debit(bool)}]; inventory: [{item, sku, hsn, qty, unit, rate_paise, amount_paise, direction}]"""
    return {
        "type": vtype, "date": day, "number": number or "", "party": party,
        "party_gstin": party_gstin or "", "place_of_supply": place_of_supply or "",
        "narration": narration or "", "entries": entries, "inventory": inventory or [],
    }


def _voucher_balance_paise(voucher: dict) -> tuple[int, int]:
    debit = sum(e["amount_paise"] for e in voucher["entries"] if e["debit"])
    credit = sum(e["amount_paise"] for e in voucher["entries"] if not e["debit"])
    return debit, credit


def build_sales_vouchers(start, end, mappings) -> list[dict]:
    tenant_id = tenancy.current_tenant_id()
    sales = db.session.scalars(select(Sale).where(
        Sale.tenant_id == tenant_id, Sale.status == STATUS_COMPLETED,
        Sale.business_date >= start, Sale.business_date <= end,
    ).order_by(Sale.business_date, Sale.id)).all()
    vouchers = []
    for sale in sales:
        party = mapped_ledger(mappings, "party", sale.customer_name, _party_name(sale.customer_name, "Walk-in Customer"))
        sales_ledger = mapped_ledger(mappings, "ledger", "sales", "Sales Account")
        entries = [{"ledger": party, "amount_paise": int(sale.total_paise), "debit": True},
                   {"ledger": sales_ledger, "amount_paise": int(sale.taxable_paise), "debit": False}]
        for head, key in (("cgst_output", "cgst_paise"), ("sgst_output", "sgst_paise"), ("igst_output", "igst_paise")):
            if getattr(sale, key):
                entries.append({"ledger": mapped_ledger(mappings, "tax", head, GST_LEDGERS[head]), "amount_paise": int(getattr(sale, key)), "debit": False})
        inventory = [{
            "item": mapped_ledger(mappings, "ledger", f"item:{item.sku}", item.product_name), "sku": item.sku,
            "hsn": item.hsn_code or "", "qty": int(item.quantity), "unit": item.unit,
            "rate_paise": int(item.unit_price_paise), "amount_paise": int(item.taxable_paise), "direction": "outward",
        } for item in sale.items]
        vouchers.append(_make_voucher(
            "Sales", sale.business_date, sale.invoice_no or sale.reference, party,
            f"Sale {sale.invoice_no or sale.reference} - GST {sale.place_of_supply or ''}".strip(), entries, inventory,
            party_gstin=sale.customer_gstin, place_of_supply=sale.place_of_supply,
        ))
    return vouchers


def build_purchase_vouchers(start, end, mappings) -> list[dict]:
    tenant_id = tenancy.current_tenant_id()
    purchases = db.session.scalars(select(Purchase).where(
        Purchase.tenant_id == tenant_id, Purchase.status == STATUS_COMPLETED,
        Purchase.business_date >= start, Purchase.business_date <= end,
    ).order_by(Purchase.business_date, Purchase.id)).all()
    vouchers = []
    for purchase in purchases:
        party = mapped_ledger(mappings, "party", purchase.supplier_name, _party_name(purchase.supplier_name, "Cash Supplier"))
        purchase_ledger = mapped_ledger(mappings, "ledger", "purchase", "Purchase Account")
        entries = [{"ledger": purchase_ledger, "amount_paise": int(purchase.taxable_paise), "debit": True}]
        for head, key in (("cgst_input", "cgst_paise"), ("sgst_input", "sgst_paise"), ("igst_input", "igst_paise")):
            if getattr(purchase, key):
                entries.append({"ledger": mapped_ledger(mappings, "tax", head, GST_LEDGERS[head]), "amount_paise": int(getattr(purchase, key)), "debit": bool(purchase.itc_eligible)})
        entries.append({"ledger": party, "amount_paise": int(purchase.total_paise), "debit": False})
        inventory = [{
            "item": mapped_ledger(mappings, "ledger", f"item:{item.sku}", item.product_name), "sku": item.sku,
            "hsn": item.hsn_code or "", "qty": int(item.quantity), "unit": item.unit,
            "rate_paise": int(item.unit_cost_paise), "amount_paise": int(item.taxable_paise), "direction": "inward",
        } for item in purchase.items]
        vouchers.append(_make_voucher(
            "Purchase", purchase.business_date, purchase.supplier_invoice_number or purchase.reference, party,
            f"Purchase {purchase.reference}", entries, inventory,
            party_gstin=purchase.supplier_gstin, place_of_supply=purchase.place_of_supply,
        ))
    return vouchers


def build_receipt_vouchers(start, end, mappings) -> list[dict]:
    from app.services.clock import utc_to_local
    tenant_id = tenancy.current_tenant_id()
    settings = BusinessSettings.get(tenant_id)
    payments = db.session.scalars(select(Payment).where(
        Payment.tenant_id == tenant_id,
        Payment.status.in_(("captured", "partially_refunded", "refunded")),
        Payment.paid_at.is_not(None),
    ).order_by(Payment.paid_at, Payment.id)).all()
    bank_default = mapped_ledger(mappings, "ledger", "bank", "Bank Account")
    cash_default = mapped_ledger(mappings, "ledger", "cash", "Cash Account")
    vouchers = []
    for payment in payments:
        local_paid = utc_to_local(payment.paid_at, settings.timezone) if payment.paid_at else None
        paid_on = local_paid.date() if local_paid else (payment.paid_at.date() if payment.paid_at else None)
        if not paid_on or not (start <= paid_on <= end):
            continue
        sale = db.session.get(Sale, payment.sale_id)
        party = mapped_ledger(mappings, "party", sale.customer_name if sale else None, _party_name(sale.customer_name if sale else None, "Walk-in Customer"))
        # Cash receipts must never be posted to the bank ledger in Tally.
        debit_ledger = cash_default if (payment.provider == "cash" or (payment.method or "").lower() == "cash") else bank_default
        entries = [
            {"ledger": debit_ledger, "amount_paise": int(payment.amount_paise), "debit": True},
            {"ledger": party, "amount_paise": int(payment.amount_paise), "debit": False},
        ]
        vouchers.append(_make_voucher(
            "Receipt", paid_on, f"RCT-{payment.id}", party,
            f"Payment #{payment.id} via {payment.provider}/{payment.method or 'upi'} ref {payment.utr or payment.provider_payment_id or payment.provider_order_id or ''}".strip(),
            entries,
        ))
    return vouchers


def build_payment_vouchers(start, end, mappings) -> list[dict]:
    tenant_id = tenancy.current_tenant_id()
    bank_default = mapped_ledger(mappings, "ledger", "bank", "Bank Account")
    cash_default = mapped_ledger(mappings, "ledger", "cash", "Cash Account")
    vouchers = []
    expenses = db.session.scalars(select(Expense).where(
        Expense.tenant_id == tenant_id, Expense.status == STATUS_ACTIVE,
        Expense.business_date >= start, Expense.business_date <= end,
    ).order_by(Expense.business_date, Expense.id)).all()
    for expense in expenses:
        ledger = mapped_ledger(mappings, "expense", expense.category, expense.category)
        method = (expense.payment_method or "").lower()
        credit_ledger = bank_default if method in ("upi", "bank", "card", "netbanking", "cheque") else cash_default
        entries = [
            {"ledger": ledger, "amount_paise": int(expense.amount_paise), "debit": True},
            {"ledger": credit_ledger, "amount_paise": int(expense.amount_paise), "debit": False},
        ]
        vouchers.append(_make_voucher(
            "Payment", expense.business_date, f"EXP-{expense.id}", ledger,
            f"Expense: {expense.description or expense.category}", entries,
        ))
    refunds = db.session.scalars(select(Refund).where(
        Refund.tenant_id == tenant_id, Refund.applied_at.is_not(None),
        Refund.status.in_(("processed", "recorded_manually")),
    ).order_by(Refund.applied_at, Refund.id)).all()
    for refund in refunds:
        refund_day = refund.applied_at.date() if refund.applied_at else None
        if not refund_day or not (start <= refund_day <= end):
            continue
        payment = db.session.get(Payment, refund.payment_id)
        sale = db.session.get(Sale, payment.sale_id) if payment else None
        party = mapped_ledger(mappings, "party", sale.customer_name if sale else None, _party_name(sale.customer_name if sale else None, "Walk-in Customer"))
        credit_ledger = cash_default if (payment is not None and (payment.provider == "cash" or (payment.method or "").lower() == "cash")) else bank_default
        entries = [
            {"ledger": party, "amount_paise": int(refund.amount_paise), "debit": True},
            {"ledger": credit_ledger, "amount_paise": int(refund.amount_paise), "debit": False},
        ]
        vouchers.append(_make_voucher(
            "Payment", refund_day, f"REF-{refund.id}", party,
            f"Refund for payment #{refund.payment_id}: {refund.reason}", entries,
        ))
    vouchers.sort(key=lambda v: (v["date"], v["number"]))
    return vouchers


def build_credit_note_vouchers(start, end, mappings, *, voucher_type: str = "Credit Note") -> list[dict]:
    tenant_id = tenancy.current_tenant_id()
    returns = db.session.scalars(select(SalesReturn).where(
        SalesReturn.tenant_id == tenant_id,
        SalesReturn.business_date >= start, SalesReturn.business_date <= end,
    ).order_by(SalesReturn.business_date, SalesReturn.id)).all()
    sales_ledger = mapped_ledger(mappings, "ledger", "sales", "Sales Account")
    vouchers = []
    for row in returns:
        sale = db.session.get(Sale, row.sale_id)
        party = mapped_ledger(mappings, "party", sale.customer_name if sale else None, _party_name(sale.customer_name if sale else None, "Walk-in Customer"))
        entries = [{"ledger": sales_ledger, "amount_paise": int(row.taxable_paise), "debit": True}]
        for head, key in (("cgst_output", "cgst_paise"), ("sgst_output", "sgst_paise"), ("igst_output", "igst_paise")):
            if getattr(row, key):
                entries.append({"ledger": mapped_ledger(mappings, "tax", head, GST_LEDGERS[head]), "amount_paise": int(getattr(row, key)), "debit": True})
        entries.append({"ledger": party, "amount_paise": int(row.total_paise), "debit": False})
        inventory = [{
            "item": mapped_ledger(mappings, "ledger", f"item:{item.sku}", item.product_name), "sku": item.sku,
            "hsn": item.hsn_code or "", "qty": int(item.quantity), "unit": item.unit,
            "rate_paise": (item.taxable_paise // item.quantity) if item.quantity else 0,
            "amount_paise": int(item.taxable_paise), "direction": "inward",
        } for item in row.items]
        vouchers.append(_make_voucher(
            voucher_type, row.business_date, row.credit_note_no, party,
            f"Credit note {row.credit_note_no}: {row.reason}", entries, inventory,
            party_gstin=sale.customer_gstin if sale else None, place_of_supply=sale.place_of_supply if sale else None,
        ))
    return vouchers


def build_masters(start, end, mappings) -> dict:
    """Masters are period-independent; the period is accepted for a uniform API."""
    tenant_id = tenancy.current_tenant_id()
    settings = BusinessSettings.get(tenant_id)
    parties, expenses, tax_rows = {}, {}, []
    sales = db.session.scalars(select(Sale).where(Sale.tenant_id == tenant_id, Sale.status == STATUS_COMPLETED)).all()
    for sale in sales:
        name = _party_name(sale.customer_name, "Walk-in Customer")
        mapped = mapped_ledger(mappings, "party", sale.customer_name, name)
        parties.setdefault(mapped, {"name": mapped, "group": "Sundry Debtors", "gstin": sale.customer_gstin or "", "state": sale.place_of_supply or ""})
    purchases = db.session.scalars(select(Purchase).where(Purchase.tenant_id == tenant_id, Purchase.status == STATUS_COMPLETED)).all()
    for purchase in purchases:
        name = _party_name(purchase.supplier_name, "Cash Supplier")
        mapped = mapped_ledger(mappings, "party", purchase.supplier_name, name)
        parties.setdefault(mapped, {"name": mapped, "group": "Sundry Creditors", "gstin": purchase.supplier_gstin or "", "state": purchase.place_of_supply or ""})
    for expense in db.session.scalars(select(Expense).where(Expense.tenant_id == tenant_id, Expense.status == STATUS_ACTIVE)).all():
        mapped = mapped_ledger(mappings, "expense", expense.category, expense.category)
        expenses.setdefault(mapped, {"name": mapped, "group": "Indirect Expenses"})
    for key, default in GST_LEDGERS.items():
        group = "Duties & Taxes" if "output" in key else "Duties & Taxes"
        mapped = mapped_ledger(mappings, "tax", key, default)
        tax_rows.append({"name": mapped, "group": group})
    stock_items = {}
    from app.models import Product
    for product in db.session.scalars(select(Product).where(Product.tenant_id == tenant_id)).all():
        mapped = mapped_ledger(mappings, "ledger", f"item:{product.sku}", product.name)
        stock_items.setdefault(mapped, {
            "name": mapped, "sku": product.sku, "hsn": product.hsn_code or "", "unit": product.unit,
            "gst_rate": (product.gst_rate_bps or 0) / 100,
            "rate_paise": int(product.selling_price_paise),
        })
    ledgers = [
        {"name": mapped_ledger(mappings, "ledger", "sales", "Sales Account"), "group": "Sales Accounts"},
        {"name": mapped_ledger(mappings, "ledger", "purchase", "Purchase Account"), "group": "Purchase Accounts"},
        {"name": mapped_ledger(mappings, "ledger", "bank", "Bank Account"), "group": "Bank Accounts"},
        {"name": mapped_ledger(mappings, "ledger", "cash", "Cash Account"), "group": "Cash-in-Hand"},
        *parties.values(), *expenses.values(), *tax_rows,
    ]
    return {
        "company": settings.business_name, "gstin": settings.gstin or "", "state": settings.state_code or "",
        "ledgers": ledgers, "stock_items": list(stock_items.values()),
    }


# --------------------------------------------------------------------------- validation

def collect_data(kind: str, start: date, end: date) -> dict:
    _validate_range(start, end)
    if kind not in EXPORT_KINDS:
        raise ValidationError("Choose a valid export type.", {"kind": "Unknown export type."})
    tenant_id = tenancy.current_tenant_id()
    mappings = _mappings(tenant_id)
    vouchers: list[dict] = []
    masters = None
    if kind == "sales":
        vouchers = build_sales_vouchers(start, end, mappings)
    elif kind == "purchases":
        vouchers = build_purchase_vouchers(start, end, mappings)
    elif kind == "receipts":
        vouchers = build_receipt_vouchers(start, end, mappings)
    elif kind == "payments":
        vouchers = build_payment_vouchers(start, end, mappings)
    elif kind == "credit-notes":
        vouchers = build_credit_note_vouchers(start, end, mappings)
    elif kind == "journals":
        vouchers = build_credit_note_vouchers(start, end, mappings, voucher_type="Journal")
    elif kind == "masters":
        masters = build_masters(start, end, mappings)
    return {"kind": kind, "start": start, "end": end, "vouchers": vouchers, "masters": masters}


def validate_export(data: dict) -> dict:
    errors, warnings = [], []
    if data["kind"] == "masters":
        masters = data["masters"] or {}
        if not masters.get("ledgers"):
            warnings.append("No ledgers to export.")
        for item in masters.get("stock_items", []):
            if not item.get("hsn"):
                warnings.append(f"Stock item '{item['name']}' has no HSN code.")
        if not masters.get("company"):
            errors.append("Business name is missing in settings.")
        return {"errors": errors, "warnings": warnings}
    if data["kind"] == "gst-summary":
        return {"errors": errors, "warnings": []}
    for voucher in data["vouchers"]:
        label = f"{voucher['type']} {voucher['number'] or '(no number)'} dated {voucher['date']}"
        if not voucher["number"]:
            errors.append(f"{label}: missing voucher number.")
        if not voucher["party"]:
            errors.append(f"{label}: missing party ledger.")
        debit, credit = _voucher_balance_paise(voucher)
        if debit != credit:
            errors.append(f"{label}: voucher does not balance (debit {_rupees(debit)}, credit {_rupees(credit)}).")
        if not voucher["entries"]:
            errors.append(f"{label}: no ledger entries.")
        for inv in voucher["inventory"]:
            if inv["qty"] <= 0:
                errors.append(f"{label}: inventory quantity must be positive for {inv['item']}.")
            if not inv["hsn"]:
                warnings.append(f"{label}: {inv['item']} has no HSN code.")
        if voucher["type"] in ("Sales", "Credit Note", "Journal") and not voucher.get("party_gstin") and voucher["type"] != "Journal":
            warnings.append(f"{label}: party GSTIN is blank (B2C or missing GSTIN).")
    if not data["vouchers"]:
        warnings.append("No transactions found for this period and export type.")
    return {"errors": errors, "warnings": warnings}


# --------------------------------------------------------------------------- renderers

def _xml_header() -> str:
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            '<ENVELOPE>\n<HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER>\n<BODY>\n<IMPORTDATA>\n'
            '<REQUESTDESC><REPORTNAME>Vouchers</REPORTNAME><STATICVARIABLES>'
            '<SVCURRENTCOMPANY>{company}</SVCURRENTCOMPANY></STATICVARIABLES></REQUESTDESC>\n<REQUESTDATA>\n')


def _x(value) -> str:
    return escape(str(value if value is not None else ""))


def vouchers_xml(company: str, vouchers: list[dict], report_name: str = "Vouchers") -> str:
    parts = [_xml_header().replace("Vouchers</REPORTNAME>", f"{_x(report_name)}</REPORTNAME>").replace("{company}", _x(company))]
    for v in vouchers:
        parts.append(f'<TALLYMESSAGE xmlns:UDF="TallyUDF">\n<VOUCHER VCHTYPE="{_x(v["type"])}" ACTION="Create" OBJVIEW="Accounting Voucher View">\n')
        parts.append(f'<DATE>{_tally_date(v["date"])}</DATE>\n<VOUCHERTYPENAME>{_x(v["type"])}</VOUCHERTYPENAME>\n<VOUCHERNUMBER>{_x(v["number"])}</VOUCHERNUMBER>\n')
        if v["party"]:
            parts.append(f'<PARTYLEDGERNAME>{_x(v["party"])}</PARTYLEDGERNAME>\n')
        parts.append(f'<NARRATION>{_x(v["narration"])}</NARRATION>\n<ISINVOICE>{"Yes" if v["type"] in ("Sales", "Purchase", "Credit Note") else "No"}</ISINVOICE>\n')
        if v.get("place_of_supply"):
            parts.append(f'<PLACEOFSUPPLY>{_x(v["place_of_supply"])}</PLACEOFSUPPLY>\n')
        if v.get("party_gstin"):
            parts.append(f'<PARTYGSTIN>{_x(v["party_gstin"])}</PARTYGSTIN>\n')
        parts.append('<ALLLEADGERS.LIST>\n')
        for entry in v["entries"]:
            signed = Decimal(entry["amount_paise"]) / 100 if entry["debit"] else -(Decimal(entry["amount_paise"]) / 100)
            parts.append(
                f'<LEDGERENTRIES.LIST><LEDGERNAME>{_x(entry["ledger"])}</LEDGERNAME>'
                f'<ISDEEMEDPOSITIVE>{"Yes" if entry["debit"] else "No"}</ISDEEMEDPOSITIVE>'
                f'<AMOUNT>{signed:.2f}</AMOUNT></LEDGERENTRIES.LIST>\n'
            )
        parts.append('</ALLLEADGERS.LIST>\n')
        for inv in v["inventory"]:
            signed = Decimal(inv["amount_paise"]) / 100 if inv["direction"] == "inward" else -(Decimal(inv["amount_paise"]) / 100)
            parts.append(
                '<INVENTORYENTRIES.LIST>'
                f'<STOCKITEMNAME>{_x(inv["item"])}</STOCKITEMNAME>'
                f'<ISDEEMEDPOSITIVE>{"Yes" if inv["direction"] == "inward" else "No"}</ISDEEMEDPOSITIVE>'
                f'<RATE>{Decimal(inv["rate_paise"]) / 100:.2f}</RATE>'
                f'<QTY>{_x(_tally_qty(inv["qty"], inv["unit"]))}</QTY>'
                f'<AMOUNT>{signed:.2f}</AMOUNT>'
                f'<ACCOUNTINGALLOCATIONS.LIST><LEDGERNAME>{_x(mapped_sales_or_purchase_ledger(v))}</LEDGERNAME>'
                f'<ISDEEMEDPOSITIVE>{"Yes" if inv["direction"] == "inward" else "No"}</ISDEEMEDPOSITIVE>'
                f'<AMOUNT>{signed:.2f}</AMOUNT></ACCOUNTINGALLOCATIONS.LIST>'
                '</INVENTORYENTRIES.LIST>\n'
            )
        parts.append('</VOUCHER>\n</TALLYMESSAGE>\n')
    parts.append('</REQUESTDATA>\n</IMPORTDATA>\n</BODY>\n</ENVELOPE>\n')
    return "".join(parts)


def mapped_sales_or_purchase_ledger(voucher: dict) -> str:
    for entry in voucher["entries"]:
        if "Sales" in entry["ledger"] or "Purchase" in entry["ledger"]:
            return entry["ledger"]
    for entry in voucher["entries"]:
        if not entry["debit"]:
            return entry["ledger"]
    return "Sales Account"


def masters_xml(masters: dict) -> str:
    parts = ['<?xml version="1.0" encoding="UTF-8"?>\n<ENVELOPE>\n<HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER>\n<BODY>\n<IMPORTDATA>\n<REQUESTDESC><REPORTNAME>All Masters</REPORTNAME><STATICVARIABLES>'
             f'<SVCURRENTCOMPANY>{_x(masters["company"])}</SVCURRENTCOMPANY></STATICVARIABLES></REQUESTDESC>\n<REQUESTDATA>\n']
    for ledger in masters["ledgers"]:
        gstin = f'<PARTYGSTIN>{_x(ledger["gstin"])}</PARTYGSTIN>' if ledger.get("gstin") else ""
        parts.append(
            f'<TALLYMESSAGE><LEDGER NAME="{_x(ledger["name"])}" ACTION="Create">'
            f'<NAME>{_x(ledger["name"])}</NAME><PARENT>{_x(ledger["group"])}</PARENT>{gstin}'
            f'<ISBILLWISEON>Yes</ISBILLWISEON></LEDGER></TALLYMESSAGE>\n'
        )
    for item in masters["stock_items"]:
        parts.append(
            f'<TALLYMESSAGE><STOCKITEM NAME="{_x(item["name"])}" ACTION="Create">'
            f'<NAME>{_x(item["name"])}</NAME><PARENT>Primary</PARENT>'
            f'<BASEUNITS>{_x(item["unit"])}</BASEUNITS>'
            f'<HSNCODE>{_x(item["hsn"])}</HSNCODE>'
            f'<GSTAPPLICABLE>{"Applicable" if item["gst_rate"] > 0 else "Not Applicable"}</GSTAPPLICABLE>'
            f'<GSTRATE>{item["gst_rate"]:.2f}</GSTRATE>'
            f'</STOCKITEM></TALLYMESSAGE>\n'
        )
    parts.append('</REQUESTDATA>\n</IMPORTDATA>\n</BODY>\n</ENVELOPE>\n')
    return "".join(parts)


def _flat_rows(data: dict) -> list[list]:
    rows = []
    if data["kind"] == "masters":
        masters = data["masters"] or {}
        for ledger in masters.get("ledgers", []):
            rows.append(["Ledger", ledger["name"], ledger["group"], ledger.get("gstin", ""), "", "", ""])
        for item in masters.get("stock_items", []):
            rows.append(["Stock Item", item["name"], item["unit"], item["hsn"], item["gst_rate"], _rupees(item["rate_paise"]), ""])
        return rows
    if data["kind"] == "gst-summary":
        s = data["gst_summary"]
        rows.append(["GSTR-3B", "Outward taxable value", _rupees(s["outward"]["taxable_value"])])
        rows.append(["GSTR-3B", "Output CGST", _rupees(s["outward"]["cgst"])])
        rows.append(["GSTR-3B", "Output SGST", _rupees(s["outward"]["sgst"])])
        rows.append(["GSTR-3B", "Output IGST", _rupees(s["outward"]["igst"])])
        rows.append(["GSTR-3B", "Eligible ITC CGST", _rupees(s["itc_eligible"]["cgst"])])
        rows.append(["GSTR-3B", "Eligible ITC SGST", _rupees(s["itc_eligible"]["sgst"])])
        rows.append(["GSTR-3B", "Eligible ITC IGST", _rupees(s["itc_eligible"]["igst"])])
        rows.append(["GSTR-3B", "Net tax payable", _rupees(s["net_tax_total"])])
        for row in s.get("hsn", []):
            rows.append(["GSTR-1 HSN", row["hsn"], f'{row["gst_rate"]}%', row["quantity"], _rupees(row["taxable_value"]), _rupees(row["cgst"]), _rupees(row["sgst"])])
        return rows
    for voucher in data["vouchers"]:
        for entry in voucher["entries"]:
            rows.append([
                voucher["type"], voucher["date"].isoformat(), voucher["number"], voucher["party"],
                entry["ledger"], _rupees(entry["amount_paise"]), "Dr" if entry["debit"] else "Cr",
            ])
        for inv in voucher["inventory"]:
            rows.append([
                voucher["type"] + " (inventory)", voucher["date"].isoformat(), voucher["number"], voucher["party"],
                inv["item"], f'{inv["qty"]} {inv["unit"]} @ {_rupees(inv["rate_paise"])}', inv["direction"],
            ])
    return rows


def render_csv(data: dict) -> bytes:
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["Voucher/Master Type", "Date", "Number/Name", "Party/Group", "Ledger/Item", "Amount/Qty-Rate", "Dr-Cr/Direction"])
    for row in _flat_rows(data):
        writer.writerow(row)
    return output.getvalue().encode("utf-8")


def render_xlsx(data: dict) -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Vouchers"
    sheet.append(["Voucher/Master Type", "Date", "Number/Name", "Party/Group", "Ledger/Item", "Amount/Qty-Rate", "Dr-Cr/Direction"])
    for row in _flat_rows(data):
        sheet.append(row)
    summary = workbook.create_sheet("Summary")
    summary.append(["Export", EXPORT_KINDS.get(data["kind"], data["kind"])])
    summary.append(["Period", f"{data['start']} to {data['end']}"])
    summary.append(["Vouchers / rows", len(data.get("vouchers") or [])])
    summary.append(["Generated by", "BizNova Tally export (validate in TallyPrime before posting)"])
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def render_content(data: dict, fmt: str) -> tuple[bytes, str]:
    company = db.session.scalar(select(BusinessSettings.business_name).where(BusinessSettings.tenant_id == tenancy.current_tenant_id())) or "BizNova"
    if fmt == "xml":
        if data["kind"] == "gst-summary":
            raise ValidationError("GST summary is a working paper; use xlsx or csv.", {"format": "XML is available for vouchers and masters only."})
        if data["kind"] == "masters":
            return masters_xml(data["masters"]).encode("utf-8"), "xml"
        return vouchers_xml(company, data["vouchers"]).encode("utf-8"), "xml"
    if fmt == "csv":
        return render_csv(data), "csv"
    if fmt == "xlsx":
        return render_xlsx(data), "xlsx"
    raise ValidationError("Choose XML, XLSX or CSV.", {"format": "Unknown format."})


# --------------------------------------------------------------------------- preview / export

def preview(kind: str, start: date, end: date) -> dict:
    data = collect_data(kind, start, end)
    if kind == "gst-summary":
        data["gst_summary"] = {**gst_reports.gstr3b_data(start, end), "hsn": gst_reports.gstr1_data(start, end)["hsn"]}
    result = validate_export(data)
    totals = {"count": len(data.get("vouchers") or []), "debit_paise": 0, "credit_paise": 0}
    total_tax = 0
    for voucher in data.get("vouchers") or []:
        debit, credit = _voucher_balance_paise(voucher)
        totals["debit_paise"] += debit
        totals["credit_paise"] += credit
        for entry in voucher["entries"]:
            if any(tag in entry["ledger"] for tag in ("CGST", "SGST", "IGST")):
                total_tax += entry["amount_paise"]
    totals["tax_paise"] = total_tax
    return {"data": data, **result, "totals": totals}


def export_tally(kind: str, fmt: str, start: date, end: date, actor) -> dict:
    if fmt not in EXPORT_FORMATS:
        raise ValidationError("Choose XML, XLSX or CSV.", {"format": "Unknown format."})
    preview_data = preview(kind, start, end)
    if preview_data["errors"]:
        raise ValidationError("Export validation failed. Fix these issues first.", {"errors": "; ".join(preview_data["errors"][:3])})
    data = preview_data["data"]
    content, extension = render_content(data, fmt)
    sha256 = hashlib.sha256(content).hexdigest()
    tenant_id = tenancy.current_tenant_id()
    duplicate_of = db.session.scalar(select(TallyExport).where(
        TallyExport.tenant_id == tenant_id, TallyExport.kind == kind,
        TallyExport.export_format == extension, TallyExport.sha256 == sha256,
    ).order_by(TallyExport.id.asc()))
    if kind == "masters":
        masters = data.get("masters") or {}
        row_count = len(masters.get("ledgers", [])) + len(masters.get("stock_items", []))
    elif kind == "gst-summary":
        row_count = len(_flat_rows(data))
    else:
        row_count = len(data.get("vouchers") or [])
    row = TallyExport(
        tenant_id=tenant_id, kind=kind, export_format=extension,
        start_date=start, end_date=end, sha256=sha256, row_count=row_count, created_by=actor.id,
    )
    db.session.add(row)
    db.session.flush()
    audit.log_event(
        "tally.exported", "tally_export", row.id,
        f"Exported {EXPORT_KINDS[kind]} as {extension.upper()} ({start} to {end})",
        details={"kind": kind, "format": extension, "sha256": sha256, "duplicate": bool(duplicate_of), "row_count": row.row_count},
        user_id=actor.id,
    )
    if duplicate_of:
        audit.log_event(
            "tally.duplicate_detected", "tally_export", row.id,
            f"Duplicate content exported for {kind} ({start} to {end}); matches export #{duplicate_of.id}",
            details={"duplicate_of": duplicate_of.id, "sha256": sha256}, user_id=actor.id,
        )
    db.session.commit()
    filename = f"biznova-{kind}-{start}-to-{end}.{extension}"
    return {
        "content": content, "extension": extension, "mimetype": MIMETYPES[extension], "filename": filename,
        "sha256": sha256, "duplicate": bool(duplicate_of), "duplicate_of": duplicate_of.id if duplicate_of else None,
        "warnings": preview_data["warnings"], "export_id": row.id, "row_count": row.row_count,
    }


def export_history(limit: int = 50) -> list[TallyExport]:
    return db.session.scalars(select(TallyExport).where(
        TallyExport.tenant_id == tenancy.current_tenant_id()
    ).order_by(TallyExport.id.desc()).limit(limit)).all()


def mapping_rows() -> list[TallyLedgerMapping]:
    return db.session.scalars(select(TallyLedgerMapping).where(
        TallyLedgerMapping.tenant_id == tenancy.current_tenant_id()
    ).order_by(TallyLedgerMapping.mapping_type, TallyLedgerMapping.source_name)).all()


def save_mapping(form, actor) -> TallyLedgerMapping:
    validator = FormValidator(form)
    mapping_type = validator.choice("mapping_type", "Mapping type", MAPPING_TYPES)
    source_name = validator.text("source_name", "Source name", required=True, max_len=120)
    tally_name = validator.text("tally_name", "Tally ledger name", required=True, max_len=120)
    validator.raise_if_errors()
    tenant_id = actor.tenant_id
    row = db.session.scalar(select(TallyLedgerMapping).where(
        TallyLedgerMapping.tenant_id == tenant_id, TallyLedgerMapping.mapping_type == mapping_type,
        db.func.lower(TallyLedgerMapping.source_name) == source_name.lower(),
    ))
    if row is None:
        row = TallyLedgerMapping(tenant_id=tenant_id, mapping_type=mapping_type, source_name=source_name, tally_name=tally_name)
        db.session.add(row)
    else:
        row.source_name = source_name
        row.tally_name = tally_name
    audit.log_event("tally.mapping_saved", "tally_mapping", None, f"Mapped {mapping_type} '{source_name}' to '{tally_name}'", user_id=actor.id)
    db.session.commit()
    return row


def delete_mapping(mapping_id: int, actor) -> None:
    row = db.session.get(TallyLedgerMapping, mapping_id)
    if row is None or row.tenant_id != actor.tenant_id:
        raise NotFoundError("Mapping not found.")
    source = row.source_name
    db.session.delete(row)
    audit.log_event("tally.mapping_deleted", "tally_mapping", mapping_id, f"Removed mapping for '{source}'", user_id=actor.id)
    db.session.commit()
