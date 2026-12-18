"""GSTR-1 / GSTR-3B preparation from stored transactions (never files returns).

Values are computed from completed sales/purchases and credit notes for the
selected period. Output is a working paper for review by a tax professional;
it is not submitted to any GST portal.
"""
from collections import defaultdict
from datetime import date

from sqlalchemy import select

from app.extensions import db
from app.models import (
    BusinessSettings, Product, Purchase, Sale, SalesReturn, Expense,
    STATUS_ACTIVE, STATUS_COMPLETED, STATUS_VOIDED,
)
from app.services import tenancy
from app.services.errors import ValidationError

UQC = {"pc": "PCS", "pcs": "PCS", "piece": "PCS", "kg": "KGS", "g": "GMS", "l": "LTR", "ltr": "LTR", "m": "MTR", "box": "BOX", "pack": "PAC", "dozen": "DZN"}


def _clean_range(start: date, end: date):
    if type(start) is not date or type(end) is not date or start > end:
        raise ValidationError("Choose a valid GST period.")
    return start, end


def _sales(start, end, *, include_voided=False):
    stmt = select(Sale).where(Sale.tenant_id == tenancy.current_tenant_id(), Sale.business_date >= start, Sale.business_date <= end)
    stmt = stmt.where(Sale.status.in_([STATUS_COMPLETED, STATUS_VOIDED] if include_voided else [STATUS_COMPLETED]))
    return db.session.scalars(stmt.order_by(Sale.business_date, Sale.id)).all()


def _purchases(start, end):
    return db.session.scalars(select(Purchase).where(
        Purchase.tenant_id == tenancy.current_tenant_id(), Purchase.status == STATUS_COMPLETED,
        Purchase.business_date >= start, Purchase.business_date <= end,
    ).order_by(Purchase.business_date, Purchase.id)).all()


def _returns(start, end):
    return db.session.scalars(select(SalesReturn).where(
        SalesReturn.tenant_id == tenancy.current_tenant_id(),
        SalesReturn.business_date >= start, SalesReturn.business_date <= end,
    ).order_by(SalesReturn.business_date, SalesReturn.id)).all()


def _tax_totals(items_or_lines, *, attr_prefix=""):
    totals = {"taxable": 0, "cgst": 0, "sgst": 0, "igst": 0}
    for item in items_or_lines:
        for key in totals:
            totals[key] += int(getattr(item, f"{key}_paise") or 0)
    return totals


def gstr1_data(start: date, end: date) -> dict:
    start, end = _clean_range(start, end)
    settings = BusinessSettings.get(tenancy.current_tenant_id())
    sales = _sales(start, end)
    all_sales = _sales(start, end, include_voided=True)
    returns = _returns(start, end)
    b2b, b2cs_agg, hsn_agg, credit_notes, warnings = [], defaultdict(lambda: {"taxable": 0, "cgst": 0, "sgst": 0, "igst": 0}), defaultdict(lambda: {"qty": 0, "taxable": 0, "cgst": 0, "sgst": 0, "igst": 0}), [], []
    totals = {"taxable": 0, "cgst": 0, "sgst": 0, "igst": 0}

    if not settings.gstin:
        warnings.append({"type": "business_gstin_missing", "message": "Business GSTIN is not set in settings; add it before filing."})

    for sale in sales:
        if not sale.invoice_no:
            warnings.append({"type": "invoice_number_missing", "message": f"Sale #{sale.id} has no invoice number."})
        invoice_tax = {"taxable": int(sale.taxable_paise), "cgst": int(sale.cgst_paise), "sgst": int(sale.sgst_paise), "igst": int(sale.igst_paise)}
        for key in totals:
            totals[key] += invoice_tax[key]
        if sale.customer_gstin:
            b2b.append({
                "invoice_no": sale.invoice_no or sale.reference, "invoice_date": sale.business_date.isoformat(),
                "customer_gstin": sale.customer_gstin, "customer_name": sale.customer_name or "Unnamed recipient",
                "place_of_supply": sale.place_of_supply or settings.state_code,
                "invoice_value": int(sale.total_paise), "taxable_value": invoice_tax["taxable"],
                "cgst": invoice_tax["cgst"], "sgst": invoice_tax["sgst"], "igst": invoice_tax["igst"],
                "items": [
                    {"description": i.product_name, "hsn": i.hsn_code or "", "quantity": i.quantity, "unit": i.unit,
                     "taxable_value": i.taxable_paise, "gst_rate": i.gst_rate_bps / 100, "cgst": i.cgst_paise, "sgst": i.sgst_paise, "igst": i.igst_paise}
                    for i in sale.items
                ],
            })
        for item in sale.items:
            if not item.hsn_code:
                warnings.append({"type": "hsn_missing", "message": f"Invoice {sale.invoice_no or sale.reference}: {item.product_name} has no HSN code."})
            key = (item.hsn_code or "NA", int(item.gst_rate_bps or 0), (UQC.get((item.unit or "").lower(), "OTH")))
            bucket = hsn_agg[key]
            bucket["qty"] += int(item.quantity)
            bucket["taxable"] += int(item.taxable_paise)
            bucket["cgst"] += int(item.cgst_paise)
            bucket["sgst"] += int(item.sgst_paise)
            bucket["igst"] += int(item.igst_paise)
            if not sale.customer_gstin:
                pos = sale.place_of_supply or settings.state_code
                b2 = b2cs_agg[(pos, int(item.gst_rate_bps or 0))]
                b2["taxable"] += int(item.taxable_paise)
                b2["cgst"] += int(item.cgst_paise)
                b2["sgst"] += int(item.sgst_paise)
                b2["igst"] += int(item.igst_paise)

    cn_totals = {"taxable": 0, "cgst": 0, "sgst": 0, "igst": 0}
    for row in returns:
        sale = db.session.get(Sale, row.sale_id)
        credit_notes.append({
            "credit_note_no": row.credit_note_no, "credit_note_date": row.business_date.isoformat(),
            "original_invoice_no": (sale.invoice_no or sale.reference) if sale else None,
            "original_invoice_date": sale.business_date.isoformat() if sale else None,
            "customer_gstin": sale.customer_gstin if sale else None,
            "customer_name": sale.customer_name if sale else None,
            "place_of_supply": sale.place_of_supply if sale else settings.state_code,
            "reason": row.reason,
            "taxable_value": int(row.taxable_paise), "cgst": int(row.cgst_paise), "sgst": int(row.sgst_paise), "igst": int(row.igst_paise),
            "total_value": int(row.total_paise),
            "items": [
                {"description": i.product_name, "hsn": i.hsn_code or "", "quantity": i.quantity,
                 "taxable_value": i.taxable_paise, "gst_rate": i.gst_rate_bps / 100, "cgst": i.cgst_paise, "sgst": i.sgst_paise, "igst": i.igst_paise}
                for i in row.items
            ],
        })
        cn_totals["taxable"] += int(row.taxable_paise)
        cn_totals["cgst"] += int(row.cgst_paise)
        cn_totals["sgst"] += int(row.sgst_paise)
        cn_totals["igst"] += int(row.igst_paise)
        for item in row.items:
            if not item.hsn_code:
                warnings.append({"type": "hsn_missing", "message": f"Credit note {row.credit_note_no}: {item.product_name} has no HSN code."})
            key = (item.hsn_code or "NA", int(item.gst_rate_bps or 0), "PCS")
            bucket = hsn_agg[key]
            bucket["qty"] -= int(item.quantity)
            bucket["taxable"] -= int(item.taxable_paise)
            bucket["cgst"] -= int(item.cgst_paise)
            bucket["sgst"] -= int(item.sgst_paise)
            bucket["igst"] -= int(item.igst_paise)

    voided = [s for s in all_sales if s.status == STATUS_VOIDED]
    b2cs = [
        {"place_of_supply": pos, "gst_rate": rate / 100, **values}
        for (pos, rate), values in sorted(b2cs_agg.items())
    ]
    hsn = [
        {"hsn": hsn_code, "gst_rate": rate / 100, "uqc": uqc, "quantity": vals["qty"],
         "taxable_value": vals["taxable"], "cgst": vals["cgst"], "sgst": vals["sgst"], "igst": vals["igst"],
         "total_value": vals["taxable"] + vals["cgst"] + vals["sgst"] + vals["igst"]}
        for (hsn_code, rate, uqc), vals in sorted(hsn_agg.items())
    ]
    net = {k: totals[k] - cn_totals[k] for k in totals}
    net["total_tax"] = net["cgst"] + net["sgst"] + net["igst"]
    return {
        "prepared_for_gstin": settings.gstin, "legal_name": settings.business_name,
        "period": {"from": start.isoformat(), "to": end.isoformat()},
        "b2b": b2b, "b2cs": b2cs, "hsn": hsn, "credit_notes": credit_notes,
        "documents": {
            "invoices_issued": len(sales), "invoices_cancelled": len(voided),
            "credit_notes_issued": len(returns),
            "voided_invoice_numbers": [s.invoice_no or s.reference for s in voided],
        },
        "totals": {"invoices": totals, "credit_notes": cn_totals, "net": net},
        "warnings": warnings,
        "disclaimer": "GSTR-1 working paper prepared from BizNova records. Review before filing; this is not a filed return.",
    }


def gstr3b_data(start: date, end: date) -> dict:
    start, end = _clean_range(start, end)
    settings = BusinessSettings.get(tenancy.current_tenant_id())
    sales = _sales(start, end)
    returns = _returns(start, end)
    purchases = _purchases(start, end)
    out_taxable = sum(int(s.taxable_paise) for s in sales) - sum(int(r.taxable_paise) for r in returns)
    out_cgst = sum(int(s.cgst_paise) for s in sales) - sum(int(r.cgst_paise) for r in returns)
    out_sgst = sum(int(s.sgst_paise) for s in sales) - sum(int(r.sgst_paise) for r in returns)
    out_igst = sum(int(s.igst_paise) for s in sales) - sum(int(r.igst_paise) for r in returns)
    itc_cgst = sum(int(p.cgst_paise) for p in purchases if p.itc_eligible)
    itc_sgst = sum(int(p.sgst_paise) for p in purchases if p.itc_eligible)
    itc_igst = sum(int(p.igst_paise) for p in purchases if p.itc_eligible)
    ineligible = [p for p in purchases if not p.itc_eligible]

    # Head-wise utilisation: IGST credit first against IGST, then CGST/SGST;
    # CGST and SGST credits cross-utilise only against each other.
    remaining = {"igst": max(0, out_igst), "cgst": max(0, out_cgst), "sgst": max(0, out_sgst)}
    itc = {"igst": max(0, itc_igst), "cgst": max(0, itc_cgst), "sgst": max(0, itc_sgst)}
    for head in ("igst", "cgst", "sgst"):
        used = min(remaining[head], itc[head])
        remaining[head] -= used
        itc[head] -= used
    if itc["igst"] > 0:
        for head in ("cgst", "sgst"):
            used = min(remaining[head], itc["igst"])
            remaining[head] -= used
            itc["igst"] -= used
    if itc["cgst"] > 0:
        used = min(remaining["sgst"], itc["cgst"])
        remaining["sgst"] -= used
        itc["cgst"] -= used
    if itc["sgst"] > 0:
        used = min(remaining["cgst"], itc["sgst"])
        remaining["cgst"] -= used
        itc["sgst"] -= used

    warnings = []
    if not settings.gstin:
        warnings.append({"type": "business_gstin_missing", "message": "Business GSTIN is not set in settings."})
    if itc["igst"] or itc["cgst"] or itc["sgst"]:
        warnings.append({"type": "itc_balance", "message": "Unutilised input tax credit remains after head-wise set-off; confirm carry-forward with your tax advisor."})
    return {
        "prepared_for_gstin": settings.gstin, "legal_name": settings.business_name,
        "period": {"from": start.isoformat(), "to": end.isoformat()},
        "outward": {
            "taxable_value": out_taxable, "cgst": out_cgst, "sgst": out_sgst, "igst": out_igst,
            "invoices": len(sales), "credit_notes": len(returns),
        },
        "itc_eligible": {
            "purchases": len(purchases) - len(ineligible), "cgst": itc_cgst, "sgst": itc_sgst, "igst": itc_igst,
        },
        "itc_ineligible": {
            "purchases": len(ineligible),
            "cgst": sum(int(p.cgst_paise) for p in ineligible),
            "sgst": sum(int(p.sgst_paise) for p in ineligible),
            "igst": sum(int(p.igst_paise) for p in ineligible),
        },
        "net_tax_payable": {k: remaining[k] for k in ("igst", "cgst", "sgst")},
        "net_tax_total": sum(remaining.values()),
        "closing_itc_balance": {k: itc[k] for k in ("igst", "cgst", "sgst")},
        "warnings": warnings,
        "disclaimer": "GSTR-3B working paper. Head-wise credit utilisation is indicative; verify with your tax advisor before filing. No return is filed by BizNova.",
    }


def notes_register(start: date, end: date) -> dict:
    start, end = _clean_range(start, end)
    returns = _returns(start, end)
    credit_notes = []
    for row in returns:
        sale = db.session.get(Sale, row.sale_id)
        credit_notes.append({
            "id": row.id, "number": row.credit_note_no, "date": row.business_date.isoformat(),
            "type": "credit_note", "sale_id": row.sale_id,
            "sale_invoice_no": (sale.invoice_no or sale.reference) if sale else None,
            "party": (sale.customer_name if sale and sale.customer_name else (sale.customer_gstin if sale else None)) or "Walk-in",
            "reason": row.reason, "taxable": row.taxable_paise, "cgst": row.cgst_paise,
            "sgst": row.sgst_paise, "igst": row.igst_paise, "total": row.total_paise,
            "refund_status": row.refund_status,
        })
    return {
        "credit_notes": credit_notes,
        "debit_notes": [],
        "debit_notes_note": "Debit notes issued to customers are not generated by BizNova. Purchase-side debit notes from suppliers are tracked through purchase records; there is no purchase-return workflow in this release.",
    }
