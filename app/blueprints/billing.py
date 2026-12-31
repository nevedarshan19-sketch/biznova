"""Tenant SaaS billing: trial/plan status, Razorpay orders, verification, webhooks and notifications.

Customer invoice payments stay in ``app.blueprints.payments``; nothing here
reads or mutates the customer payment tables.
"""
import csv
import io

from flask import Blueprint, Response, abort, flash, g, jsonify, redirect, render_template, request, url_for
from sqlalchemy import select

from app.extensions import csrf, db
from app.models import Tenant
from app.security import login_required, safe_referrer_path
from app.services import billing, commercial
from app.services.errors import ForbiddenError, ServiceError
from app.services.money import format_money
from app.services.permissions import has_permission

bp = Blueprint("billing", __name__, url_prefix="/billing")


def _tenant() -> Tenant:
    tenant = db.session.get(Tenant, g.user.tenant_id)
    if tenant is None:
        raise ForbiddenError("Workspace not found.")
    return tenant


@bp.get("")
@login_required
def index():
    tenant = _tenant()
    added = commercial.sync_trial_notifications(tenant)
    if added:
        db.session.commit()
    entitlement = commercial.effective_entitlements(tenant)
    plans = commercial.list_plans()
    orders = billing.orders_for_tenant(tenant.id, limit=20)
    pending = next((row for row in orders if row.status == "created"), None)
    return render_template(
        "billing/index.html", entitlement=entitlement, plans=plans, orders=orders,
        pending=pending, billing_configured=billing.billing_configured(),
        is_owner=has_permission("settings.manage", g.user),
        webhook_url=billing.webhook_url(), format_money=format_money,
    )


@bp.post("/checkout")
@login_required
def checkout():
    try:
        order, created = billing.create_order(g.user.tenant_id, request.form.get("plan_code", ""), g.user)
    except ServiceError as exc:
        db.session.rollback()
        flash(exc.message, "error")
        return redirect(url_for("billing.index") + "#plans", code=303)
    if not created:
        flash("You already have a pending order for this plan. Complete or cancel it below.", "info")
    return redirect(url_for("billing.checkout_order", order_id=order.id), code=303)


@bp.route("/checkout/<int(min=1, max=2147483647):order_id>", methods=["GET", "POST"])
@login_required
def checkout_order(order_id):
    if not has_permission("settings.manage", g.user):
        abort(403, description="Only the workspace owner can complete a subscription payment.")
    order = billing.get_order_for_tenant(order_id, g.user.tenant_id)
    errors, status = {}, 200
    activated = None
    if request.method == "POST":
        try:
            order, activated = billing.verify_checkout_payment(order.id, request.form, g.user)
        except ServiceError as exc:
            db.session.rollback()
            errors = {"_form": exc.message, **exc.field_errors}
            status = exc.status_code
            order = billing.get_order_for_tenant(order_id, g.user.tenant_id)
        else:
            if activated:
                flash(f"Payment verified. Your {order.plan_name} plan is active.", "success")
                return redirect(url_for("billing.index"), code=303)
            flash("This order is already paid. Your plan remains active.", "info")
            return redirect(url_for("billing.index"), code=303)
    return render_template(
        "billing/checkout.html", order=order, errors=errors,
        configured=billing.billing_configured(), key_id=billing.public_key_id(),
        webhook_url=billing.webhook_url(), activated=activated,
    ), status


@bp.post("/orders/<int(min=1, max=2147483647):order_id>/cancel")
@login_required
def cancel_order(order_id):
    try:
        billing.cancel_order(order_id, g.user)
    except ServiceError as exc:
        db.session.rollback()
        flash(exc.message, "error")
    else:
        flash("Pending order cancelled. You can choose a plan again.", "success")
    return redirect(url_for("billing.index") + "#plans", code=303)


@bp.get("/export/orders.csv")
@login_required
def export_orders():
    if not has_permission("settings.manage", g.user):
        abort(403, description="Only the workspace owner can export billing history.")
    rows = billing.orders_for_tenant(g.user.tenant_id, limit=200)
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow([
        "Order ID", "Created (UTC)", "Plan", "Amount", "Currency", "Status",
        "Provider order ID", "Provider payment ID", "Paid at (UTC)",
        "Period start (UTC)", "Period end (UTC)", "Receipt",
    ])
    for row in rows:
        writer.writerow([
            row.id, row.created_at.isoformat() if row.created_at else "",
            row.plan_name, f"{row.amount_paise / 100:.2f}", row.currency, row.status,
            row.provider_order_id or "", row.provider_payment_id or "",
            row.paid_at.isoformat() if row.paid_at else "",
            row.period_start.isoformat() if row.period_start else "",
            row.period_end.isoformat() if row.period_end else "", row.receipt,
        ])
    return Response(buffer.getvalue(), content_type="text/csv; charset=utf-8", headers={
        "Content-Disposition": 'attachment; filename="biznova-billing-history.csv"',
    })


@bp.post("/notifications/<int(min=1, max=2147483647):notification_id>/read")
@login_required
def notification_read(notification_id):
    try:
        commercial.mark_notification_read(notification_id, g.user.tenant_id)
    except ServiceError as exc:
        flash(exc.message, "error")
    return redirect(safe_referrer_path("/"), code=303)


@bp.post("/notifications/read-all")
@login_required
def notifications_read_all():
    commercial.mark_all_notifications_read(g.user.tenant_id)
    flash("All notifications marked as read.", "success")
    return redirect(safe_referrer_path("/"), code=303)


@bp.post("/webhooks/razorpay")
@csrf.exempt
def razorpay_webhook():
    # Bound unauthenticated request bodies before reading/HMAC work.
    max_bytes = 1024 * 1024
    if request.content_length is not None and request.content_length > max_bytes:
        return jsonify({"status": "too_large"}), 413
    raw = request.stream.read(max_bytes + 1) or b""
    if len(raw) > max_bytes:
        return jsonify({"status": "too_large"}), 413
    signature = request.headers.get("X-Razorpay-Signature", "")
    event_id = request.headers.get("X-Razorpay-Event-Id", "")
    status, body = billing.process_webhook(raw, signature, event_id or None)
    return jsonify(body), status
