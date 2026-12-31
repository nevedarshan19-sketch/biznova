"""SaaS subscription billing via server-created Razorpay orders.

This module is deliberately separate from app.services.payments (customer
invoice collections). It uses dedicated BILLING_RAZORPAY_* credentials, its
own order and webhook idempotency tables, and never activates a plan from a
browser callback alone.
"""
import base64
import hashlib
import hmac
import json
import urllib.error
import urllib.parse
import urllib.request
from datetime import timedelta
from uuid import uuid4

from flask import current_app
from sqlalchemy import select

from app.extensions import db
from app.models import (
    BillingOrder, BillingWebhookEvent, Tenant,
    BILLING_CREATED, BILLING_PAID, BILLING_FAILED, utcnow,
)
from app.services import audit, commercial, tenancy
from app.services.errors import ConflictError, ForbiddenError, NotFoundError, ServiceError, ValidationError
from app.services.permissions import has_permission
from app.services.transactions import atomic_write, fresh_entity

BILLING_PERIOD_DAYS = 30
RENEWAL_WINDOW_DAYS = 7


class BillingNotConfigured(ServiceError):
    status_code = 503
    code = "billing_not_configured"


class DuplicatePaymentError(ConflictError):
    code = "duplicate_payment"


def _config() -> dict:
    return {
        "key_id": (current_app.config.get("BILLING_RAZORPAY_KEY_ID") or "").strip(),
        "key_secret": (current_app.config.get("BILLING_RAZORPAY_KEY_SECRET") or "").strip(),
        "webhook_secret": (current_app.config.get("BILLING_RAZORPAY_WEBHOOK_SECRET") or "").strip(),
        "api_base": (current_app.config.get("BILLING_RAZORPAY_API_BASE") or "https://api.razorpay.com/v1").rstrip("/"),
    }


def billing_configured() -> bool:
    cfg = _config()
    return bool(cfg["key_id"] and cfg["key_secret"])


def public_key_id() -> str:
    return _config()["key_id"]


def _require_credentials() -> dict:
    cfg = _config()
    if not (cfg["key_id"] and cfg["key_secret"]):
        raise BillingNotConfigured(
            "Online subscription billing is not configured yet. Ask the platform administrator to configure "
            "test-mode Razorpay billing credentials."
        )
    return cfg


def _provider_request(method: str, path: str, payload: dict | None = None) -> dict:
    cfg = _require_credentials()
    url = f"{cfg['api_base']}/{path.lstrip('/')}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    token = base64.b64encode(f"{cfg['key_id']}:{cfg['key_secret']}".encode("utf-8")).decode("ascii")
    headers = {"Authorization": f"Basic {token}", "Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            body = response.read(1024 * 512)
            parsed = json.loads(body.decode("utf-8") or "{}")
            if not isinstance(parsed, dict):
                raise ValueError("Unexpected provider response")
            return parsed
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read(2048).decode("utf-8", "replace")
        except Exception:
            pass
        current_app.logger.warning(json.dumps({
            "event": "billing_provider_error", "provider": "razorpay", "status": exc.code,
            "path": path, "detail": detail[:300],
        }))
        raise ServiceError("The payment provider did not accept this billing request. Please try again later.")
    except (urllib.error.URLError, TimeoutError, ValueError, OSError):
        current_app.logger.warning(json.dumps({
            "event": "billing_provider_unreachable", "provider": "razorpay", "path": path,
        }))
        raise BillingNotConfigured("The payment provider is temporarily unreachable. Please retry in a moment.")


def _require_owner(actor, tenant_id: int) -> None:
    if actor is None or getattr(actor, "tenant_id", None) != tenant_id or not has_permission("settings.manage", actor):
        raise ForbiddenError("Only the workspace owner can manage the subscription plan.")


def _pending_order(tenant_id: int) -> BillingOrder | None:
    return db.session.scalar(
        select(BillingOrder).where(
            BillingOrder.tenant_id == tenant_id, BillingOrder.status == BILLING_CREATED,
        ).order_by(BillingOrder.id.desc()).limit(1)
    )


@atomic_write
def create_order(tenant_id: int, plan_code: str, actor) -> tuple[BillingOrder, bool]:
    """Create (or reuse the single pending) Razorpay order for a plan."""
    _require_owner(actor, tenant_id)
    plan = commercial.get_plan(plan_code)
    if plan is None:
        raise ValidationError("Choose a valid plan.", {"plan": "Invalid plan."})
    tenant = fresh_entity(tenancy.get_tenant(tenant_id), Tenant)
    if not tenant.is_active:
        raise ConflictError("This workspace is inactive.")
    ent = commercial.effective_entitlements(tenant)
    if ent.is_legacy or tenant.is_grandfathered:
        raise ConflictError("This legacy workspace is already active; no payment is required.")
    pending = _pending_order(tenant.id)
    if pending is not None:
        if pending.plan_code == plan["code"] and pending.amount_paise == plan["price_paise"]:
            return pending, False
        raise ConflictError(
            f"You already have an unpaid order for the {pending.plan_name} plan. "
            "Complete that payment before choosing a different plan."
        )
    now = utcnow()
    if ent.status == "active" and tenant.plan_code == plan["code"] and tenant.plan_expires_at:
        if (tenant.plan_expires_at - now).days >= RENEWAL_WINDOW_DAYS and (tenant.plan_expires_at - now).total_seconds() > RENEWAL_WINDOW_DAYS * 86400:
            raise ConflictError(
                f"Your {plan['name']} plan is already active. Renewal becomes available within "
                f"{RENEWAL_WINDOW_DAYS} days of the period end."
            )
    config = _require_credentials()  # fail before any provider call or row creation
    receipt = f"bn-{tenant.id}-{uuid4().hex[:24]}"
    provider_order = _provider_request("POST", "orders", {
        "amount": plan["price_paise"],
        "currency": "INR",
        "receipt": receipt,
        "notes": {
            "tenant_id": str(tenant.id),
            "plan_code": plan["code"],
            "product": "biznova_saas",
            "receipt": receipt,
        },
    })
    provider_order_id = str(provider_order.get("id") or "").strip()
    try:
        returned_amount = int(provider_order.get("amount"))
    except (TypeError, ValueError):
        returned_amount = -1
    returned_currency = str(provider_order.get("currency") or "INR").upper()
    if not provider_order_id or len(provider_order_id) > 120 or returned_amount != plan["price_paise"] or returned_currency != "INR":
        current_app.logger.warning(json.dumps({
            "event": "billing_order_mismatch", "tenant_id": tenant.id, "plan": plan["code"],
        }))
        raise ConflictError("The payment provider returned an unexpected order. Nothing was charged.")
    order = BillingOrder(
        tenant_id=tenant.id, plan_code=plan["code"], plan_name=plan["name"],
        amount_paise=plan["price_paise"], currency="INR", status=BILLING_CREATED,
        provider="razorpay", provider_order_id=provider_order_id, receipt=receipt,
        created_by=actor.id,
    )
    db.session.add(order)
    try:
        db.session.flush()
    except Exception as exc:
        from sqlalchemy.exc import IntegrityError
        if isinstance(exc, IntegrityError):
            current_app.logger.warning(json.dumps({
                "event": "billing_duplicate_provider_order", "tenant_id": tenant.id,
            }))
            raise ConflictError("The payment provider returned a duplicate order reference. Nothing was charged; please retry.") from exc
        raise
    audit.log_event(
        "billing.order_created", "billing_order", order.id,
        f"Created payment order for the {plan['name']} plan",
        details={"tenant_id": tenant.id, "plan": plan["code"], "amount_paise": plan["price_paise"], "provider_order_id": provider_order_id},
        user_id=actor.id,
    )
    db.session.commit()
    return order, True


@atomic_write
def cancel_order(order_id: int, actor) -> BillingOrder:
    """Cancel an unpaid pending order so another plan can be chosen."""
    tenant_id = tenancy.current_tenant_id()
    _require_owner(actor, tenant_id)
    order = db.session.scalar(select(BillingOrder).where(
        BillingOrder.id == order_id, BillingOrder.tenant_id == tenant_id,
    ))
    if order is None:
        raise NotFoundError("Billing order not found.")
    if order.status == BILLING_PAID:
        raise ConflictError("This order is already paid and cannot be cancelled.")
    if order.status != "created":
        return order
    order.status = "cancelled"
    order.failure_reason = "Cancelled by workspace owner before payment"
    audit.log_event(
        "billing.order_cancelled", "billing_order", order.id,
        f"Cancelled unpaid order for the {order.plan_name} plan",
        details={"tenant_id": tenant_id, "plan": order.plan_code, "provider_order_id": order.provider_order_id},
        user_id=actor.id,
    )
    db.session.commit()
    return order


def get_order_for_tenant(order_id: int, tenant_id: int) -> BillingOrder:
    order = db.session.scalar(select(BillingOrder).where(
        BillingOrder.id == order_id, BillingOrder.tenant_id == tenant_id,
    ))
    if order is None:
        raise NotFoundError("Billing order not found.")
    return order


def orders_for_tenant(tenant_id: int, limit: int = 25) -> list[BillingOrder]:
    return db.session.scalars(
        select(BillingOrder).where(BillingOrder.tenant_id == tenant_id)
        .order_by(BillingOrder.created_at.desc(), BillingOrder.id.desc()).limit(limit)
    ).all()


def _activate_order(order: BillingOrder, provider_payment_id: str | None, source: str) -> tuple[BillingOrder, bool]:
    """Apply a captured payment inside the caller's write transaction (no commit)."""
    if order.status == BILLING_PAID:
        return order, False
    provider_payment_id = (provider_payment_id or "").strip() or None
    if provider_payment_id:
        other = db.session.scalar(select(BillingOrder.id).where(
            BillingOrder.provider_payment_id == provider_payment_id,
            BillingOrder.id != order.id,
        ))
        if other is not None:
            raise DuplicatePaymentError("This provider payment was already applied to another billing order.")
    now = utcnow()
    plan = commercial.get_plan(order.plan_code)
    if plan is None:
        raise ConflictError("The selected plan is no longer available.")
    tenant = db.session.get(Tenant, order.tenant_id)
    if tenant is None:
        raise NotFoundError("Workspace not found.")
    if tenant.plan_code == order.plan_code and tenant.plan_expires_at and tenant.plan_expires_at > now:
        period_start = tenant.plan_expires_at
    else:
        period_start = now
    period_end = period_start + timedelta(days=BILLING_PERIOD_DAYS)
    order.status = BILLING_PAID
    order.provider_payment_id = provider_payment_id
    order.paid_at = now
    order.period_start = period_start
    order.period_end = period_end
    order.failure_reason = None
    tenant.plan_code = order.plan_code
    tenant.plan_started_at = now if period_start == now else (tenant.plan_started_at or now)
    tenant.plan_expires_at = period_end
    if tenant.trial_ends_at and tenant.trial_ends_at > now:
        # Paying ends any remaining trial so a later expiry cannot silently fall back to it.
        tenant.trial_ends_at = now
    db.session.flush()
    tenant_token = tenancy.set_context(tenant.id, 1)
    try:
        audit.log_event(
            "billing.payment_captured", "billing_order", order.id,
            f"Payment captured for the {order.plan_name} plan",
            details={
                "tenant_id": tenant.id, "plan": order.plan_code, "amount_paise": order.amount_paise,
                "provider_order_id": order.provider_order_id, "provider_payment_id": provider_payment_id,
                "source": source, "period_start": period_start.isoformat(), "period_end": period_end.isoformat(),
            },
            user_id=None,
        )
    finally:
        tenancy.restore_context(tenant_token)
    commercial.add_notification(
        tenant.id, "billing", f"billing_paid_{order.id}",
        f"Payment received: {order.plan_name} plan is active",
        f"Your {order.plan_name} plan is active until {period_end.date().isoformat()} (UTC).",
        "/billing",
    )
    return order, True


@atomic_write
def _apply_payment_atomic(order_id: int, provider_payment_id: str | None, source: str) -> tuple[BillingOrder, bool]:
    order = db.session.get(BillingOrder, order_id)
    if order is None:
        raise NotFoundError("Billing order not found.")
    order, activated = _activate_order(order, provider_payment_id, source)
    db.session.commit()
    return order, activated


def _valid_provider_entity(order: BillingOrder, entity: dict, *, require_captured: bool = True) -> str | None:
    """Return an error reason if a payment entity does not match the order."""
    status = str(entity.get("status") or "").lower()
    if require_captured and status not in ("captured", "paid"):
        return "not_captured"
    try:
        amount = int(entity.get("amount") if entity.get("amount") is not None else entity.get("amount_paid"))
    except (TypeError, ValueError):
        return "amount_mismatch"
    currency = str(entity.get("currency") or "INR").upper()
    if amount != order.amount_paise or currency != order.currency:
        return "amount_mismatch"
    return None


def verify_checkout_payment(order_id: int, form, actor) -> tuple[BillingOrder, bool]:
    """Verify Razorpay checkout signature server-side and capture the plan."""
    tenant_id = tenancy.current_tenant_id()
    _require_owner(actor, tenant_id)
    order = get_order_for_tenant(order_id, tenant_id)
    if order.status == BILLING_PAID:
        return order, False
    cfg = _require_credentials()
    provider_order_id = str(form.get("razorpay_order_id") or "").strip()
    provider_payment_id = str(form.get("razorpay_payment_id") or "").strip()
    signature = str(form.get("razorpay_signature") or "").strip()
    if not provider_order_id or not provider_payment_id or not signature:
        raise ValidationError("Payment details are incomplete.", {"_form": "Payment details are incomplete."})
    if provider_order_id != order.provider_order_id:
        raise ValidationError("Payment does not match this order.", {"_form": "Payment does not match this order."})
    expected = hmac.new(
        cfg["key_secret"].encode("utf-8"),
        f"{provider_order_id}|{provider_payment_id}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    if not hmac.compare_digest(expected, signature):
        raise ValidationError("Payment signature verification failed.", {"_form": "Payment signature verification failed."})
    entity = _provider_request("GET", f"payments/{urllib.parse.quote(provider_payment_id, safe='')}")
    if str(entity.get("id") or "") != provider_payment_id:
        raise ValidationError("Payment verification failed.", {"_form": "Payment verification failed."})
    if str(entity.get("order_id") or "") != provider_order_id:
        raise ConflictError("Payment does not belong to this order.")
    reason = _valid_provider_entity(order, entity, require_captured=True)
    if reason == "not_captured":
        raise ConflictError("The payment is not captured yet. If money was deducted, it will be reconciled by webhook.")
    if reason == "amount_mismatch":
        raise ConflictError("The paid amount does not match this order. The payment was not applied.")
    try:
        return _apply_payment_atomic(order.id, provider_payment_id, "checkout_verify")
    except DuplicatePaymentError as exc:
        raise ConflictError(exc.message)


def _order_id_from_event(event_type: str, payload: dict) -> tuple[str | None, dict]:
    data = payload.get("payload") if isinstance(payload.get("payload"), dict) else {}
    if event_type in ("payment.captured", "payment.failed", "payment.authorized"):
        block = data.get("payment") if isinstance(data.get("payment"), dict) else {}
        entity = block.get("entity") if isinstance(block.get("entity"), dict) else {}
        return str(entity.get("order_id") or "").strip() or None, entity
    if event_type == "order.paid":
        block = data.get("order") if isinstance(data.get("order"), dict) else {}
        entity = block.get("entity") if isinstance(block.get("entity"), dict) else {}
        return str(entity.get("id") or "").strip() or None, entity
    return None, {}


def process_webhook(raw_body: bytes, signature: str, event_id: str | None) -> tuple[int, dict]:
    """Verify and apply a SaaS billing webhook exactly once."""
    cfg = _config()
    if not cfg["webhook_secret"]:
        return 503, {"status": "not_configured"}
    expected = hmac.new(cfg["webhook_secret"].encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    if not signature or not hmac.compare_digest(expected, signature):
        return 401, {"status": "invalid_signature"}
    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return 400, {"status": "invalid_payload"}
    if not isinstance(payload, dict):
        return 400, {"status": "invalid_payload"}
    event_type = str(payload.get("event") or "")[:80]
    if not event_type:
        return 400, {"status": "invalid_payload"}
    event_key = (event_id or payload.get("id") or hashlib.sha256(raw_body).hexdigest())[:160]
    provider_order_id, _ = _order_id_from_event(event_type, payload)
    candidate = None
    if provider_order_id:
        candidate = db.session.scalar(select(BillingOrder.tenant_id).where(BillingOrder.provider_order_id == provider_order_id))
    token = tenancy.set_context(candidate or 1, 1)
    try:
        try:
            return _record_and_dispatch(event_type, event_key, payload, raw_body)
        except Exception as exc:
            from sqlalchemy.exc import IntegrityError
            if isinstance(exc, IntegrityError):
                db.session.rollback()
                return 200, {"status": "duplicate"}
            raise
    finally:
        tenancy.restore_context(token)


@atomic_write
def _record_and_dispatch(event_type: str, event_key: str, payload: dict, raw_body: bytes) -> tuple[int, dict]:
    existing = db.session.scalar(select(BillingWebhookEvent.id).where(
        BillingWebhookEvent.provider == "razorpay", BillingWebhookEvent.event_id == event_key,
    ))
    if existing:
        return 200, {"status": "duplicate"}
    record = BillingWebhookEvent(
        provider="razorpay", event_id=event_key, event_type=event_type, tenant_id=None,
        payload_sha256=hashlib.sha256(raw_body).hexdigest(), outcome="received",
    )
    db.session.add(record)
    db.session.flush()
    outcome, tenant_id = _dispatch_event(event_type, payload)
    record.outcome = outcome
    record.tenant_id = tenant_id
    db.session.commit()
    return 200, {"status": outcome}


def _dispatch_event(event_type: str, payload: dict) -> tuple[str, int | None]:
    provider_order_id, entity = _order_id_from_event(event_type, payload)
    if not provider_order_id:
        return "ignored_event", None
    order = db.session.scalar(select(BillingOrder).where(BillingOrder.provider_order_id == provider_order_id))
    if order is None:
        return "ignored_unknown_order", None
    if event_type == "payment.failed":
        if order.status in (BILLING_CREATED,):
            order.status = BILLING_FAILED
            order.failure_reason = str(
                entity.get("error_description") or entity.get("error_reason") or "Payment failed"
            )[:300]
            tenant_token = tenancy.set_context(order.tenant_id, 1)
            try:
                audit.log_event(
                    "billing.payment_failed", "billing_order", order.id,
                    f"Payment failed for the {order.plan_name} plan",
                    details={"tenant_id": order.tenant_id, "reason": order.failure_reason},
                )
            finally:
                tenancy.restore_context(tenant_token)
            return "marked_failed", order.tenant_id
        return "already_final", order.tenant_id
    if event_type not in ("payment.captured", "order.paid"):
        return "ignored_event", order.tenant_id
    if order.status == BILLING_PAID:
        return "already_paid", order.tenant_id
    if event_type == "order.paid":
        entity = dict(entity)
        entity.setdefault("amount", entity.get("amount_paid"))
        entity.setdefault("status", "paid")
    reason = _valid_provider_entity(order, entity, require_captured=True)
    if reason:
        return reason, order.tenant_id
    provider_payment_id = str(entity.get("id") or "").strip() if event_type == "payment.captured" else str(entity.get("payment_id") or "").strip()
    if not provider_payment_id:
        return "missing_payment_id", order.tenant_id
    tenant_token = tenancy.set_context(order.tenant_id, 1)
    try:
        try:
            _, activated = _activate_order(order, provider_payment_id or None, f"webhook:{event_type}")
        except DuplicatePaymentError:
            audit.log_event(
                "billing.duplicate_payment_rejected", "billing_order", order.id,
                "Duplicate provider payment rejected for billing order",
                details={"tenant_id": order.tenant_id, "provider_order_id": order.provider_order_id},
            )
            return "duplicate_payment_rejected", order.tenant_id
        except ConflictError:
            return "plan_unavailable", order.tenant_id
        return ("activated" if activated else "already_paid"), order.tenant_id
    finally:
        tenancy.restore_context(tenant_token)


def webhook_url() -> str:
    from flask import request
    return request.url_root.rstrip("/") + "/billing/webhooks/razorpay"


def checkout_config(order: BillingOrder, tenant: Tenant, owner_name: str) -> dict:
    return {
        "key_id": public_key_id(),
        "order_id": order.provider_order_id,
        "amount": order.amount_paise,
        "currency": order.currency,
        "name": "BizNova",
        "description": f"{order.plan_name} plan - monthly subscription",
        "prefill_name": owner_name or "",
        "prefill_email": "",
        "prefill_contact": "",
    }
