"""Deterministic, explainable business insights (no invented data or external calls)."""
from datetime import date, timedelta

from sqlalchemy import func, select

from app.extensions import db
from app.models import (
    BusinessSettings, Payment, Product, Sale, SaleItem, SalesReturn, STATUS_COMPLETED,
    PAYMENT_CAPTURED,
)
from app.services import gst_reports, tenancy


def _range_totals(start: date, end: date) -> dict:
    tenant_id = tenancy.current_tenant_id()
    revenue = int(db.session.scalar(select(func.coalesce(func.sum(Sale.total_paise), 0)).where(
        Sale.tenant_id == tenant_id, Sale.status == STATUS_COMPLETED,
        Sale.business_date >= start, Sale.business_date <= end,
    )) or 0)
    invoice_count = int(db.session.scalar(select(func.count(Sale.id)).where(
        Sale.tenant_id == tenant_id, Sale.status == STATUS_COMPLETED,
        Sale.business_date >= start, Sale.business_date <= end,
    )) or 0)
    units = int(db.session.scalar(
        select(func.coalesce(func.sum(SaleItem.quantity), 0)).join(Sale, Sale.id == SaleItem.sale_id).where(
            Sale.tenant_id == tenant_id, Sale.status == STATUS_COMPLETED,
            Sale.business_date >= start, Sale.business_date <= end,
        )
    ) or 0)
    return {"revenue_paise": revenue, "invoices": invoice_count, "units": units}


def _change(current: int, previous: int) -> int | None:
    if previous <= 0:
        return None
    return round((current - previous) * 100 / previous)


def _fmt(paise: int) -> str:
    return f"{paise / 100:,.2f}"


def generate_insights(today: date | None = None) -> list[dict]:
    tenant_id = tenancy.current_tenant_id()
    settings = BusinessSettings.get(tenant_id)
    if today is None:
        from app.services.clock import business_today
        today = business_today(settings.timezone)
    window_start = today - timedelta(days=29)
    prev_start, prev_end = window_start - timedelta(days=30), window_start - timedelta(days=1)
    current = _range_totals(window_start, today)
    previous = _range_totals(prev_start, prev_end)
    results: list[dict] = []

    pct = _change(current["revenue_paise"], previous["revenue_paise"])
    if pct is None and current["revenue_paise"] == 0:
        results.append({
            "severity": "info", "title": "No sales in the last 30 days",
            "body": "Record your first sale of the period to unlock trend analysis.",
            "basis": f"Completed sales between {window_start} and {today}.",
        })
    elif pct is None:
        results.append({
            "severity": "positive", "title": "Sales started this period",
            "body": f"Revenue of {_fmt(current['revenue_paise'])} INR across {current['invoices']} invoices in the last 30 days.",
            "basis": "No completed sales in the preceding 30 days.",
        })
    else:
        direction = "up" if pct >= 0 else "down"
        results.append({
            "severity": "positive" if pct >= 0 else "warning",
            "title": f"Revenue {direction} {abs(pct)}% month over month",
            "body": f"{_fmt(current['revenue_paise'])} INR in the last 30 days vs {_fmt(previous['revenue_paise'])} INR in the prior 30 days ({current['invoices']} invoices, {current['units']} units).",
            "basis": f"Completed sales totals: {window_start}–{today} vs {prev_start}–{prev_end}. Excludes voided sales.",
        })

    # Top product by revenue in current window
    top = db.session.execute(
        select(SaleItem.product_name, func.sum(SaleItem.taxable_paise), func.sum(SaleItem.quantity))
        .join(Sale, Sale.id == SaleItem.sale_id)
        .where(Sale.tenant_id == tenant_id, Sale.status == STATUS_COMPLETED,
               Sale.business_date >= window_start, Sale.business_date <= today)
        .group_by(SaleItem.product_name).order_by(func.sum(SaleItem.taxable_paise).desc()).limit(1)
    ).first()
    if top and (top[1] or 0) > 0:
        share = round((top[1] or 0) * 100 / current["revenue_paise"]) if current["revenue_paise"] else 0
        results.append({
            "severity": "info", "title": f"Top seller: {top[0]}",
            "body": f"{top[0]} contributed {_fmt(int(top[1]))} INR taxable value ({share}% of invoice value) and {int(top[2] or 0)} units in the last 30 days.",
            "basis": "Sales line items on completed invoices in the last 30 days.",
        })

    # Low / out of stock with recent sales velocity
    low = db.session.scalars(select(Product).where(
        Product.tenant_id == tenant_id, Product.is_archived.is_(False),
        Product.current_stock <= Product.low_stock_threshold,
    ).order_by(Product.current_stock.asc(), Product.name.asc()).limit(5)).all()
    if low:
        names = ", ".join(f"{p.name} ({p.current_stock} {p.unit})" for p in low)
        results.append({
            "severity": "danger" if any(p.current_stock <= 0 for p in low) else "warning",
            "title": f"{len(low)} product(s) at or below low-stock threshold",
            "body": f"Restock soon: {names}.",
            "basis": "Active products where current stock is at or below their configured low-stock threshold.",
        })

    # Unpaid invoices
    unpaid = db.session.scalars(select(Sale).where(
        Sale.tenant_id == tenant_id, Sale.status == STATUS_COMPLETED,
        Sale.amount_paid_paise < Sale.total_paise,
    ).order_by(Sale.business_date.asc()).limit(100)).all()
    outstanding = sum(max(0, s.total_paise - s.amount_paid_paise) for s in unpaid)
    if outstanding > 0:
        oldest = min(s.business_date for s in unpaid)
        results.append({
            "severity": "warning", "title": f"{_fmt(outstanding)} INR outstanding across {len(unpaid)} invoice(s)",
            "body": f"The oldest unpaid or partly paid invoice is dated {oldest}. Collect via Payments to reduce receivables.",
            "basis": "Completed sales where amount paid is less than invoice total.",
        })

    # Sales returns rate
    return_total = int(db.session.scalar(select(func.coalesce(func.sum(SalesReturn.total_paise), 0)).where(
        SalesReturn.tenant_id == tenant_id, SalesReturn.business_date >= window_start, SalesReturn.business_date <= today,
    )) or 0)
    if return_total > 0 and current["revenue_paise"] > 0:
        rate = round(return_total * 100 / current["revenue_paise"], 1)
        results.append({
            "severity": "warning" if rate >= 5 else "info",
            "title": f"Returns equal {rate}% of last-30-day sales",
            "body": f"Credit notes worth {_fmt(return_total)} INR were recorded in the last 30 days.",
            "basis": f"SalesReturn totals {window_start}–{today} compared with completed sale totals.",
        })

    # GST position for current month
    month_start = today.replace(day=1)
    gstr3b = gst_reports.gstr3b_data(month_start, today)
    results.append({
        "severity": "info", "title": f"Estimated net GST payable: {_fmt(gstr3b['net_tax_total'])} INR",
        "body": f"Month-to-date outward tax is {_fmt(gstr3b['outward']['cgst'] + gstr3b['outward']['sgst'] + gstr3b['outward']['igst'])} INR and eligible ITC is {_fmt(gstr3b['itc_eligible']['cgst'] + gstr3b['itc_eligible']['sgst'] + gstr3b['itc_eligible']['igst'])} INR (after indicative set-off).",
        "basis": f"GSTR-3B working paper for {month_start}–{today}. Preparation estimate only, not filed.",
    })

    captured_pending = int(db.session.scalar(select(func.count(Payment.id)).where(
        Payment.tenant_id == tenant_id, Payment.status == "pending", Payment.provider != "manual",
    )) or 0)
    if captured_pending:
        results.append({
            "severity": "warning", "title": f"{captured_pending} payment(s) awaiting provider confirmation",
            "body": "Open the related sale to complete Razorpay checkout verification or wait for the signed webhook. Manual UPI credits are reconciled with the UTR from Payments.",
            "basis": "Non-manual payments with status pending.",
        })
    return results[:10]
