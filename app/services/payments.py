"""Payments, manual UPI reconciliation, optional Razorpay and refunds.

The primary collection workflow is manual UPI reconciliation: staff generate a
UPI QR for an unpaid invoice, check the real bank/GPay credit, then record the
UTR, received amount, payment date and reconciling staff member. An invoice is
only marked paid/partial from that authorized backend confirmation. Razorpay
remains an optional provider whose payments require server-side API or signed
webhook verification and are never captured from a browser callback.
"""
import base64
import hashlib
import hmac
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from uuid import uuid4

from flask import current_app
from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import selectinload

from app.extensions import db
from app.models import (
    Payment, PaymentConfig, PaymentWebhookEvent, Refund, Sale, SalesReturn, BusinessSettings,
    User, STATUS_COMPLETED,
    PAYMENT_CAPTURED, PAYMENT_CREATED, PAYMENT_FAILED, PAYMENT_PENDING,
    PAYMENT_REFUNDED, PAYMENT_PARTIALLY_REFUNDED,
    REFUND_FAILED, REFUND_PROCESSED, REFUND_REQUESTED, MANUAL_REFUND_RECORDED,
    PAYMENT_METHOD_CASH, PAYMENT_METHOD_UPI, PAYMENT_METHODS,
    REFUND_PENDING, REFUND_PARTIAL, REFUND_REFUNDED,
    PAYMENT_UNPAID, PAYMENT_PARTIAL, PAYMENT_PAID,
    utcnow,
)
from app.security_crypto import decrypt_secret, encrypt_secret, qr_png_bytes
from app.services import audit, idempotency, tenancy
from app.services.clock import business_now, business_today, local_day_bounds_utc, local_to_utc_naive
from app.services.errors import (
    ConflictError, ForbiddenError, FormValidator, NotFoundError, ServiceError, ValidationError,
)
from app.services.money import parse_paise
from app.services.permissions import has_permission
from app.services.transactions import atomic_write

VPA_RE = re.compile(r"^[A-Za-z0-9._-]{2,256}@[A-Za-z][A-Za-z0-9.]{1,63}$")
UTR_RE = re.compile(r"^[A-Za-z0-9]{6,64}$")
KEY_ID_RE = re.compile(r"^[A-Za-z0-9_]{6,80}$")
ACTIVE_PAYMENT_STATUSES = (PAYMENT_CREATED, PAYMENT_PENDING, PAYMENT_CAPTURED)
CAPTURED_PAYMENT_STATUSES = (PAYMENT_CAPTURED, PAYMENT_PARTIALLY_REFUNDED, PAYMENT_REFUNDED)
REFUNDABLE_PAYMENT_STATUSES = (PAYMENT_CAPTURED, PAYMENT_PARTIALLY_REFUNDED)
RECONCILIATION_STATUS_LABELS = {
    "pending": "Pending",
    "partially_reconciled": "Partially reconciled",
    "reconciled": "Reconciled",
}
CASH_PROVIDER = "cash"
CASH_METHOD = PAYMENT_METHOD_CASH
CASH_SCOPE = "cash.payment"
CASH_CONFIRM_VALUES = {"1", "on", "true", "yes"}


class PaymentProviderError(ServiceError):
    status_code = 502
    code = "payment_provider_error"


class PaymentNotConfigured(ServiceError):
    status_code = 503
    code = "payment_not_configured"


# --------------------------------------------------------------------------- config

def get_config(tenant_id: int | None = None) -> PaymentConfig | None:
    tenant_id = tenant_id or tenancy.current_tenant_id()
    return db.session.scalar(select(PaymentConfig).where(PaymentConfig.tenant_id == tenant_id))


def _env_razorpay(tenant_id: int) -> dict | None:
    """Single-tenant env fallback, only for tenant 1 and only if live keys are set."""
    cfg = current_app.config
    if tenant_id != 1:
        return None
    key_id = (cfg.get("RAZORPAY_KEY_ID") or "").strip()
    key_secret = (cfg.get("RAZORPAY_KEY_SECRET") or "").strip()
    webhook_secret = (cfg.get("RAZORPAY_WEBHOOK_SECRET") or "").strip()
    if key_id and key_secret:
        return {
            "provider": "razorpay", "key_id": key_id, "key_secret": key_secret,
            "webhook_secret": webhook_secret, "api_base": (cfg.get("RAZORPAY_API_BASE") or "https://api.razorpay.com/v1").rstrip("/"),
        }
    return None


def active_credentials(tenant_id: int | None = None) -> dict | None:
    """Return decrypted live credentials for the workspace or None. Never exposes secrets to templates."""
    tenant_id = tenant_id or tenancy.current_tenant_id()
    row = get_config(tenant_id)
    if row and row.is_enabled and row.provider == "razorpay" and row.key_id and row.key_secret_encrypted:
        secret = decrypt_secret(row.key_secret_encrypted)
        if secret:
            return {
                "provider": "razorpay", "key_id": row.key_id, "key_secret": secret,
                "webhook_secret": decrypt_secret(row.webhook_secret_encrypted),
                "api_base": (current_app.config.get("RAZORPAY_API_BASE") or "https://api.razorpay.com/v1").rstrip("/"),
            }
    return _env_razorpay(tenant_id)


def active_manual_config(tenant_id: int | None = None) -> PaymentConfig | None:
    row = get_config(tenant_id)
    if row and row.is_enabled and row.provider == "manual" and row.upi_vpa:
        return row
    return None


def manual_upi_details(tenant_id: int | None = None) -> dict:
    """Enabled personal/business Google Pay UPI details for QR generation."""
    tenant_id = tenant_id or tenancy.current_tenant_id()
    row = active_manual_config(tenant_id)
    if row is None or not (row.upi_vpa or "").strip():
        raise PaymentNotConfigured(
            "Configure and enable your Google Pay / UPI ID in Payment settings before generating a UPI QR."
        )
    settings = BusinessSettings.get(tenant_id)
    payee_name = (
        (row.payee_name or "").strip()
        or (settings.business_name or "").strip()
        or (current_app.config.get("BILLING_PAYEE_NAME") or "").strip()
        or "BizNova Business"
    )
    return {
        "upi_vpa": row.upi_vpa.strip(),
        "payee_name": payee_name[:120],
        "config": row,
    }


def masked_key_id(key_id: str | None) -> str:
    if not key_id:
        return ""
    if len(key_id) <= 8:
        return key_id[:2] + "…"
    return f"{key_id[:8]}…{key_id[-4:]}"


@atomic_write
def save_config(form, actor) -> PaymentConfig:
    tenant_id = actor.tenant_id
    if not has_permission("settings.manage", actor):
        raise ForbiddenError("Only the workspace owner can change payment settings.")
    validator = FormValidator(form)
    row = get_config(tenant_id)
    raw_provider = str(form.get("provider", "") or "").strip()
    if raw_provider:
        provider = validator.choice("provider", "Provider", {"razorpay", "manual"})
    else:
        # Default to Google Pay / manual UPI when the provider field is omitted.
        provider = row.provider if row else "manual"
    key_id = validator.text("key_id", "Razorpay Key ID", required=False, max_len=80)
    key_secret = form.get("key_secret", "").strip()
    webhook_secret = form.get("webhook_secret", "").strip()
    upi_vpa = validator.text("upi_vpa", "UPI VPA", required=False, max_len=120)
    payee_name = validator.text("payee_name", "Payee name", required=False, max_len=120)
    enabled = str(form.get("is_enabled", "")).lower() in {"1", "true", "on", "yes"}
    if key_id and not KEY_ID_RE.fullmatch(key_id):
        validator.errors["key_id"] = "Enter a valid Razorpay Key ID (letters, digits, underscores)."
    if key_secret and len(key_secret) > 200:
        validator.errors["key_secret"] = "Key secret is too long."
    if webhook_secret and len(webhook_secret) > 200:
        validator.errors["webhook_secret"] = "Webhook secret is too long."
    if upi_vpa and not VPA_RE.fullmatch(upi_vpa):
        validator.errors["upi_vpa"] = "Enter a valid UPI ID such as business@bank."
    validator.raise_if_errors()

    if row is None:
        row = PaymentConfig(tenant_id=tenant_id, provider=provider)
        db.session.add(row)
    if provider == "razorpay":
        if enabled:
            has_id = bool(key_id)
            has_secret = bool(key_secret or row.key_secret_encrypted)
            has_webhook = bool(webhook_secret or row.webhook_secret_encrypted)
            if not (has_id and has_secret):
                validator.errors["key_id"] = "Key ID and Key Secret are required before enabling Razorpay."
            if not has_webhook:
                validator.errors["webhook_secret"] = "Webhook secret is required before enabling Razorpay so webhooks can be verified."
            validator.raise_if_errors()
    elif enabled and not upi_vpa:
        validator.errors["upi_vpa"] = "A UPI ID is required to enable manual UPI collection."
        validator.raise_if_errors()

    row.provider = provider
    row.key_id = key_id or None
    if key_secret:
        row.key_secret_encrypted = encrypt_secret(key_secret)
    if webhook_secret:
        row.webhook_secret_encrypted = encrypt_secret(webhook_secret)
    row.upi_vpa = upi_vpa or None
    row.payee_name = payee_name or None
    row.is_enabled = enabled
    if provider == "manual":
        row.key_secret_encrypted = None
        row.webhook_secret_encrypted = None
    audit.log_event(
        "payments.config_updated", "payment_config", row.id,
        f"Payment provider set to {provider} ({'enabled' if enabled else 'disabled'})",
        details={"provider": provider, "is_enabled": enabled, "upi_vpa": row.upi_vpa},
        user_id=actor.id,
    )
    db.session.commit()
    return row


# --------------------------------------------------------------------------- HTTP

def _razorpay_request(creds: dict, method: str, path: str, payload: dict | None = None, *, idempotency_key: str | None = None) -> dict:
    url = f"{creds['api_base']}/{path.lstrip('/')}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    auth = base64.b64encode(f"{creds['key_id']}:{creds['key_secret']}".encode()).decode("ascii")
    headers = {"Authorization": f"Basic {auth}", "Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    if idempotency_key:
        headers["X-Razorpay-Idempotency-Key"] = idempotency_key[:64]
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=20) as response:
            raw = response.read(2 * 1024 * 1024)
            return json.loads(raw.decode("utf-8")) if raw else {}
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            body = json.loads(exc.read(65536).decode("utf-8"))
            err = body.get("error", {}) if isinstance(body, dict) else {}
            detail = str(err.get("description") or err.get("code") or "")[:200]
        except Exception:
            pass
        current_app.logger.warning(json.dumps({"event": "payment_provider_error", "provider": "razorpay", "status": exc.code, "path": path, "detail": detail}))
        if 400 <= exc.code < 500 and exc.code != 429:
            raise PaymentProviderError(f"Payment provider rejected the request. {detail}".strip(), {"_form": detail or "Provider rejected the request."})
        raise PaymentProviderError("Payment provider is temporarily unavailable. No payment was confirmed; retry shortly.")
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        current_app.logger.warning(json.dumps({"event": "payment_provider_unreachable", "provider": "razorpay", "path": path}))
        raise PaymentProviderError("Could not reach the payment provider. No payment was confirmed; retry shortly.")


# --------------------------------------------------------------------------- helpers

def get_payment_or_404(payment_id: int) -> Payment:
    payment = db.session.get(Payment, payment_id)
    if payment is None or payment.tenant_id != tenancy.current_tenant_id():
        raise NotFoundError("Payment not found.")
    return payment


def get_sale_for_tenant(sale_id: int) -> Sale:
    sale = db.session.get(Sale, sale_id)
    if sale is None or sale.tenant_id != tenancy.current_tenant_id():
        raise NotFoundError("Sale not found.")
    return sale


def reserved_amount(sale_id: int) -> int:
    return int(db.session.scalar(
        select(db.func.coalesce(db.func.sum(Payment.amount_paise), 0)).where(
            Payment.tenant_id == tenancy.current_tenant_id(), Payment.sale_id == sale_id,
            Payment.status.in_(ACTIVE_PAYMENT_STATUSES),
        )
    ) or 0)


def invoice_balance_paise(sale: Sale) -> int:
    """Actual unpaid balance of an invoice (ignores open payment requests)."""
    return max(0, int(sale.total_paise) - int(sale.amount_paid_paise))


def outstanding_paise(sale: Sale) -> int:
    return max(0, int(sale.total_paise) - int(sale.amount_paid_paise) - reserved_amount(sale.id))


def _recompute_sale_payment(sale: Sale) -> None:
    paid = max(0, min(int(sale.total_paise), int(sale.amount_paid_paise)))
    sale.amount_paid_paise = paid
    if paid <= 0:
        sale.payment_status = PAYMENT_UNPAID
    elif paid < int(sale.total_paise):
        sale.payment_status = PAYMENT_PARTIAL
    else:
        sale.payment_status = PAYMENT_PAID


def _apply_capture(payment: Payment, *, method: str | None = None, vpa: str | None = None, utr: str | None = None, provider_payment_id: str | None = None, provider_txn_id: str | None = None, paid_at: datetime | None = None) -> bool:
    """Mark a payment captured once and update the invoice paid amount.

    Captured, partially refunded and fully refunded payments are terminal:
    replaying a capture webhook or checkout verification must never restore
    the invoice's paid amount or erase refund state.
    """
    if payment.status in CAPTURED_PAYMENT_STATUSES:
        return False
    sale = db.session.get(Sale, payment.sale_id)
    if sale is None:
        raise NotFoundError("Sale not found.")
    if sale.status != "completed":
        raise ConflictError("Cannot capture a payment for a voided sale.")
    payment.status = PAYMENT_CAPTURED
    if method:
        payment.method = method[:24]
    if vpa:
        payment.vpa = vpa[:120]
    if utr:
        payment.utr = utr[:64]
    if provider_payment_id:
        payment.provider_payment_id = provider_payment_id[:120]
    if provider_txn_id:
        payment.provider_txn_id = provider_txn_id[:120]
    payment.paid_at = paid_at or utcnow()
    payment.failure_reason = None
    sale.amount_paid_paise = min(int(sale.total_paise), int(sale.amount_paid_paise) + int(payment.amount_paise))
    _recompute_sale_payment(sale)
    return True


def _sale_payload(sale: Sale) -> dict:
    return {
        "id": sale.id, "invoice_no": sale.invoice_no or sale.reference,
        "total_paise": sale.total_paise, "amount_paid_paise": sale.amount_paid_paise,
        "payment_status": sale.payment_status, "balance_due_paise": max(0, sale.total_paise - sale.amount_paid_paise),
    }


# --------------------------------------------------------------------------- cash payments

def payment_method_group(provider: str | None, method: str | None) -> str:
    """Group a stored payment into cash / UPI / other without guessing from invoice totals."""
    p = (provider or "").strip().lower()
    m = (method or "").strip().lower()
    if p == CASH_PROVIDER or m == "cash":
        return "cash"
    if m in ("upi", "upi_manual") or "upi" in m:
        return "upi"
    if p == "razorpay" and m not in ("card", "netbanking", "wallet", "emi"):
        return "upi"
    return "other"


def _cash_reference(tenant_id: int, payment_id: int) -> str:
    return f"CASH-{tenant_id}-{payment_id:06d}"


def _cash_paid_at(payment_date: date, tz_name: str | None) -> datetime:
    """Store the selected business date with the current business-local time as naive UTC."""
    local_now = business_now(tz_name)
    local_dt = datetime.combine(payment_date, local_now.time().replace(tzinfo=None, microsecond=0))
    return local_to_utc_naive(local_dt, tz_name)


def add_cash_payment_record(
    sale: Sale,
    amount_paise: int,
    *,
    payment_date: date,
    actor_id: int | None,
    idempotency_key: str,
    note: str | None = None,
) -> Payment:
    """Insert and capture a CASH payment inside the caller's transaction.

    The caller owns the write reservation and commit. The invoice's paid amount
    is updated exclusively through ``_apply_capture`` so a failed capture can
    never leave an invoice falsely marked paid.
    """
    payment = Payment(
        tenant_id=sale.tenant_id, branch_id=sale.branch_id, sale_id=sale.id,
        provider=CASH_PROVIDER, idempotency_key=(idempotency_key or "")[:80],
        amount_paise=int(amount_paise), currency="INR", status=PAYMENT_CREATED,
        method=CASH_METHOD, created_by=actor_id,
    )
    db.session.add(payment)
    db.session.flush()
    payment.provider_order_id = _cash_reference(sale.tenant_id, payment.id)
    settings = BusinessSettings.get(sale.tenant_id)
    tz_name = settings.timezone if settings else None
    if not _apply_capture(payment, method=CASH_METHOD, paid_at=_cash_paid_at(payment_date, tz_name)):
        raise ConflictError("The cash payment could not be recorded for this invoice.")
    return payment


@atomic_write
def record_cash_payment(
    sale_id: int, form, actor, idempotency_key: str | None = None, *,
    require_confirmation: bool = True,
) -> tuple[Payment, bool]:
    """Record cash actually received against an outstanding invoice.

    Returns ``(payment, created)``. Retrying the same request key with the same
    input returns the original cash payment instead of creating a duplicate.
    """
    if not has_permission("payments.manage", actor):
        raise ForbiddenError("Your role does not allow recording cash payments.")
    sale = get_sale_for_tenant(sale_id)
    if sale.status != STATUS_COMPLETED:
        raise ConflictError("Voided invoices cannot take a cash payment.")
    settings = BusinessSettings.get(sale.tenant_id)
    tz_name = settings.timezone if settings else None
    today = business_today(tz_name)
    validator = FormValidator(form)
    amount = validator.money("amount", "Cash received", required=True)
    if amount is not None and amount <= 0:
        validator.errors.setdefault("amount", "Cash received must be greater than zero.")
    payment_date = validator.date("payment_date", "Payment date", required=True)
    if payment_date is not None and payment_date > today:
        validator.errors["payment_date"] = "Payment date cannot be in the future."
    note = validator.text("note", "Note / receipt reference", required=False, max_len=120)
    if require_confirmation and str(form.get("confirm_received", "")).strip().lower() not in CASH_CONFIRM_VALUES:
        validator.errors["confirm_received"] = "Confirm that you counted this cash and received it for this invoice."
    validator.raise_if_errors()
    key = (idempotency_key if idempotency_key is not None else (form.get("idempotency_key") or "")).strip()
    if not 8 <= len(key) <= 80:
        raise ValidationError("Missing cash payment request key. Reload the page and try again.", {"_form": "Reload the page and try again."})
    request_hash = idempotency.payload_hash({
        "sale_id": sale.id, "amount_paise": amount, "payment_date": payment_date.isoformat(), "note": note or "",
    })
    # Check the request key before balance checks so retrying the request that
    # settled an invoice returns the original payment instead of a false
    # "already fully paid" error. A first-time key that fails balance checks is
    # rolled back together with its reservation by @atomic_write.
    record, replay = idempotency.reserve(key, CASH_SCOPE, request_hash)
    if replay is not None:
        payment = get_payment_or_404(replay["payment_id"])
        db.session.commit()
        return payment, False
    outstanding = invoice_balance_paise(sale)
    if outstanding <= 0:
        raise ConflictError("This invoice is already fully paid and reconciled.")
    if amount > outstanding:
        validator.errors["amount"] = (
            f"Cash received exceeds the outstanding balance of {outstanding / 100:.2f}."
        )
        validator.raise_if_errors()
    try:
        payment = add_cash_payment_record(
            sale, amount, payment_date=payment_date, actor_id=getattr(actor, "id", None),
            idempotency_key=key, note=note or None,
        )
        closed = _close_pending_manual_requests(sale, actor, exclude_id=payment.id)
        remaining = invoice_balance_paise(sale)
        staff_name = getattr(actor, "display_name", None) or getattr(actor, "username", None) or f"User #{getattr(actor, 'id', '')}"
        invoice_ref = sale.invoice_no or sale.reference
        audit.log_event(
            "cash.payment_recorded", "payment", payment.id,
            f"Recorded cash payment of {amount / 100:.2f} INR for invoice {invoice_ref} ({payment.provider_order_id})",
            details={
                "sale_id": sale.id, "invoice_no": invoice_ref, "amount_paise": amount,
                "payment_date": payment_date.isoformat(), "reference": payment.provider_order_id,
                "method": CASH_METHOD, "provider": CASH_PROVIDER, "note": note or "",
                "outstanding_before_paise": outstanding, "outstanding_after_paise": remaining,
                "recorded_by_user_id": getattr(actor, "id", None), "recorded_by": staff_name,
                "closed_pending_requests": closed,
            },
            user_id=getattr(actor, "id", None),
        )
        idempotency.finish(record, {"payment_id": payment.id})
        db.session.commit()
        return payment, True
    except Exception:
        db.session.rollback()
        raise


def _collections_breakdown(start_date: date, end_date: date, tz_name: str | None) -> dict:
    """Captured payment collections net of refunds, grouped by real payment method."""
    start_utc, _ = local_day_bounds_utc(start_date, tz_name)
    _, end_utc = local_day_bounds_utc(end_date, tz_name)
    tenant_id = tenancy.current_tenant_id()
    rows = db.session.execute(
        select(Payment.provider, Payment.method, Payment.amount_paise, Payment.amount_refunded_paise)
        .join(Sale, Sale.id == Payment.sale_id)
        .where(
            Payment.tenant_id == tenant_id, Sale.tenant_id == tenant_id, Sale.status == STATUS_COMPLETED,
            Payment.status.in_(CAPTURED_PAYMENT_STATUSES), Payment.paid_at.is_not(None),
            Payment.paid_at >= start_utc, Payment.paid_at < end_utc,
        )
    ).all()
    groups = {"cash": 0, "upi": 0, "other": 0}
    counts = {"cash": 0, "upi": 0, "other": 0}
    for provider, method, amount_paise, refunded_paise in rows:
        group = payment_method_group(provider, method)
        groups[group] += max(0, int(amount_paise or 0) - int(refunded_paise or 0))
        counts[group] += 1
    groups["total"] = groups["cash"] + groups["upi"] + groups["other"]
    counts["total"] = counts["cash"] + counts["upi"] + counts["other"]
    return {"amounts": groups, "counts": counts}


def collections_breakdown(start_date: date, end_date: date, tz_name: str | None = None) -> dict:
    """Public tenant-scoped cash / UPI / other collection totals for a local date range (inclusive)."""
    if tz_name is None:
        settings = BusinessSettings.get(tenancy.current_tenant_id())
        tz_name = settings.timezone if settings else None
    return _collections_breakdown(start_date, end_date, tz_name)


def cash_dashboard(
    *, q: str = "", date_from: str = "", date_to: str = "", page: int = 1, per_page: int = 20,
) -> dict:
    """Cash collection analytics and cash transaction history from recorded Payment rows."""
    tenant_id = tenancy.current_tenant_id()
    settings = BusinessSettings.get(tenant_id)
    tz_name = settings.timezone if settings else None
    today = business_today(tz_name)
    week_start = today - timedelta(days=today.weekday())
    month_start = today.replace(day=1)
    ranges = {
        "today": _collections_breakdown(today, today, tz_name),
        "week": _collections_breakdown(week_start, today, tz_name),
        "month": _collections_breakdown(month_start, today, tz_name),
    }

    term = (q or "").strip()[:160]
    from_date, from_ok = _parse_filter_date(date_from)
    to_date, to_ok = _parse_filter_date(date_to)
    filter_errors: list[str] = []
    if not from_ok:
        filter_errors.append("The From date was not valid and was ignored.")
    if not to_ok:
        filter_errors.append("The To date was not valid and was ignored.")
    if from_date and to_date and from_date > to_date:
        filter_errors.append("The From date must be on or before the To date.")

    stmt = (
        select(Payment)
        .join(Sale, Sale.id == Payment.sale_id)
        .where(
            Payment.tenant_id == tenant_id, Sale.tenant_id == tenant_id, Sale.status == STATUS_COMPLETED,
            or_(Payment.provider == CASH_PROVIDER, func.lower(Payment.method) == "cash"),
            Payment.status.in_(CAPTURED_PAYMENT_STATUSES),
        )
    )
    if from_date:
        start_utc, _ = local_day_bounds_utc(from_date, tz_name)
        stmt = stmt.where(Payment.paid_at >= start_utc)
    if to_date:
        _, end_utc = local_day_bounds_utc(to_date, tz_name)
        stmt = stmt.where(Payment.paid_at < end_utc)
    if term:
        stmt = stmt.where(or_(
            Sale.invoice_no.contains(term, autoescape=True),
            Sale.reference.contains(term, autoescape=True),
            Sale.customer_name.contains(term, autoescape=True),
            Payment.provider_order_id.contains(term, autoescape=True),
            Payment.utr.contains(term, autoescape=True),
        ))
    try:
        page = max(1, min(int(page or 1), 100000))
    except (TypeError, ValueError):
        page = 1
    pagination = db.paginate(
        stmt.order_by(Payment.paid_at.desc(), Payment.id.desc()), page=page, per_page=per_page, error_out=False,
    )
    sale_ids = {p.sale_id for p in pagination.items}
    sales = {}
    if sale_ids:
        sales = {
            sale.id: sale for sale in db.session.scalars(
                select(Sale).where(Sale.tenant_id == tenant_id, Sale.id.in_(sale_ids))
            ).all()
        }
    names = _user_display_names([p.created_by for p in pagination.items])
    rows = []
    for payment in pagination.items:
        sale = sales.get(payment.sale_id)
        rows.append({
            "payment": payment,
            "sale": sale,
            "reference": payment.provider_order_id or payment.utr or f"#{payment.id}",
            "invoice_no": (sale.invoice_no or sale.reference) if sale else f"Sale #{payment.sale_id}",
            "customer_name": (sale.customer_name or "Walk-in customer") if sale else "Walk-in customer",
            "amount_paise": int(payment.amount_paise),
            "refunded_paise": int(payment.amount_refunded_paise or 0),
            "net_paise": max(0, int(payment.amount_paise) - int(payment.amount_refunded_paise or 0)),
            "recorded_by": names.get(payment.created_by, "—"),
            "invoice_payment_status": sale.payment_status if sale else "—",
        })

    outstanding_paise = int(db.session.scalar(
        select(func.coalesce(func.sum(Sale.total_paise - Sale.amount_paid_paise), 0))
        .where(Sale.tenant_id == tenant_id, Sale.status == STATUS_COMPLETED, Sale.amount_paid_paise < Sale.total_paise)
    ) or 0)
    outstanding_invoices = int(db.session.scalar(
        select(func.count(Sale.id))
        .where(Sale.tenant_id == tenant_id, Sale.status == STATUS_COMPLETED, Sale.amount_paid_paise < Sale.total_paise)
    ) or 0)
    cash_today_paise = ranges["today"]["amounts"]["cash"]
    cash_today_count = ranges["today"]["counts"]["cash"]
    return {
        "ranges": ranges,
        "today": today,
        "week_start": week_start,
        "month_start": month_start,
        "cash_today_paise": cash_today_paise,
        "cash_today_count": cash_today_count,
        "cash_pending_paise": 0,
        "outstanding_paise": outstanding_paise,
        "outstanding_invoices": outstanding_invoices,
        "rows": rows,
        "pagination": pagination,
        "filters": {
            "q": term, "from": (from_date.isoformat() if from_date else (date_from or "").strip()),
            "to": (to_date.isoformat() if to_date else (date_to or "").strip()),
        },
        "filter_errors": filter_errors,
    }


# --------------------------------------------------------------------------- dynamic UPI QR

def upi_payment_details(sale: Sale | int, *, amount_paise: int | None = None) -> dict:
    """Build a dynamic UPI intent (and QR metadata) for an unpaid invoice.

    Works with Google Pay and any NPCI UPI-compatible app via the standard
    ``upi://pay`` URI. No provider API is called and generation never changes
    invoice payment state.
    """
    if not isinstance(sale, Sale):
        sale = get_sale_for_tenant(int(sale))
    if sale.tenant_id != tenancy.current_tenant_id():
        raise NotFoundError("Sale not found.")
    if sale.status != STATUS_COMPLETED:
        raise ConflictError("Voided invoices cannot take a UPI payment.")
    balance = invoice_balance_paise(sale)
    if balance <= 0:
        raise ConflictError("This invoice is already fully paid. No UPI QR is needed.")
    amount = balance if amount_paise is None else int(amount_paise)
    if amount <= 0:
        raise ValidationError("UPI QR amount must be greater than zero.", {"amount": "Enter an amount greater than zero."})
    if amount > balance:
        raise ValidationError(
            "Excess payment detected: amount exceeds the outstanding balance.",
            {"amount": f"Maximum collectible via this QR is {balance / 100:.2f}."},
        )
    details = manual_upi_details(sale.tenant_id)
    invoice_no = sale.invoice_no or sale.reference or f"S{sale.id}"
    amount_text = f"{Decimal(amount) / 100:.2f}"
    params = urllib.parse.urlencode({
        "pa": details["upi_vpa"],
        "pn": details["payee_name"],
        "am": amount_text,
        "cu": "INR",
        "tn": f"Invoice {invoice_no}"[:50],
        "tr": f"BN{sale.tenant_id}-{sale.id}-{amount}"[:35],
    })
    uri = f"upi://pay?{params}"
    return {
        "sale": sale,
        "invoice_no": invoice_no,
        "invoice_date": sale.business_date,
        "customer_name": sale.customer_name or "Walk-in customer",
        "total_paise": int(sale.total_paise),
        "paid_paise": int(sale.amount_paid_paise),
        "outstanding_paise": balance,
        "amount_paise": amount,
        "amount_text": amount_text,
        "upi_vpa": details["upi_vpa"],
        "payee_name": details["payee_name"],
        "upi_uri": uri,
        "uri": uri,
    }


def upi_qr_png(sale: Sale | int, *, amount_paise: int | None = None) -> bytes:
    details = upi_payment_details(sale, amount_paise=amount_paise)
    return qr_png_bytes(details["upi_uri"])


# --------------------------------------------------------------------------- create payment

@atomic_write
def create_payment(sale_id: int, form, actor, idempotency_key: str, channel: str = "upi") -> tuple[Payment, bool]:
    if not has_permission("payments.manage", actor):
        raise ForbiddenError("Your role does not allow creating payment requests.")
    sale = get_sale_for_tenant(sale_id)
    tenant_id = sale.tenant_id
    validator = FormValidator(form)
    amount = validator.money("amount", "Amount", required=True)
    validator.raise_if_errors()
    if sale.status != "completed":
        raise ConflictError("This sale is voided and cannot take a payment.")
    if amount is None or amount <= 0:
        raise ValidationError("Payment amount must be greater than zero.", {"amount": "Enter an amount greater than zero."})
    key = (idempotency_key or "").strip()
    if not 8 <= len(key) <= 80:
        raise ValidationError("Missing payment request key. Reload the page and try again.", {"_form": "Reload the page and try again."})
    request_hash = idempotency.payload_hash({"sale_id": sale.id, "amount_paise": amount, "channel": channel})
    record, replay = idempotency.reserve(key, "payment.create", request_hash)
    if replay is not None:
        payment = get_payment_or_404(replay["payment_id"])
        db.session.commit()
        return payment, False
    try:
        outstanding = outstanding_paise(sale)
        if amount > outstanding:
            raise ValidationError("Amount exceeds the unpaid balance.", {"amount": f"Maximum available to collect is {outstanding / 100:.2f}."})
        rzp = active_credentials(tenant_id)
        manual = active_manual_config(tenant_id)
        if rzp:
            provider = "razorpay"
        elif manual:
            provider = "manual"
        else:
            raise PaymentNotConfigured("No payment provider is configured and enabled for this workspace. An owner can configure Razorpay or manual UPI in Payment settings.")

        payment = Payment(
            tenant_id=tenant_id, branch_id=sale.branch_id, sale_id=sale.id, provider=provider,
            idempotency_key=key, amount_paise=amount, currency="INR",
            status=PAYMENT_CREATED, created_by=actor.id,
        )
        db.session.add(payment)
        db.session.flush()
        receipt = (sale.invoice_no or sale.reference or f"S{sale.id}")[:40]

        if provider == "razorpay":
            order = _razorpay_request(rzp, "POST", "orders", {
                "amount": amount, "currency": "INR", "receipt": receipt,
                "notes": {"tenant_id": str(tenant_id), "sale_id": str(sale.id), "payment_id": str(payment.id), "invoice_no": receipt},
            }, idempotency_key=f"order-{payment.id}-{key}")
            order_id = order.get("id")
            if not order_id or int(order.get("amount") or 0) != amount:
                raise PaymentProviderError("Payment provider returned an unexpected order. No payment was confirmed; retry.")
            payment.provider_order_id = str(order_id)[:120]
            if channel == "upi_qr":
                try:
                    qr = _razorpay_request(rzp, "POST", "payments/qr_codes", {
                        "type": "upi_qr", "name": (current_app.config.get("BILLING_PAYEE_NAME") or "BizNova Business"),
                        "usage": "single_use", "fixed_amount": True, "payment_amount": amount, "currency": "INR",
                        "description": f"Invoice {receipt}"[:255],
                        "notes": {"tenant_id": str(tenant_id), "sale_id": str(sale.id), "payment_id": str(payment.id)},
                        "close_by": int((utcnow() + timedelta(minutes=30)).timestamp()),
                    }, idempotency_key=f"qr-{payment.id}-{key}")
                    if qr.get("id"):
                        payment.provider_qr_id = str(qr["id"])[:120]
                        payment.qr_image_url = str(qr.get("image_url") or "")[:1000] or None
                        payment.upi_uri = str(qr.get("upi_uri") or qr.get("image_url") or "")[:2000] or None
                except PaymentProviderError:
                    # Order still exists and checkout verification remains available.
                    payment.upi_uri = None
            payment.status = PAYMENT_PENDING
        else:
            tr = f"BN{tenant_id}-{sale.id}-{payment.id}"[:35]
            amt = f"{Decimal(amount) / 100:.2f}"
            params = urllib.parse.urlencode({
                "pa": manual.upi_vpa, "pn": (manual.payee_name or current_app.config.get("BILLING_PAYEE_NAME") or "BizNova Business"),
                "am": amt, "cu": "INR", "tn": f"Invoice {receipt}"[:50], "tr": tr,
            })
            payment.upi_uri = f"upi://pay?{params}"
            payment.status = PAYMENT_PENDING
            payment.provider_order_id = tr

        audit.log_event(
            "payment.created", "payment", payment.id,
            f"Payment of {amount / 100:.2f} INR initiated for sale {sale.invoice_no or sale.reference} ({provider})",
            details={"sale_id": sale.id, "amount_paise": amount, "provider": provider, "status": payment.status},
            user_id=actor.id,
        )
        idempotency.finish(record, {"payment_id": payment.id})
        db.session.commit()
        return payment, True
    except Exception:
        db.session.rollback()
        raise


def _utr_in_use(tenant_id: int, utr: str, *, exclude_payment_id: int | None = None) -> bool:
    stmt = select(Payment.id).where(
        Payment.tenant_id == tenant_id,
        Payment.utr.is_not(None),
        func.lower(Payment.utr) == utr.strip().lower(),
    )
    if exclude_payment_id is not None:
        stmt = stmt.where(Payment.id != exclude_payment_id)
    return db.session.scalar(stmt.limit(1)) is not None


# --------------------------------------------------------------------------- manual confirmation (legacy request flow)

@atomic_write
def record_manual_payment(payment_id: int, form, actor) -> Payment:
    if not has_permission("payments.manage", actor):
        raise ForbiddenError("Your role does not allow recording payments.")
    payment = get_payment_or_404(payment_id)
    if payment.provider != "manual":
        raise ConflictError("Razorpay payments must be verified through the provider or its signed webhook; manual confirmation is not allowed.")
    if payment.status == PAYMENT_CAPTURED:
        raise ConflictError("This payment is already recorded as received.")
    if payment.status == PAYMENT_FAILED:
        raise ConflictError("This payment request was closed. Reconcile the invoice from the bank statement instead.")
    validator = FormValidator(form)
    utr = validator.text("utr", "UPI / bank reference (UTR)", required=True, max_len=64)
    if utr and not UTR_RE.fullmatch(utr):
        validator.errors["utr"] = "Use 6–64 letters and digits with no spaces."
    if form.get("confirm_received") not in {"1", "on", "true", "yes"}:
        validator.errors["confirm_received"] = "Confirm that the full amount was received in your bank account."
    validator.raise_if_errors()
    if payment.amount_paise <= 0:
        raise ValidationError("Invalid payment amount.")
    sale = db.session.get(Sale, payment.sale_id)
    if sale is None or sale.tenant_id != payment.tenant_id:
        raise NotFoundError("Sale not found.")
    if sale.status != STATUS_COMPLETED:
        raise ConflictError("This invoice is voided and cannot be reconciled.")
    outstanding = invoice_balance_paise(sale)
    if outstanding <= 0:
        raise ConflictError("This invoice is already fully paid and reconciled.")
    if payment.amount_paise > outstanding:
        raise ValidationError(
            "Excess payment detected: payment request exceeds the outstanding balance.",
            {"amount": f"Outstanding balance is {outstanding / 100:.2f}."},
        )
    if _utr_in_use(payment.tenant_id, utr, exclude_payment_id=payment.id):
        raise ConflictError("That UPI / bank reference is already recorded against another payment. Check your bank statement.")
    cfg = get_config(payment.tenant_id)
    _apply_capture(payment, method="upi_manual", vpa=(cfg.upi_vpa if cfg else None), utr=utr)
    _close_pending_manual_requests(sale, actor, exclude_id=payment.id)
    audit.log_event(
        "payment.recorded_manually", "payment", payment.id,
        f"Recorded manual UPI payment of {payment.amount_paise / 100:.2f} INR (UTR {utr})",
        details={"sale_id": payment.sale_id, "utr": utr, "amount_paise": payment.amount_paise, "verification": "manually_confirmed_by_staff"},
        user_id=actor.id,
    )
    db.session.commit()
    return payment


def _close_pending_manual_requests(sale: Sale, actor, *, exclude_id: int | None = None) -> int:
    """Close stale open manual UPI requests once a bank credit is recorded.

    Captured/refunded payment records are never touched; only pending manual
    requests that would otherwise stay open forever are marked failed.
    """
    pending = db.session.scalars(select(Payment).where(
        Payment.tenant_id == sale.tenant_id,
        Payment.sale_id == sale.id,
        Payment.provider == "manual",
        Payment.status.in_((PAYMENT_CREATED, PAYMENT_PENDING)),
    )).all()
    closed = 0
    for row in pending:
        if exclude_id is not None and row.id == exclude_id:
            continue
        row.status = PAYMENT_FAILED
        row.failure_reason = "Closed by manual UPI reconciliation."
        closed += 1
        audit.log_event(
            "payment.request_closed", "payment", row.id,
            f"Closed open manual payment request #{row.id} after reconciling {sale.invoice_no or sale.reference}",
            details={"sale_id": sale.id, "status": PAYMENT_FAILED, "reason": "superseded_by_reconciliation"},
            user_id=actor.id,
        )
    return closed


# --------------------------------------------------------------------------- manual UPI reconciliation

RECONCILIATION_FILTERS = ("open", "unpaid", "partial", "paid", "all")
RECONCILIATION_CONFIRM_VALUES = {"1", "on", "true", "yes"}


def reconciliation_status(sale: Sale) -> str:
    """Derive the reconciliation state from the invoice's recorded balance."""
    if int(sale.total_paise or 0) <= int(sale.amount_paid_paise or 0):
        return "reconciled"
    if int(sale.amount_paid_paise or 0) > 0:
        return "partially_reconciled"
    return "pending"


def _user_display_names(user_ids) -> dict[int, str]:
    ids = {int(uid) for uid in user_ids if uid}
    if not ids:
        return {}
    rows = db.session.execute(
        select(User.id, User.display_name, User.username).where(User.id.in_(ids))
    ).all()
    return {uid: (display_name or username or f"User #{uid}") for uid, display_name, username in rows}


def _parse_filter_date(raw: str | None) -> tuple[date | None, bool]:
    text = (raw or "").strip()
    if not text:
        return None, True
    try:
        return datetime.strptime(text, "%Y-%m-%d").date(), True
    except ValueError:
        return None, False


def sale_payment_history(sale_id: int) -> list[dict]:
    """All payment attempts/records for one invoice with staff names, newest first."""
    sale = get_sale_for_tenant(sale_id)
    rows = db.session.scalars(
        select(Payment).where(Payment.tenant_id == sale.tenant_id, Payment.sale_id == sale.id)
        .order_by(Payment.id.desc())
    ).all()
    names = _user_display_names([p.created_by for p in rows])
    return [{"payment": p, "staff_name": names.get(p.created_by, "—")} for p in rows]


def reconciliation_dashboard(
    *, q: str = "", status: str = "open", date_from: str = "", date_to: str = "",
    page: int = 1, per_page: int = 15,
) -> dict:
    """Manual UPI reconciliation dashboard data with metrics, filters and history.

    All amounts come from real Sale/Payment rows; nothing here mutates an invoice.
    """
    tenant_id = tenancy.current_tenant_id()
    if status not in RECONCILIATION_FILTERS:
        status = "open"
    term = (q or "").strip()[:160]
    from_date, from_ok = _parse_filter_date(date_from)
    to_date, to_ok = _parse_filter_date(date_to)
    filter_errors: list[str] = []
    if not from_ok:
        filter_errors.append("The From date was not valid and was ignored.")
    if not to_ok:
        filter_errors.append("The To date was not valid and was ignored.")
    if from_date and to_date and from_date > to_date:
        filter_errors.append("The From date must be on or before the To date.")

    completed = (Sale.tenant_id == tenant_id, Sale.status == STATUS_COMPLETED)
    stmt = select(Sale).where(*completed)
    if status == "open":
        stmt = stmt.where(Sale.amount_paid_paise < Sale.total_paise)
    elif status == "unpaid":
        stmt = stmt.where(Sale.amount_paid_paise <= 0, Sale.amount_paid_paise < Sale.total_paise)
    elif status == "partial":
        stmt = stmt.where(Sale.amount_paid_paise > 0, Sale.amount_paid_paise < Sale.total_paise)
    elif status == "paid":
        stmt = stmt.where(Sale.amount_paid_paise >= Sale.total_paise)
    if from_date:
        stmt = stmt.where(Sale.business_date >= from_date)
    if to_date:
        stmt = stmt.where(Sale.business_date <= to_date)
    if term:
        matching_utr_sales = select(Payment.sale_id).where(
            Payment.tenant_id == tenant_id,
            Payment.utr.is_not(None),
            Payment.utr.contains(term, autoescape=True),
        )
        stmt = stmt.where(or_(
            Sale.invoice_no.contains(term, autoescape=True),
            Sale.reference.contains(term, autoescape=True),
            Sale.customer_name.contains(term, autoescape=True),
            Sale.id.in_(matching_utr_sales),
        ))
    if status in ("open", "unpaid", "partial"):
        order = (Sale.business_date.asc(), Sale.id.asc())
    else:
        order = (Sale.business_date.desc(), Sale.id.desc())
    try:
        page = max(1, min(int(page or 1), 100000))
    except (TypeError, ValueError):
        page = 1
    pagination = db.paginate(stmt.order_by(*order), page=page, per_page=per_page, error_out=False)

    sale_ids = [sale.id for sale in pagination.items]
    payments_by_sale: dict[int, list[Payment]] = {}
    if sale_ids:
        payment_rows_ = db.session.scalars(
            select(Payment).where(Payment.tenant_id == tenant_id, Payment.sale_id.in_(sale_ids))
            .order_by(Payment.id.desc())
        ).all()
        for payment in payment_rows_:
            payments_by_sale.setdefault(payment.sale_id, []).append(payment)
    rows = []
    for sale in pagination.items:
        related = payments_by_sale.get(sale.id, [])
        utrs = []
        for payment in related:
            if payment.utr and payment.utr not in utrs:
                utrs.append(payment.utr)
        recon_status = reconciliation_status(sale)
        rows.append({
            "sale": sale,
            "invoice_no": sale.invoice_no or sale.reference,
            "customer_name": sale.customer_name or "Walk-in customer",
            "invoice_date": sale.business_date,
            "total_paise": int(sale.total_paise),
            "paid_paise": int(sale.amount_paid_paise),
            "balance_paise": invoice_balance_paise(sale),
            "payment_status": sale.payment_status,
            "reconciliation_status": recon_status,
            "reconciliation_label": RECONCILIATION_STATUS_LABELS.get(recon_status, recon_status),
            "utrs": utrs,
            "utr_text": ", ".join(utrs),
        })

    total_outstanding = int(db.session.scalar(
        select(func.coalesce(func.sum(Sale.total_paise - Sale.amount_paid_paise), 0))
        .where(*completed, Sale.amount_paid_paise < Sale.total_paise)
    ) or 0)
    pending_invoices = int(db.session.scalar(
        select(func.count(Sale.id))
        .where(*completed, Sale.amount_paid_paise <= 0, Sale.amount_paid_paise < Sale.total_paise)
    ) or 0)
    partially_paid = int(db.session.scalar(
        select(func.count(Sale.id))
        .where(*completed, Sale.amount_paid_paise > 0, Sale.amount_paid_paise < Sale.total_paise)
    ) or 0)
    reconciled_invoices = int(db.session.scalar(
        select(func.count(Sale.id))
        .where(*completed, Sale.amount_paid_paise >= Sale.total_paise)
    ) or 0)
    total_reconciled = int(db.session.scalar(
        select(func.coalesce(func.sum(Payment.amount_paise - func.coalesce(Payment.amount_refunded_paise, 0)), 0))
        .where(Payment.tenant_id == tenant_id, Payment.status.in_(CAPTURED_PAYMENT_STATUSES))
    ) or 0)

    history_payments = db.session.scalars(
        select(Payment).where(
            Payment.tenant_id == tenant_id, Payment.status.in_(CAPTURED_PAYMENT_STATUSES),
        ).order_by(Payment.paid_at.desc(), Payment.id.desc()).limit(25)
    ).all()
    history_sale_ids = {p.sale_id for p in history_payments}
    history_sales = {}
    if history_sale_ids:
        history_sales = {
            sale.id: sale for sale in db.session.scalars(
                select(Sale).where(Sale.tenant_id == tenant_id, Sale.id.in_(history_sale_ids))
            ).all()
        }
    history_names = _user_display_names([p.created_by for p in history_payments])
    history = [
        {
            "payment": p,
            "sale": history_sales.get(p.sale_id),
            "staff_name": history_names.get(p.created_by, "—"),
        }
        for p in history_payments
    ]
    summary = reconciliation_summary(tenant_id)
    return {
        "invoices": rows,
        "pagination": pagination,
        "filters": {
            "q": term, "status": status, "from": (from_date.isoformat() if from_date else (date_from or "").strip()),
            "to": (to_date.isoformat() if to_date else (date_to or "").strip()),
        },
        "filter_errors": filter_errors,
        "total_outstanding_paise": total_outstanding,
        "total_reconciled_paise": total_reconciled,
        "pending_invoices": pending_invoices,
        "partially_paid_invoices": partially_paid,
        "reconciled_invoices": reconciled_invoices,
        "history": history,
        "exceptions": summary["exceptions"],
        "totals": summary["totals"],
        "captured_total": summary["captured_total"],
        "refunded_total": summary["refunded_total"],
        "net_captured": summary["net_captured"],
        "pending_count": summary["pending_count"],
    }


@atomic_write
def reconcile_invoice(sale_id: int, form, actor) -> Payment:
    """Record one verified bank/UPI credit against an invoice.

    Only staff with payments.manage may reconcile. The invoice is marked paid
    only when the accumulated confirmed credits cover the full total; partial
    credits keep it partially paid. Excess amounts and duplicate UTRs are
    rejected before any invoice or payment row is written.
    """
    if not has_permission("payments.manage", actor):
        raise ForbiddenError("Your role does not allow reconciling payments.")
    sale = get_sale_for_tenant(sale_id)
    tenant_id = sale.tenant_id
    if sale.status != STATUS_COMPLETED:
        raise ConflictError("Voided invoices cannot be reconciled.")
    settings = BusinessSettings.get(tenant_id)
    today = business_today(settings.timezone if settings else None)
    validator = FormValidator(form)
    utr = validator.text("utr", "UPI / bank reference (UTR)", required=True, max_len=64)
    if utr and not UTR_RE.fullmatch(utr):
        validator.errors["utr"] = "Use 6–64 letters and digits with no spaces."
    amount = validator.money("amount", "Received amount", required=True)
    if amount is not None and amount <= 0:
        validator.errors.setdefault("amount", "Received amount must be greater than zero.")
    payment_date = validator.date("payment_date", "Payment date", required=True)
    if payment_date is not None and payment_date > today:
        validator.errors["payment_date"] = "Payment date cannot be in the future."
    if str(form.get("confirm_received", "")).strip().lower() not in RECONCILIATION_CONFIRM_VALUES:
        validator.errors["confirm_received"] = (
            "Confirm that you checked the bank / GPay statement and the credit was received."
        )
    outstanding = invoice_balance_paise(sale)
    if outstanding <= 0:
        raise ConflictError("This invoice is already fully paid and reconciled.")
    if amount is not None and amount > 0 and amount > outstanding:
        validator.errors["amount"] = (
            f"Excess payment detected: received amount exceeds the outstanding balance of {outstanding / 100:.2f}."
        )
    validator.raise_if_errors()
    if _utr_in_use(tenant_id, utr):
        raise ConflictError(
            "That UPI / bank reference is already reconciled against another payment. Check the bank statement."
        )

    cfg = get_config(tenant_id)
    vpa = ((cfg.upi_vpa or "").strip() if cfg else "") or None
    payment = Payment(
        tenant_id=tenant_id, branch_id=sale.branch_id, sale_id=sale.id, provider="manual",
        idempotency_key=f"reconcile-{uuid4().hex}"[:80], amount_paise=amount, currency="INR",
        status=PAYMENT_CREATED, method="UPI", vpa=vpa, utr=utr, created_by=actor.id,
    )
    db.session.add(payment)
    db.session.flush()
    paid_at = datetime.combine(payment_date, time(12, 0))
    if not _apply_capture(payment, method="UPI", vpa=vpa, utr=utr, paid_at=paid_at):
        raise ConflictError("This payment could not be recorded as received.")
    closed = _close_pending_manual_requests(sale, actor, exclude_id=payment.id)
    remaining = invoice_balance_paise(sale)
    staff_name = getattr(actor, "display_name", None) or getattr(actor, "username", None) or f"User #{actor.id}"
    audit.log_event(
        "payment.reconciled", "payment", payment.id,
        f"Reconciled UPI payment of {amount / 100:.2f} INR for invoice {sale.invoice_no or sale.reference} (UTR {utr})",
        details={
            "sale_id": sale.id, "invoice_no": sale.invoice_no, "utr": utr, "amount_paise": amount,
            "payment_date": payment_date.isoformat(), "outstanding_before_paise": outstanding,
            "outstanding_after_paise": remaining, "method": "UPI", "vpa": vpa,
            "reconciled_by_user_id": actor.id, "reconciled_by": staff_name,
            "closed_pending_requests": closed,
        },
        user_id=actor.id,
    )
    db.session.commit()
    return payment


# --------------------------------------------------------------------------- Razorpay checkout verification

def verify_checkout_payment(payment_id: int, form, actor) -> Payment:
    if not has_permission("payments.manage", actor):
        raise ForbiddenError("Your role does not allow verifying payments.")
    payment = get_payment_or_404(payment_id)
    if payment.provider != "razorpay":
        raise ConflictError("This is not a Razorpay payment.")
    if payment.status == PAYMENT_CAPTURED:
        return payment
    if payment.status in CAPTURED_PAYMENT_STATUSES:
        raise ConflictError("This payment was refunded and cannot be captured again.")
    creds = active_credentials(payment.tenant_id)
    if not creds or creds["provider"] != "razorpay":
        raise PaymentNotConfigured("Razorpay is not configured for this workspace.")
    order_id = str(form.get("razorpay_order_id", "")).strip()
    provider_payment_id = str(form.get("razorpay_payment_id", "")).strip()
    signature = str(form.get("razorpay_signature", "")).strip()
    if not order_id or not provider_payment_id or not signature:
        raise ValidationError("Incomplete payment verification response.", {"_form": "Incomplete payment verification response."})
    if payment.provider_order_id != order_id:
        raise ValidationError("Payment order does not match this record.", {"_form": "Payment order mismatch."})
    expected = hmac.new(creds["key_secret"].encode("utf-8"), f"{order_id}|{provider_payment_id}".encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, signature):
        raise ValidationError("Payment signature verification failed.", {"_form": "Payment signature verification failed."})

    # Signature only proves the checkout response; confirm status and amount via the provider API.
    entity = _razorpay_request(creds, "GET", f"payments/{urllib.parse.quote(provider_payment_id, safe='')}")
    if str(entity.get("order_id") or "") != order_id or int(entity.get("amount") or 0) != payment.amount_paise:
        raise PaymentProviderError("Payment provider reported a different order or amount. No payment was confirmed.")
    status = str(entity.get("status") or "")
    if status == "authorized":
        entity = _razorpay_request(creds, "POST", f"payments/{urllib.parse.quote(provider_payment_id, safe='')}/capture", {
            "amount": payment.amount_paise, "currency": "INR",
        })
        status = str(entity.get("status") or "")
    if status != "captured":
        raise PaymentProviderError("The payment is not captured yet. Check again after the provider confirms it.")

    @atomic_write
    def _finalize():
        current = get_payment_or_404(payment_id)
        if current.status in CAPTURED_PAYMENT_STATUSES:
            db.session.commit()
            return current
        acquirer = entity.get("acquirer_data") if isinstance(entity.get("acquirer_data"), dict) else {}
        utr = acquirer.get("upi_transaction_id") or entity.get("utr")
        changed = _apply_capture(
            current, method=str(entity.get("method") or "unknown"),
            vpa=entity.get("vpa"), utr=str(utr) if utr else None,
            provider_payment_id=str(entity.get("id") or provider_payment_id),
            provider_txn_id=str(entity.get("id") or provider_payment_id),
        )
        if changed:
            audit.log_event(
                "payment.captured", "payment", current.id,
                f"Verified and captured Razorpay payment of {current.amount_paise / 100:.2f} INR",
                details={"sale_id": current.sale_id, "provider_payment_id": provider_payment_id, "source": "checkout_verification"},
                user_id=actor.id,
            )
        db.session.commit()
        return current

    return _finalize()


# --------------------------------------------------------------------------- refunds

def _recompute_return_refund(sales_return: SalesReturn) -> None:
    refunded = int(db.session.scalar(
        select(db.func.coalesce(db.func.sum(Refund.amount_paise), 0)).where(
            Refund.tenant_id == sales_return.tenant_id,
            Refund.sales_return_id == sales_return.id,
            Refund.applied_at.is_not(None),
        )
    ) or 0)
    sales_return.amount_refunded_paise = min(int(sales_return.total_paise), refunded)
    if sales_return.amount_refunded_paise <= 0:
        sales_return.refund_status = REFUND_PENDING
    elif sales_return.amount_refunded_paise < int(sales_return.total_paise):
        sales_return.refund_status = REFUND_PARTIAL
    else:
        sales_return.refund_status = REFUND_REFUNDED


def _apply_refund(refund: Refund) -> bool:
    if refund.applied_at is not None:
        return False
    payment = db.session.get(Payment, refund.payment_id)
    sale = db.session.get(Sale, payment.sale_id) if payment else None
    if payment is None or sale is None:
        raise NotFoundError("Payment not found.")
    remaining = int(payment.amount_paise) - int(payment.amount_refunded_paise or 0)
    if refund.amount_paise > remaining:
        raise ConflictError("Refund amount exceeds the unrefunded payment balance.")
    refund.status = refund.status if refund.status in (REFUND_PROCESSED, MANUAL_REFUND_RECORDED) else REFUND_PROCESSED
    refund.applied_at = utcnow()
    payment.amount_refunded_paise = int(payment.amount_refunded_paise or 0) + int(refund.amount_paise)
    payment.status = PAYMENT_REFUNDED if payment.amount_refunded_paise >= payment.amount_paise else PAYMENT_PARTIALLY_REFUNDED
    sale.amount_paid_paise = max(0, int(sale.amount_paid_paise) - int(refund.amount_paise))
    _recompute_sale_payment(sale)
    if refund.sales_return_id:
        sales_return = db.session.get(SalesReturn, refund.sales_return_id)
        if sales_return:
            _recompute_return_refund(sales_return)
    return True


@atomic_write
def initiate_refund(payment_id: int, form, actor, idempotency_key: str, sales_return_id: int | None = None) -> tuple[Refund, bool]:
    if not has_permission("payments.refund", actor):
        raise ForbiddenError("Your role does not allow refunding payments.")
    payment = get_payment_or_404(payment_id)
    validator = FormValidator(form)
    amount = validator.money("amount", "Refund amount", required=True)
    reason = validator.text("reason", "Refund reason", required=True, max_len=300)
    manual_reference = validator.text("manual_reference", "Refund reference", required=False, max_len=120)
    if reason and len(reason) < 3:
        validator.errors["reason"] = "Please give a short reason (3+ characters)."
    validator.raise_if_errors()
    if payment.status not in REFUNDABLE_PAYMENT_STATUSES:
        raise ConflictError("Only captured payments can be refunded.")
    remaining = int(payment.amount_paise) - int(payment.amount_refunded_paise or 0)
    if amount is None or amount <= 0 or amount > remaining:
        raise ValidationError("Refund amount exceeds the refundable balance.", {"amount": f"Refundable balance is {remaining / 100:.2f}."})
    key = (idempotency_key or "").strip()
    if not 8 <= len(key) <= 80:
        raise ValidationError("Missing refund request key. Reload and retry.", {"_form": "Reload and retry."})
    request_hash = idempotency.payload_hash({"payment_id": payment.id, "amount": amount, "reason": reason, "sales_return_id": sales_return_id})
    record, replay = idempotency.reserve(key, "refund.create", request_hash)
    if replay is not None:
        refund = db.session.get(Refund, replay["refund_id"])
        db.session.commit()
        return refund, False
    try:
        sales_return = None
        if sales_return_id:
            sales_return = db.session.get(SalesReturn, sales_return_id)
            if sales_return is None or sales_return.tenant_id != payment.tenant_id:
                raise NotFoundError("Sales return not found.")
            if sales_return.sale_id != payment.sale_id:
                raise ConflictError("Refund must be linked to a return of the same sale.")
            return_remaining = int(sales_return.total_paise) - int(sales_return.amount_refunded_paise or 0)
            if amount > return_remaining:
                raise ValidationError("Refund exceeds the credit note balance.", {"amount": f"Credit note balance is {return_remaining / 100:.2f}."})

        refund = Refund(
            tenant_id=payment.tenant_id, payment_id=payment.id, sales_return_id=sales_return.id if sales_return else None,
            provider=payment.provider, idempotency_key=key, amount_paise=amount, reason=reason,
            status=REFUND_REQUESTED, created_by=actor.id,
        )
        db.session.add(refund)
        db.session.flush()
        if payment.provider == "razorpay":
            creds = active_credentials(payment.tenant_id)
            if not creds or creds["provider"] != "razorpay":
                raise PaymentNotConfigured("Razorpay is not configured for this workspace.")
            if not payment.provider_payment_id:
                raise ConflictError("This payment has no provider payment reference to refund.")
            result = _razorpay_request(creds, "POST", f"payments/{urllib.parse.quote(payment.provider_payment_id, safe='')}/refund", {
                "amount": amount, "speed": "normal",
                "notes": {"reason": reason[:200], "sale_id": str(payment.sale_id), "sales_return_id": str(sales_return.id) if sales_return else ""},
                "receipt": f"RF-{refund.id}",
            }, idempotency_key=f"refund-{refund.id}-{key}")
            provider_refund_id = result.get("id")
            if not provider_refund_id or int(result.get("amount") or 0) != amount:
                raise PaymentProviderError("Payment provider returned an unexpected refund response. No refund was confirmed.")
            refund.provider_refund_id = str(provider_refund_id)[:120]
            provider_status = str(result.get("status") or "").lower()
            if provider_status == "processed":
                refund.status = REFUND_PROCESSED
            elif provider_status == "failed":
                refund.status = REFUND_FAILED
            else:
                refund.status = REFUND_REQUESTED
        elif payment.provider in ("manual", CASH_PROVIDER):
            if not manual_reference or len(manual_reference) < 4:
                raise ValidationError(
                    "Manual refunds require a payment/reference number.",
                    {"manual_reference": "Enter the cash/bank/UPI refund reference."},
                )
            refund.status = MANUAL_REFUND_RECORDED
            refund.manual_reference = manual_reference
            refund.method = CASH_METHOD if payment.provider == CASH_PROVIDER else "manual"
        else:
            raise ConflictError("Unsupported payment provider.")

        if refund.status in (REFUND_PROCESSED, MANUAL_REFUND_RECORDED):
            _apply_refund(refund)
        audit.log_event(
            "refund.created", "refund", refund.id,
            f"Refund of {amount / 100:.2f} INR initiated for payment #{payment.id} ({refund.status})",
            details={"payment_id": payment.id, "amount_paise": amount, "status": refund.status, "provider_refund_id": refund.provider_refund_id, "sales_return_id": refund.sales_return_id},
            user_id=actor.id,
        )
        idempotency.finish(record, {"refund_id": refund.id})
        db.session.commit()
        return refund, True
    except Exception:
        db.session.rollback()
        raise


# --------------------------------------------------------------------------- webhooks

def _webhook_secrets(tenant_id: int | None = None) -> list[str]:
    """Secrets allowed to sign events for one tenant (or all when unknown).

    A tenant's own Razorpay webhook secret can only authenticate events that
    reference that tenant's payment or refund. The deployment-level env secret
    remains a platform-wide trust root.
    """
    secrets = []
    env_secret = (current_app.config.get("RAZORPAY_WEBHOOK_SECRET") or "").strip()
    if env_secret:
        secrets.append(env_secret)
    query = select(PaymentConfig).where(
        PaymentConfig.provider == "razorpay", PaymentConfig.is_enabled.is_(True),
        PaymentConfig.webhook_secret_encrypted.is_not(None),
    )
    if tenant_id is not None:
        query = query.where(PaymentConfig.tenant_id == tenant_id)
    for row in db.session.scalars(query).all():
        secret = decrypt_secret(row.webhook_secret_encrypted)
        if secret and secret not in secrets:
            secrets.append(secret)
    return secrets


def _signature_valid(raw_body: bytes, signature: str, secret: str) -> bool:
    if not signature or not secret:
        return False
    expected = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature.strip().lower())


def _webhook_referenced_tenant(payload: dict) -> int | None:
    """Resolve which tenant owns the payment/refund named in an unverified payload.

    Only used to pick which webhook secret must validate the signature; no
    payment state is changed before the HMAC check succeeds.
    """
    event_type = str(payload.get("event") or "")
    data = payload.get("payload") if isinstance(payload.get("payload"), dict) else {}

    def entity(section_name: str) -> dict:
        section = data.get(section_name)
        if isinstance(section, dict) and isinstance(section.get("entity"), dict):
            return section["entity"]
        return {}

    if event_type.startswith("payment.") or event_type == "order.paid":
        entity_section = "order" if event_type == "order.paid" else "payment"
        item = entity(entity_section)
        order_id = str(item.get("order_id") or (item.get("id") if event_type == "order.paid" else "") or "")
        provider_payment_id = str(item.get("id") or "") if entity_section == "payment" else ""
        if order_id:
            tenant_id = db.session.scalar(select(Payment.tenant_id).where(
                Payment.provider == "razorpay", Payment.provider_order_id == order_id,
            ))
            if tenant_id is not None:
                return int(tenant_id)
        if provider_payment_id:
            tenant_id = db.session.scalar(select(Payment.tenant_id).where(
                Payment.provider == "razorpay", Payment.provider_payment_id == provider_payment_id,
            ))
            if tenant_id is not None:
                return int(tenant_id)
    elif event_type.startswith("refund."):
        item = entity("refund")
        provider_refund_id = str(item.get("id") or "")
        provider_payment_id = str(item.get("payment_id") or "")
        if provider_refund_id:
            tenant_id = db.session.scalar(select(Refund.tenant_id).where(
                Refund.provider == "razorpay", Refund.provider_refund_id == provider_refund_id,
            ))
            if tenant_id is not None:
                return int(tenant_id)
        if provider_payment_id:
            tenant_id = db.session.scalar(select(Payment.tenant_id).where(
                Payment.provider == "razorpay", Payment.provider_payment_id == provider_payment_id,
            ))
            if tenant_id is not None:
                return int(tenant_id)
    return None


def process_razorpay_webhook(raw_body: bytes, signature: str, event_id: str | None) -> tuple[int, dict]:
    """Verify and apply a Razorpay webhook exactly once. Returns (http_status, body)."""
    all_secrets = _webhook_secrets()
    if not all_secrets:
        return 503, {"status": "not_configured"}
    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        if not any(_signature_valid(raw_body, signature, secret) for secret in all_secrets):
            return 401, {"status": "invalid_signature"}
        return 400, {"status": "invalid_payload"}
    if not isinstance(payload, dict):
        if not any(_signature_valid(raw_body, signature, secret) for secret in all_secrets):
            return 401, {"status": "invalid_signature"}
        return 400, {"status": "invalid_payload"}
    # Verify with only the referenced tenant's secret (plus the deployment
    # secret), so one workspace can never sign captures for another's payment.
    referenced_tenant = _webhook_referenced_tenant(payload)
    candidate_secrets = (_webhook_secrets(referenced_tenant) if referenced_tenant is not None else all_secrets)
    if not any(_signature_valid(raw_body, signature, secret) for secret in candidate_secrets):
        return 401, {"status": "invalid_signature"}
    event_type = str(payload.get("event") or "")[:80]
    if not event_type:
        return 400, {"status": "invalid_payload"}
    event_key = (event_id or payload.get("id") or hashlib.sha256(raw_body).hexdigest())[:160]
    # The write lock must cover the tenant that owns the affected payment.
    token = tenancy.set_context(referenced_tenant or 1, 1)
    try:
        return _record_and_dispatch_webhook(event_type, event_key, payload, raw_body)
    finally:
        tenancy.restore_context(token)


@atomic_write
def _record_and_dispatch_webhook(event_type: str, event_key: str, payload: dict, raw_body: bytes) -> tuple[int, dict]:
    existing = db.session.scalar(select(PaymentWebhookEvent.id).where(
        PaymentWebhookEvent.provider == "razorpay", PaymentWebhookEvent.event_id == event_key,
    ))
    if existing:
        return 200, {"status": "duplicate"}
    record = PaymentWebhookEvent(
        provider="razorpay", event_id=event_key, event_type=event_type, tenant_id=None,
        payload_sha256=hashlib.sha256(raw_body).hexdigest(), outcome="received",
    )
    db.session.add(record)
    db.session.flush()
    outcome, tenant_id = _dispatch_razorpay_event(event_type, payload)
    record.outcome = outcome
    record.tenant_id = tenant_id
    audit.log_event(
        "payment.webhook", "webhook", record.id, f"Razorpay webhook {event_type}: {outcome}",
        details={"event_id": event_key, "event_type": event_type, "outcome": outcome},
    )
    db.session.commit()
    return 200, {"status": outcome}


def _dispatch_razorpay_event(event_type: str, payload: dict) -> tuple[str, int | None]:
    data = payload.get("payload") if isinstance(payload.get("payload"), dict) else {}
    if event_type in ("payment.captured", "payment.authorized", "payment.failed"):
        entity = ((data.get("payment") or {}).get("entity") or {}) if isinstance(data.get("payment"), dict) else {}
        order_id = str(entity.get("order_id") or "")
        provider_payment_id = str(entity.get("id") or "")
        payment = None
        if order_id:
            payment = db.session.scalar(select(Payment).where(Payment.provider == "razorpay", Payment.provider_order_id == order_id))
        if payment is None and provider_payment_id:
            payment = db.session.scalar(select(Payment).where(Payment.provider == "razorpay", Payment.provider_payment_id == provider_payment_id))
        if payment is None:
            return "ignored_unknown_payment", None
        token = tenancy.set_context(payment.tenant_id, payment.branch_id)
        try:
            if event_type == "payment.failed":
                if payment.status in (PAYMENT_CREATED, PAYMENT_PENDING):
                    payment.status = PAYMENT_FAILED
                    payment.failure_reason = str(((entity.get("error_description") or entity.get("error_reason") or "Payment failed")))[:300]
                    payment.provider_payment_id = provider_payment_id or payment.provider_payment_id
                    audit.log_event("payment.failed", "payment", payment.id, f"Razorpay payment failed for sale #{payment.sale_id}", user_id=None)
                    return "marked_failed", payment.tenant_id
                return "already_final", payment.tenant_id
            if int(entity.get("amount") or 0) != int(payment.amount_paise) or str(entity.get("currency") or "INR").upper() != "INR":
                audit.log_event(
                    "payment.webhook_mismatch", "payment", payment.id,
                    f"Webhook amount mismatch for payment #{payment.id}; not captured",
                    details={"expected": payment.amount_paise, "received": entity.get("amount"), "event": event_type},
                )
                return "amount_mismatch", payment.tenant_id
            if event_type == "payment.authorized":
                payment.provider_payment_id = provider_payment_id[:120] or payment.provider_payment_id
                return "authorized_noted", payment.tenant_id
            if payment.status in CAPTURED_PAYMENT_STATUSES:
                return "already_captured", payment.tenant_id
            acquirer = entity.get("acquirer_data") if isinstance(entity.get("acquirer_data"), dict) else {}
            utr = acquirer.get("upi_transaction_id") or entity.get("utr")
            changed = _apply_capture(
                payment, method=str(entity.get("method") or "unknown"), vpa=entity.get("vpa"),
                utr=str(utr) if utr else None, provider_payment_id=provider_payment_id or None,
                provider_txn_id=provider_payment_id or None,
            )
            if not changed:
                return "already_captured", payment.tenant_id
            audit.log_event(
                "payment.captured", "payment", payment.id,
                f"Captured Razorpay payment of {payment.amount_paise / 100:.2f} INR via verified webhook",
                details={"sale_id": payment.sale_id, "provider_payment_id": provider_payment_id, "source": "webhook"},
            )
            return "captured", payment.tenant_id
        finally:
            tenancy.restore_context(token)

    if event_type in ("refund.processed", "refund.failed"):
        entity = ((data.get("refund") or {}).get("entity") or {}) if isinstance(data.get("refund"), dict) else {}
        provider_refund_id = str(entity.get("id") or "")
        provider_payment_id = str(entity.get("payment_id") or "")
        refund = None
        if provider_refund_id:
            refund = db.session.scalar(select(Refund).where(Refund.provider == "razorpay", Refund.provider_refund_id == provider_refund_id))
        if refund is None and provider_refund_id and provider_payment_id:
            # Refund created outside BizNova (e.g. from the Razorpay dashboard): record it against the payment.
            payment = db.session.scalar(select(Payment).where(Payment.provider == "razorpay", Payment.provider_payment_id == provider_payment_id))
            if payment is not None:
                amount = int(entity.get("amount") or 0)
                if amount > 0 and amount <= int(payment.amount_paise) - int(payment.amount_refunded_paise or 0):
                    token = tenancy.set_context(payment.tenant_id, payment.branch_id)
                    try:
                        refund = Refund(
                            tenant_id=payment.tenant_id, payment_id=payment.id, provider="razorpay",
                            provider_refund_id=provider_refund_id[:120], idempotency_key=f"webhook-{provider_refund_id}"[:80],
                            amount_paise=amount, reason="Refund recorded from Razorpay webhook",
                            status=REFUND_REQUESTED, applied_at=None,
                        )
                        db.session.add(refund)
                        db.session.flush()
                    finally:
                        tenancy.restore_context(token)
        if refund is None:
            return "ignored_unknown_refund", None
        token = tenancy.set_context(refund.tenant_id, 1)
        try:
            payment = db.session.get(Payment, refund.payment_id)
            if payment is None:
                return "ignored_unknown_refund", refund.tenant_id
            if event_type == "refund.failed":
                if refund.applied_at is None:
                    refund.status = REFUND_FAILED
                return "refund_failed", refund.tenant_id
            if refund.applied_at is not None:
                return "refund_already_applied", refund.tenant_id
            if int(entity.get("amount") or refund.amount_paise) != int(refund.amount_paise):
                return "refund_amount_mismatch", refund.tenant_id
            refund.status = REFUND_PROCESSED
            changed = _apply_refund(refund)
            if changed:
                audit.log_event(
                    "refund.processed", "refund", refund.id,
                    f"Refund of {refund.amount_paise / 100:.2f} INR processed via Razorpay webhook",
                    details={"payment_id": payment.id, "provider_refund_id": refund.provider_refund_id},
                )
            return "refund_processed", refund.tenant_id
        finally:
            tenancy.restore_context(token)

    if event_type == "order.paid":
        entity = ((data.get("order") or {}).get("entity") or {}) if isinstance(data.get("order"), dict) else {}
        order_id = str(entity.get("id") or "")
        payment = db.session.scalar(select(Payment).where(Payment.provider == "razorpay", Payment.provider_order_id == order_id)) if order_id else None
        return "noted_order_paid", (payment.tenant_id if payment else None)

    return "ignored_event", None


# --------------------------------------------------------------------------- reconciliation & listing

def payment_rows(*, sale_id: int | None = None, limit: int = 200) -> list[Payment]:
    tenant_id = tenancy.current_tenant_id()
    stmt = select(Payment).where(Payment.tenant_id == tenant_id)
    if sale_id:
        stmt = stmt.where(Payment.sale_id == sale_id)
    return db.session.scalars(stmt.order_by(Payment.id.desc()).limit(limit)).all()


def reconciliation_summary(tenant_id: int | None = None) -> dict:
    tenant_id = tenant_id or tenancy.current_tenant_id()
    payments = db.session.scalars(
        select(Payment).where(Payment.tenant_id == tenant_id)
        .options(selectinload(Payment.sale))
        .order_by(Payment.id.desc()).limit(500)
    ).all()
    totals = {status: 0 for status in (PAYMENT_CREATED, PAYMENT_PENDING, PAYMENT_CAPTURED, PAYMENT_FAILED, PAYMENT_REFUNDED, PAYMENT_PARTIALLY_REFUNDED)}
    captured_total = refunded_total = 0
    for p in payments:
        totals[p.status] = totals.get(p.status, 0) + 1
        if p.status in (PAYMENT_CAPTURED, PAYMENT_PARTIALLY_REFUNDED, PAYMENT_REFUNDED):
            captured_total += int(p.amount_paise)
            refunded_total += int(p.amount_refunded_paise or 0)
    exceptions = []
    for p in payments:
        sale = p.sale
        if sale is None:
            continue
        if p.status in (PAYMENT_CAPTURED, PAYMENT_PARTIALLY_REFUNDED, PAYMENT_REFUNDED) and sale.status == "voided":
            exceptions.append({"payment": p, "issue": "Captured payment is linked to a voided sale."})
        elif p.status == PAYMENT_CAPTURED and sale.amount_paid_paise < p.amount_paise:
            exceptions.append({"payment": p, "issue": "Invoice paid amount is lower than this captured payment."})
        elif p.status == PAYMENT_PENDING and p.provider == "razorpay":
            exceptions.append({"payment": p, "issue": "Awaiting provider confirmation (checkout verification or webhook)."})
    return {
        "payments": payments, "totals": totals, "captured_total": captured_total,
        "refunded_total": refunded_total, "net_captured": captured_total - refunded_total,
        "exceptions": exceptions, "pending_count": totals.get(PAYMENT_PENDING, 0),
    }
