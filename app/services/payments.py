"""Real payment-provider integration, verified webhooks, reconciliation and refunds.

Razorpay is called over HTTPS with server-side credentials; no payment is ever
marked captured from a browser callback or an unverified webhook. Workspaces
that only collect UPI manually can configure a VPA and record a payment with
the bank/UTR reference, which is explicitly stored as a manually-recorded
payment (never as a verified provider capture).
"""
import base64
import hashlib
import hmac
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import timedelta
from decimal import Decimal

from flask import current_app
from sqlalchemy import select, update

from app.extensions import db
from app.models import (
    Payment, PaymentConfig, PaymentWebhookEvent, Refund, Sale, SalesReturn, BusinessSettings,
    PAYMENT_CAPTURED, PAYMENT_CREATED, PAYMENT_FAILED, PAYMENT_PENDING,
    PAYMENT_REFUNDED, PAYMENT_PARTIALLY_REFUNDED,
    REFUND_FAILED, REFUND_PROCESSED, REFUND_REQUESTED, MANUAL_REFUND_RECORDED,
    REFUND_PENDING, REFUND_PARTIAL, REFUND_REFUNDED,
    PAYMENT_UNPAID, PAYMENT_PARTIAL, PAYMENT_PAID,
    utcnow,
)
from app.security_crypto import decrypt_secret, encrypt_secret
from app.services import audit, idempotency, tenancy
from app.services.errors import (
    ConflictError, FormValidator, NotFoundError, ServiceError, ValidationError,
)
from app.services.money import parse_paise
from app.services.transactions import atomic_write

VPA_RE = re.compile(r"^[A-Za-z0-9._-]{2,256}@[A-Za-z][A-Za-z0-9.]{1,63}$")
UTR_RE = re.compile(r"^[A-Za-z0-9]{6,64}$")
KEY_ID_RE = re.compile(r"^[A-Za-z0-9_]{6,80}$")
ACTIVE_PAYMENT_STATUSES = (PAYMENT_CREATED, PAYMENT_PENDING, PAYMENT_CAPTURED)
REFUNDABLE_PAYMENT_STATUSES = (PAYMENT_CAPTURED, PAYMENT_PARTIALLY_REFUNDED)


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


def masked_key_id(key_id: str | None) -> str:
    if not key_id:
        return ""
    if len(key_id) <= 8:
        return key_id[:2] + "…"
    return f"{key_id[:8]}…{key_id[-4:]}"


@atomic_write
def save_config(form, actor) -> PaymentConfig:
    tenant_id = actor.tenant_id
    validator = FormValidator(form)
    provider = validator.choice("provider", "Provider", {"razorpay", "manual"})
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

    row = get_config(tenant_id)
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


def _apply_capture(payment: Payment, *, method: str | None = None, vpa: str | None = None, utr: str | None = None, provider_payment_id: str | None = None, provider_txn_id: str | None = None) -> bool:
    """Mark a payment captured once and update the invoice paid amount."""
    if payment.status == PAYMENT_CAPTURED:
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
    payment.paid_at = utcnow()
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


# --------------------------------------------------------------------------- create payment

@atomic_write
def create_payment(sale_id: int, form, actor, idempotency_key: str, channel: str = "upi") -> tuple[Payment, bool]:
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


# --------------------------------------------------------------------------- manual confirmation

@atomic_write
def record_manual_payment(payment_id: int, form, actor) -> Payment:
    payment = get_payment_or_404(payment_id)
    if payment.provider != "manual":
        raise ConflictError("Razorpay payments must be verified through the provider or its signed webhook; manual confirmation is not allowed.")
    if payment.status == PAYMENT_CAPTURED:
        raise ConflictError("This payment is already recorded as received.")
    if payment.status == PAYMENT_FAILED:
        raise ConflictError("This payment attempt failed. Create a new payment instead.")
    validator = FormValidator(form)
    utr = validator.text("utr", "UPI / bank reference (UTR)", required=True, max_len=64)
    if utr and not UTR_RE.fullmatch(utr):
        validator.errors["utr"] = "Use 6–64 letters and digits with no spaces."
    if form.get("confirm_received") not in {"1", "on", "true", "yes"}:
        validator.errors["confirm_received"] = "Confirm that the full amount was received in your bank account."
    validator.raise_if_errors()
    if payment.amount_paise <= 0:
        raise ValidationError("Invalid payment amount.")
    duplicate = db.session.scalar(select(Payment.id).where(
        Payment.tenant_id == payment.tenant_id, Payment.utr == utr, Payment.id != payment.id,
        Payment.status == PAYMENT_CAPTURED,
    ))
    if duplicate:
        raise ConflictError("That UPI / bank reference is already recorded against another payment. Check your bank statement.")
    _apply_capture(payment, method="upi_manual", vpa=(get_config(payment.tenant_id).upi_vpa if get_config(payment.tenant_id) else None), utr=utr)
    audit.log_event(
        "payment.recorded_manually", "payment", payment.id,
        f"Recorded manual UPI payment of {payment.amount_paise / 100:.2f} INR (UTR {utr})",
        details={"sale_id": payment.sale_id, "utr": utr, "amount_paise": payment.amount_paise, "verification": "manually_confirmed_by_staff"},
        user_id=actor.id,
    )
    db.session.commit()
    return payment


# --------------------------------------------------------------------------- Razorpay checkout verification

def verify_checkout_payment(payment_id: int, form, actor) -> Payment:
    payment = get_payment_or_404(payment_id)
    if payment.provider != "razorpay":
        raise ConflictError("This is not a Razorpay payment.")
    if payment.status == PAYMENT_CAPTURED:
        return payment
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
        if current.status == PAYMENT_CAPTURED:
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
        elif payment.provider == "manual":
            if not manual_reference or len(manual_reference) < 4:
                raise ValidationError("Manual refunds require a payment/reference number.", {"manual_reference": "Enter the bank/UPI refund reference."})
            refund.status = MANUAL_REFUND_RECORDED
            refund.manual_reference = manual_reference
            refund.method = "manual"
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

def _webhook_secrets() -> list[str]:
    secrets = []
    env_secret = (current_app.config.get("RAZORPAY_WEBHOOK_SECRET") or "").strip()
    if env_secret:
        secrets.append(env_secret)
    rows = db.session.scalars(select(PaymentConfig).where(
        PaymentConfig.provider == "razorpay", PaymentConfig.is_enabled.is_(True),
        PaymentConfig.webhook_secret_encrypted.is_not(None),
    )).all()
    for row in rows:
        secret = decrypt_secret(row.webhook_secret_encrypted)
        if secret and secret not in secrets:
            secrets.append(secret)
    return secrets


def _signature_valid(raw_body: bytes, signature: str, secret: str) -> bool:
    if not signature or not secret:
        return False
    expected = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature.strip().lower())


@atomic_write
def process_razorpay_webhook(raw_body: bytes, signature: str, event_id: str | None) -> tuple[int, dict]:
    """Verify and apply a Razorpay webhook exactly once. Returns (http_status, body)."""
    secrets = _webhook_secrets()
    if not secrets:
        return 503, {"status": "not_configured"}
    if not any(_signature_valid(raw_body, signature, secret) for secret in secrets):
        return 401, {"status": "invalid_signature"}
    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return 400, {"status": "invalid_payload"}
    if not isinstance(payload, dict):
        return 400, {"status": "invalid_payload"}
    event_type = str(payload.get("event") or "")[:80]
    event_key = (event_id or payload.get("id") or hashlib.sha256(raw_body).hexdigest())[:160]
    if not event_type:
        return 400, {"status": "invalid_payload"}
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
    try:
        outcome, tenant_id = _dispatch_razorpay_event(event_type, payload)
    except Exception:
        # Record the failed attempt so provider retry cannot be silently lost; remove so retry can re-process?
        db.session.rollback()
        raise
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
            if payment.status == PAYMENT_CAPTURED:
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
    payments = db.session.scalars(select(Payment).where(Payment.tenant_id == tenant_id).order_by(Payment.id.desc()).limit(500)).all()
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
