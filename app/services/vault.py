"""Live 3D Indian Money Vault — deterministic conversion of verified ledger records to INR note bundles.

Rules:
- Incoming visual bundles reflect VERIFIED captured / partially_refunded payments on completed sales ONLY.
- Failed, pending, created, cancelled, fully refunded and voided transactions are excluded.
- Outgoing payouts (active expenses, completed purchases, applied refunds) are tracked separately
  so physical cash, bank transfers, and online receipts are NEVER conflated.
- Greedy denomination order: ₹500 → ₹200 → ₹100 → ₹50 → ₹20 → ₹10.
- Non-representable remainders (< ₹10 or sub-rupee paise) are preserved explicitly; zero rounding.
- Each bundle holds at most 100 notes of ONE denomination. Overflow automatically starts a new bundle.
- `denominations` / `total_received_*` keep the gross verified-incoming view (unchanged).
- `visual_denominations` shows what is still available after verified outgoing payments
  (active expenses, completed purchases, applied refunds) by spending notes from the verified
  incoming pool largest-first, breaking a note into change when exact notes are unavailable.
  Every visual note keeps its origin payment (or is labelled as change), so each bundle carries
  an exact, deterministic transaction history and reconciles to the paise.
- Strictly tenant-isolated using tenancy.current_tenant_id().
"""
from datetime import date, datetime, timedelta
import hashlib

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.extensions import db
from app.models import (
    BusinessSettings,
    Expense,
    Payment,
    Purchase,
    Refund,
    Sale,
    STATUS_ACTIVE,
    STATUS_COMPLETED,
)
from app.models.payments import (
    MANUAL_REFUND_RECORDED,
    PAYMENT_CAPTURED,
    PAYMENT_PARTIALLY_REFUNDED,
    REFUND_PROCESSED,
)
from app.services import tenancy
from app.services.clock import business_today, utc_to_local
from app.services.errors import ValidationError
from app.services.money import format_money

VAULT_DENOMINATIONS = (500, 200, 100, 50, 20, 10)
MAX_NOTES_PER_BUNDLE = 100
ELIGIBLE_STATUSES = (PAYMENT_CAPTURED, PAYMENT_PARTIALLY_REFUNDED)
APPLIED_REFUND_STATUSES = (REFUND_PROCESSED, MANUAL_REFUND_RECORDED)
VAULT_PERIODS = {
    "today": "Today",
    "yesterday": "Yesterday",
    "7d": "Last 7 days",
    "30d": "Last 30 days",
    "month": "This month",
    "custom": "Custom range",
    "all": "All time",
}
DENOMINATION_META = {
    500: {"label": "₹500", "color": "#8a8f91", "accent": "#e4e0dc", "deep": "#41464b", "name": "Warm Stone Grey"},
    200: {"label": "₹200", "color": "#dfa11f", "accent": "#fbe7a2", "deep": "#7d5207", "name": "Golden Yellow"},
    100: {"label": "₹100", "color": "#9878c9", "accent": "#e8dff8", "deep": "#4c347c", "name": "Lavender Purple"},
    50:  {"label": "₹50",  "color": "#35a5b9", "accent": "#b6eef7", "deep": "#0f5a6b", "name": "Turquoise Blue"},
    20:  {"label": "₹20",  "color": "#a8bc36", "accent": "#edf4b8", "deep": "#5b6a11", "name": "Yellow-Green"},
    10:  {"label": "₹10",  "color": "#c47a45", "accent": "#f6d5b5", "deep": "#6b3a16", "name": "Warm Brown Orange"},
}


def allocate_denominations(amount_paise: int) -> dict:
    """Convert an exact integer paise amount into ₹500..₹10 note counts + exact remainder_paise."""
    amount = max(0, int(amount_paise or 0))
    whole_rupees, sub_rupee_paise = divmod(amount, 100)
    remaining_rupees = whole_rupees
    counts: dict[int, int] = {}
    for denom in VAULT_DENOMINATIONS:
        qty, remaining_rupees = divmod(remaining_rupees, denom)
        counts[denom] = qty
    remainder_paise = remaining_rupees * 100 + sub_rupee_paise
    return {
        "counts": counts,
        "remainder_paise": remainder_paise,
        "allocated_paise": amount - remainder_paise,
        "total_notes": sum(counts.values()),
    }


def split_into_bundles(total_notes: int, max_per_bundle: int = MAX_NOTES_PER_BUNDLE) -> list[dict]:
    """Split a single denomination's note count into separate bundles of at most 100 notes each."""
    remaining = max(0, int(total_notes or 0))
    bundles: list[dict] = []
    bundle_no = 1
    while remaining > 0:
        qty = min(max_per_bundle, remaining)
        bundles.append({
            "bundle_no": bundle_no,
            "notes": qty,
            "full": qty == max_per_bundle,
            "capacity": max_per_bundle,
        })
        remaining -= qty
        bundle_no += 1
    return bundles


def _pop_runs_from_end(runs: list, count: int) -> int:
    """Remove up to `count` notes from the end (most recent) of a run-length note list."""
    taken = 0
    remaining = max(0, int(count or 0))
    while remaining > 0 and runs:
        qty, meta = runs[-1]
        take = min(qty, remaining)
        if take >= qty:
            runs.pop()
        else:
            runs[-1] = [qty - take, meta]
        taken += take
        remaining -= take
    return taken


def _runs_note_count(runs: list) -> int:
    return sum(int(qty) for qty, _meta in runs)


def _spend_outgoing_from_notes(gross_runs: dict[int, list], outgoing_paise: int, currency: str) -> dict[int, list]:
    """Spend verified outgoing value from the gross incoming note pool.

    Exact, deterministic rules:
    1. Take whole notes largest-first (₹500 → ₹10) without exceeding what is still owed.
    2. If value is still owed and notes remain, break the smallest available note and return
       exact change (same greedy denomination split, sub-₹10 paise kept as remainder).
    3. If notes run out, the unrepresented value is reported as `shortfall_paise` by the caller.

    Returns gross_runs untouched; the returned pool is a copy where every surviving note keeps
    its origin metadata and change notes are tagged `kind="change"`.
    """
    pool = {d: [[int(qty), meta] for qty, meta in gross_runs.get(d, []) if qty > 0] for d in VAULT_DENOMINATIONS}
    owed = max(0, int(outgoing_paise or 0))
    if owed <= 0:
        return pool

    # 1. Whole notes, largest first.
    for denom in VAULT_DENOMINATIONS:
        if owed <= 0:
            break
        note_value = denom * 100
        if owed < note_value:
            continue
        wanted = owed // note_value
        taken = _pop_runs_from_end(pool[denom], wanted)
        owed -= taken * note_value

    # 2. Break the smallest remaining note for exact change when needed.
    if owed > 0:
        for denom in sorted(VAULT_DENOMINATIONS):  # ₹10 → ₹500
            if _runs_note_count(pool[denom]) > 0:
                _pop_runs_from_end(pool[denom], 1)
                change_paise = denom * 100 - owed
                owed = 0
                if change_paise > 0:
                    change_alloc = allocate_denominations(change_paise)
                    change_meta = {
                        "payment_id": None,
                        "invoice_no": "Outgoing change",
                        "customer_name": "Change from verified payouts",
                        "method": "CHANGE",
                        "source": "outgoing",
                        "tx_net_formatted": format_money(change_paise, currency),
                        "paid_at_label": "",
                        "url": "",
                        "kind": "change",
                    }
                    for d2 in VAULT_DENOMINATIONS:
                        qty2 = change_alloc["counts"][d2]
                        if qty2 > 0:
                            pool[d2].append([qty2, change_meta])
                break
    return pool


def _build_bundles_with_history(runs: list, denom: int, currency: str, capacity: int = MAX_NOTES_PER_BUNDLE) -> list[dict]:
    """Chunk a run-length note list into ≤capacity bundles, keeping exact per-bundle origin history."""
    queue = [[int(qty), meta] for qty, meta in runs if qty > 0]
    bundles: list[dict] = []
    bundle_no = 1
    while queue:
        room = capacity
        grouped: list[list] = []  # [meta, notes]
        notes_in_bundle = 0
        while room > 0 and queue:
            qty, meta = queue[0]
            take = min(qty, room)
            if take >= qty:
                queue.pop(0)
            else:
                queue[0] = [qty - take, meta]
            for entry in grouped:
                if entry[0] is meta:
                    entry[1] += take
                    break
            else:
                grouped.append([meta, take])
            notes_in_bundle += take
            room -= take
        contributions = []
        for meta, notes in grouped:
            value_paise = notes * denom * 100
            contributions.append({
                "kind": meta.get("kind", "incoming"),
                "payment_id": meta.get("payment_id"),
                "invoice_no": meta.get("invoice_no", ""),
                "customer_name": meta.get("customer_name", ""),
                "method": meta.get("method", ""),
                "source": meta.get("source", ""),
                "notes": notes,
                "value_paise": value_paise,
                "value_formatted": format_money(value_paise, currency),
                "tx_net_formatted": meta.get("tx_net_formatted", ""),
                "paid_at_label": meta.get("paid_at_label", ""),
                "url": meta.get("url", ""),
            })
        contributions.reverse()
        bundles.append({
            "bundle_no": bundle_no,
            "notes": notes_in_bundle,
            "full": notes_in_bundle == capacity,
            "capacity": capacity,
            "value_paise": notes_in_bundle * denom * 100,
            "value_formatted": format_money(notes_in_bundle * denom * 100, currency),
            "contributions": contributions,
        })
        bundle_no += 1
    return bundles


def classify_payment_source(provider: str | None, method: str | None) -> str:
    """Keep physical cash, bank transfers and online receipts clearly separated."""
    m = (method or "").strip().lower()
    p = (provider or "").strip().lower()
    if p == "cash" or m == "cash":
        return "cash"
    if m in ("bank", "bank transfer", "neft", "rtgs", "imps", "cheque", "transfer"):
        return "bank"
    if p == "razorpay" or m in ("upi", "card", "wallet", "netbanking", "emi", "online"):
        return "online"
    return "online"


def resolve_vault_period(period_key: str | None, date_from: str | None, date_to: str | None, tz_name: str) -> tuple[str, date | None, date | None, str]:
    key = (period_key or "30d").strip().lower()
    if key not in VAULT_PERIODS:
        key = "30d"
    today = business_today(tz_name)
    if key == "all":
        return "all", None, None, VAULT_PERIODS["all"]
    if key == "today":
        return "today", today, today, VAULT_PERIODS["today"]
    if key == "yesterday":
        y = today - timedelta(days=1)
        return "yesterday", y, y, VAULT_PERIODS["yesterday"]
    if key == "7d":
        return "7d", today - timedelta(days=6), today, VAULT_PERIODS["7d"]
    if key == "month":
        return "month", today.replace(day=1), today, VAULT_PERIODS["month"]
    if key == "custom":
        try:
            start = date.fromisoformat((date_from or "").strip())
            end = date.fromisoformat((date_to or "").strip())
        except ValueError:
            raise ValidationError("Choose valid start and end dates for the vault filter.")
        if start > end:
            raise ValidationError("Start date must be on or before end date.")
        return "custom", start, end, f"{start:%d %b %Y} – {end:%d %b %Y}"
    return "30d", today - timedelta(days=29), today, VAULT_PERIODS["30d"]


def _payment_local_date(paid_at: datetime | None, tz_name: str) -> date | None:
    if paid_at is None:
        return None
    local = utc_to_local(paid_at, tz_name)
    return local.date() if local else paid_at.date()


def _format_local_iso(dt: datetime | None, tz_name: str) -> str | None:
    if dt is None:
        return None
    local = utc_to_local(dt, tz_name)
    return local.strftime("%d %b %Y, %H:%M") if local else dt.strftime("%d %b %Y, %H:%M")


def _in_range(day: date | None, start_date: date | None, end_date: date | None) -> bool:
    if day is None:
        return False
    if start_date is not None and day < start_date:
        return False
    if end_date is not None and day > end_date:
        return False
    return True


def vault_summary(
    period_key: str = "30d",
    date_from: str | None = None,
    date_to: str | None = None,
    tenant_id: int | None = None,
) -> dict:
    """Compute exact, deterministic denomination bundles from verified online receipts & separate outgoing ledger."""
    tenant_id = tenant_id or tenancy.current_tenant_id()
    settings = BusinessSettings.get(tenant_id)
    tz_name = settings.timezone or "Asia/Kolkata"
    currency = "INR"
    today = business_today(tz_name)

    resolved_key, start_date, end_date, period_label = resolve_vault_period(
        period_key, date_from, date_to, tz_name
    )

    # 1. Incoming verified payments on completed sales
    payments = db.session.scalars(
        select(Payment)
        .join(Sale, Sale.id == Payment.sale_id)
        .options(selectinload(Payment.sale))
        .where(
            Payment.tenant_id == tenant_id,
            Sale.tenant_id == tenant_id,
            Sale.status == STATUS_COMPLETED,
            Payment.status.in_(ELIGIBLE_STATUSES),
            Payment.paid_at.is_not(None),
        )
        .order_by(Payment.paid_at.asc(), Payment.id.asc())
    ).all()

    seen_ids: set[int] = set()
    denom_counts: dict[int, int] = {d: 0 for d in VAULT_DENOMINATIONS}
    denom_contributions: dict[int, list[dict]] = {d: [] for d in VAULT_DENOMINATIONS}
    denom_gross_runs: dict[int, list] = {d: [] for d in VAULT_DENOMINATIONS}
    denom_last_updated: dict[int, datetime | None] = {d: None for d in VAULT_DENOMINATIONS}
    source_totals = {
        "online": {"received_paise": 0, "count": 0},
        "bank": {"received_paise": 0, "count": 0},
        "cash": {"received_paise": 0, "count": 0},
    }

    total_received_paise = 0
    total_remainder_paise = 0
    total_transactions = 0
    today_collections_paise = 0
    today_transactions = 0
    last_tx: dict | None = None
    last_updated_dt: datetime | None = None
    tx_rows: list[dict] = []
    sig_parts: list[str] = []

    for payment in payments:
        if payment.id in seen_ids:
            continue
        seen_ids.add(payment.id)

        net_paise = int(payment.amount_paise or 0) - int(payment.amount_refunded_paise or 0)
        if net_paise <= 0:
            continue

        pay_date = _payment_local_date(payment.paid_at, tz_name)
        if pay_date == today:
            today_collections_paise += net_paise
            today_transactions += 1

        if not _in_range(pay_date, start_date, end_date):
            continue

        src = classify_payment_source(payment.provider, payment.method)
        source_totals[src]["received_paise"] += net_paise
        source_totals[src]["count"] += 1

        alloc = allocate_denominations(net_paise)
        total_received_paise += net_paise
        total_remainder_paise += alloc["remainder_paise"]
        total_transactions += 1
        sig_parts.append(f"IN:{payment.id}:{net_paise}")

        sale = payment.sale
        invoice_ref = (sale.invoice_no or sale.reference) if sale else f"Sale #{payment.sale_id}"
        tx_entry = {
            "payment_id": payment.id,
            "sale_id": payment.sale_id,
            "invoice_no": invoice_ref,
            "customer_name": (sale.customer_name or "Walk-in customer") if sale else "Walk-in customer",
            "method": (payment.method or payment.provider or "UPI").upper(),
            "source": src,
            "provider": payment.provider,
            "utr": payment.utr or "",
            "status": payment.status,
            "gross_paise": int(payment.amount_paise or 0),
            "refunded_paise": int(payment.amount_refunded_paise or 0),
            "net_paise": net_paise,
            "net_formatted": format_money(net_paise, currency),
            "remainder_paise": alloc["remainder_paise"],
            "remainder_formatted": format_money(alloc["remainder_paise"], currency),
            "counts": {str(d): alloc["counts"][d] for d in VAULT_DENOMINATIONS},
            "paid_at_label": _format_local_iso(payment.paid_at, tz_name),
            "paid_date": pay_date.isoformat() if pay_date else "",
            "url": f"/sales/{payment.sale_id}#payments",
        }
        tx_rows.append(tx_entry)
        last_tx = tx_entry
        if last_updated_dt is None or (payment.paid_at and payment.paid_at > last_updated_dt):
            last_updated_dt = payment.paid_at

        for denom in VAULT_DENOMINATIONS:
            qty = alloc["counts"][denom]
            if qty > 0:
                denom_counts[denom] += qty
                denom_last_updated[denom] = payment.paid_at
                denom_contributions[denom].append({
                    "payment_id": payment.id,
                    "invoice_no": invoice_ref,
                    "customer_name": tx_entry["customer_name"],
                    "method": tx_entry["method"],
                    "source": src,
                    "notes": qty,
                    "value_paise": qty * denom * 100,
                    "value_formatted": format_money(qty * denom * 100, currency),
                    "tx_net_formatted": tx_entry["net_formatted"],
                    "paid_at_label": tx_entry["paid_at_label"],
                    "url": tx_entry["url"],
                })
                denom_gross_runs[denom].append([qty, {
                    "kind": "incoming",
                    "payment_id": payment.id,
                    "invoice_no": invoice_ref,
                    "customer_name": tx_entry["customer_name"],
                    "method": tx_entry["method"],
                    "source": src,
                    "tx_net_formatted": tx_entry["net_formatted"],
                    "paid_at_label": tx_entry["paid_at_label"],
                    "url": tx_entry["url"],
                }])

    # 2. Outgoing verified ledger entries (active expenses, completed purchases, applied refunds)
    total_paid_paise = 0
    total_outgoing_transactions = 0
    today_paid_paise = 0
    today_outgoing_transactions = 0
    expenses_out_paise = 0
    purchases_out_paise = 0
    refunds_out_paise = 0
    recent_outgoing: list[dict] = []

    expenses = db.session.scalars(
        select(Expense)
        .where(Expense.tenant_id == tenant_id, Expense.status == STATUS_ACTIVE)
        .order_by(Expense.business_date.asc(), Expense.id.asc())
    ).all()
    for exp in expenses:
        amt = int(exp.amount_paise or 0)
        if amt <= 0:
            continue
        if exp.business_date == today:
            today_paid_paise += amt
            today_outgoing_transactions += 1
        if _in_range(exp.business_date, start_date, end_date):
            total_paid_paise += amt
            expenses_out_paise += amt
            total_outgoing_transactions += 1
            sig_parts.append(f"EX:{exp.id}:{amt}")
            recent_outgoing.append({
                "kind": "expense",
                "id": exp.id,
                "label": exp.category,
                "detail": exp.description or (exp.payment_method or "Expense"),
                "amount_paise": amt,
                "formatted": format_money(amt, currency),
                "date": exp.business_date.isoformat(),
                "url": f"/expenses/{exp.id}",
            })

    purchases = db.session.scalars(
        select(Purchase)
        .where(Purchase.tenant_id == tenant_id, Purchase.status == STATUS_COMPLETED)
        .order_by(Purchase.business_date.asc(), Purchase.id.asc())
    ).all()
    for pur in purchases:
        amt = int(pur.total_paise or 0)
        if amt <= 0:
            continue
        if pur.business_date == today:
            today_paid_paise += amt
            today_outgoing_transactions += 1
        if _in_range(pur.business_date, start_date, end_date):
            total_paid_paise += amt
            purchases_out_paise += amt
            total_outgoing_transactions += 1
            sig_parts.append(f"PU:{pur.id}:{amt}")
            recent_outgoing.append({
                "kind": "purchase",
                "id": pur.id,
                "label": pur.reference,
                "detail": pur.supplier_name or "Supplier purchase",
                "amount_paise": amt,
                "formatted": format_money(amt, currency),
                "date": pur.business_date.isoformat(),
                "url": f"/purchases/{pur.id}",
            })

    refunds = db.session.scalars(
        select(Refund)
        .where(
            Refund.tenant_id == tenant_id,
            Refund.status.in_(APPLIED_REFUND_STATUSES),
            Refund.applied_at.is_not(None),
        )
        .order_by(Refund.applied_at.asc(), Refund.id.asc())
    ).all()
    for ref in refunds:
        amt = int(ref.amount_paise or 0)
        if amt <= 0:
            continue
        rdate = _payment_local_date(ref.applied_at, tz_name)
        if rdate == today:
            today_paid_paise += amt
            today_outgoing_transactions += 1
        if _in_range(rdate, start_date, end_date):
            total_paid_paise += amt
            refunds_out_paise += amt
            total_outgoing_transactions += 1
            sig_parts.append(f"RF:{ref.id}:{amt}")
            recent_outgoing.append({
                "kind": "refund",
                "id": ref.id,
                "label": f"Refund #{ref.id}",
                "detail": ref.reason,
                "amount_paise": amt,
                "formatted": format_money(amt, currency),
                "date": rdate.isoformat() if rdate else "",
                "url": "/payments",
            })

    recent_outgoing.sort(key=lambda r: (r["date"], r["id"]), reverse=True)

    # 3. Assemble six independent denomination vaults (max 100 notes/bundle)
    #    Gross incoming bundles keep their original shape; bundle-level history is attached additively.
    denominations = []
    allocated_sum_paise = 0
    total_notes = 0
    total_bundles = 0
    for denom in VAULT_DENOMINATIONS:
        qty = denom_counts[denom]
        bundles = split_into_bundles(qty, MAX_NOTES_PER_BUNDLE)
        gross_history = _build_bundles_with_history(denom_gross_runs[denom], denom, currency, MAX_NOTES_PER_BUNDLE)
        history_by_no = {b["bundle_no"]: b for b in gross_history}
        for b in bundles:
            hb = history_by_no.get(b["bundle_no"])
            b["value_paise"] = b["notes"] * denom * 100
            b["value_formatted"] = format_money(b["notes"] * denom * 100, currency)
            b["contributions"] = hb["contributions"] if hb else []
        value_paise = qty * denom * 100
        allocated_sum_paise += value_paise
        total_notes += qty
        total_bundles += len(bundles)
        denominations.append({
            "denomination": denom,
            "label": DENOMINATION_META[denom]["label"],
            "name": DENOMINATION_META[denom]["name"],
            "color": DENOMINATION_META[denom]["color"],
            "accent": DENOMINATION_META[denom]["accent"],
            "deep": DENOMINATION_META[denom]["deep"],
            "total_notes": qty,
            "bundle_count": len(bundles),
            "bundles": bundles,
            "value_paise": value_paise,
            "value_formatted": format_money(value_paise, currency),
            "last_updated": _format_local_iso(denom_last_updated[denom], tz_name),
            "contributions": list(reversed(denom_contributions[denom][-25:])),
        })

    # 4. Visual (available) denominations: verified incoming notes minus verified outgoing value.
    #    Independent from the gross view above so all existing calculations keep their meaning.
    visual_runs = _spend_outgoing_from_notes(denom_gross_runs, total_paid_paise, currency)
    visual_denominations = []
    visual_allocated_paise = 0
    visual_total_notes = 0
    visual_total_bundles = 0
    for denom in VAULT_DENOMINATIONS:
        vbundle_list = _build_bundles_with_history(visual_runs[denom], denom, currency, MAX_NOTES_PER_BUNDLE)
        vqty = sum(b["notes"] for b in vbundle_list)
        vvalue_paise = vqty * denom * 100
        visual_allocated_paise += vvalue_paise
        visual_total_notes += vqty
        visual_total_bundles += len(vbundle_list)
        visual_denominations.append({
            "denomination": denom,
            "label": DENOMINATION_META[denom]["label"],
            "name": DENOMINATION_META[denom]["name"],
            "color": DENOMINATION_META[denom]["color"],
            "accent": DENOMINATION_META[denom]["accent"],
            "deep": DENOMINATION_META[denom]["deep"],
            "total_notes": vqty,
            "gross_total_notes": denom_counts[denom],
            "bundle_count": len(vbundle_list),
            "bundles": vbundle_list,
            "value_paise": vvalue_paise,
            "value_formatted": format_money(vvalue_paise, currency),
            "gross_value_formatted": format_money(denom_counts[denom] * denom * 100, currency),
            "last_updated": _format_local_iso(denom_last_updated[denom], tz_name),
            "contributions": list(reversed(denom_contributions[denom][-25:])),
        })

    available_balance_paise = total_received_paise - total_paid_paise
    reconciled = (allocated_sum_paise + total_remainder_paise) == total_received_paise
    visual_leftover_paise = max(0, available_balance_paise)
    visual_remainder_paise = visual_leftover_paise - visual_allocated_paise
    if visual_remainder_paise < 0:
        visual_remainder_paise = 0
    shortfall_paise = max(0, total_paid_paise - total_received_paise)
    visual_reconciled = (
        visual_allocated_paise + visual_remainder_paise - shortfall_paise == available_balance_paise
    )
    signature = hashlib.sha256("|".join(sig_parts).encode("utf-8")).hexdigest()[:16]

    return {
        "period": {
            "key": resolved_key,
            "label": period_label,
            "from": start_date.isoformat() if start_date else "",
            "to": end_date.isoformat() if end_date else "",
            "options": [{"key": k, "label": v} for k, v in VAULT_PERIODS.items()],
        },
        "currency": currency,
        "max_notes_per_bundle": MAX_NOTES_PER_BUNDLE,
        "total_received_paise": total_received_paise,
        "total_received_formatted": format_money(total_received_paise, currency),
        "total_paid_paise": total_paid_paise,
        "total_paid_formatted": format_money(total_paid_paise, currency),
        "available_balance_paise": available_balance_paise,
        "available_balance_formatted": format_money(available_balance_paise, currency),
        "allocated_paise": allocated_sum_paise,
        "allocated_formatted": format_money(allocated_sum_paise, currency),
        "remainder_paise": total_remainder_paise,
        "remainder_formatted": format_money(total_remainder_paise, currency),
        "total_transactions": total_transactions,
        "total_outgoing_transactions": total_outgoing_transactions,
        "total_notes": total_notes,
        "total_bundles": total_bundles,
        "visual_allocated_paise": visual_allocated_paise,
        "visual_allocated_formatted": format_money(visual_allocated_paise, currency),
        "visual_remainder_paise": visual_remainder_paise,
        "visual_remainder_formatted": format_money(visual_remainder_paise, currency),
        "visual_total_notes": visual_total_notes,
        "visual_total_bundles": visual_total_bundles,
        "visual_reconciled": visual_reconciled,
        "shortfall_paise": shortfall_paise,
        "shortfall_formatted": format_money(shortfall_paise, currency),
        "today_collections_paise": today_collections_paise,
        "today_collections_formatted": format_money(today_collections_paise, currency),
        "today_transactions": today_transactions,
        "today_paid_paise": today_paid_paise,
        "today_paid_formatted": format_money(today_paid_paise, currency),
        "today_outgoing_transactions": today_outgoing_transactions,
        "source_breakdown": {
            k: {
                "received_paise": v["received_paise"],
                "formatted": format_money(v["received_paise"], currency),
                "count": v["count"],
            }
            for k, v in source_totals.items()
        },
        "outgoing_breakdown": {
            "expenses_paise": expenses_out_paise,
            "expenses_formatted": format_money(expenses_out_paise, currency),
            "purchases_paise": purchases_out_paise,
            "purchases_formatted": format_money(purchases_out_paise, currency),
            "refunds_paise": refunds_out_paise,
            "refunds_formatted": format_money(refunds_out_paise, currency),
        },
        "cash_in_hand_paise": settings.cash_balance_paise,
        "cash_in_hand_formatted": format_money(settings.cash_balance_paise, currency) if settings.cash_balance_paise is not None else "Not set",
        "bank_balance_paise": settings.bank_balance_paise,
        "bank_balance_formatted": format_money(settings.bank_balance_paise, currency) if settings.bank_balance_paise is not None else "Not set",
        "last_transaction": last_tx,
        "last_updated": _format_local_iso(last_updated_dt, tz_name),
        "reconciled": reconciled,
        "signature": signature,
        "denominations": denominations,
        "visual_denominations": visual_denominations,
        "recent_transactions": list(reversed(tx_rows[-15:])),
        "recent_outgoing": recent_outgoing[:10],
    }
