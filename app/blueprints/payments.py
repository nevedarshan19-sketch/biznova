import secrets

from flask import Blueprint, flash, g, redirect, render_template, request
from app.extensions import csrf

from app.blueprints.common import attempt
from app.models import PAYMENT_CAPTURED, PAYMENT_PENDING, ROLE_OWNER
from app.services import payments, tenancy
from app.services.errors import ServiceError
from app.services.money import money_input
from app.services.permissions import has_permission, permission_required

bp = Blueprint("payments", __name__, url_prefix="/payments")
webhooks_bp = Blueprint("webhooks", __name__)


def _can_manage_config() -> bool:
    return has_permission("settings.manage")


@bp.get("")
@permission_required("payments.view")
def index():
    data = payments.reconciliation_summary()
    config = payments.get_config()
    creds = payments.active_credentials()
    return render_template(
        "payments/list.html", data=data, config=config,
        provider_live=bool(creds), masked_key=payments.masked_key_id(creds["key_id"] if creds else None),
    )


@bp.route("/config", methods=["GET", "POST"])
@permission_required("settings.manage")
def config():
    row = payments.get_config()
    errors, status = {}, 200
    if request.method == "POST":
        _, errors, status = attempt(lambda: payments.save_config(request.form, g.user))
        if not errors:
            flash("Payment settings saved. Secrets are stored encrypted.", "success")
            return redirect("/payments/config", code=303)
        form = {k: v for k, v in request.form.items() if k not in ("key_secret", "webhook_secret")}
    else:
        form = {
            "provider": (row.provider if row else "razorpay"),
            "key_id": (row.key_id if row else "") or "",
            "upi_vpa": (row.upi_vpa if row else "") or "",
            "payee_name": (row.payee_name if row else "") or "",
            "is_enabled": "1" if row and row.is_enabled else "",
        }
    return render_template(
        "payments/config.html", form=form, errors=errors, config=row,
        has_key_secret=bool(row and row.key_secret_encrypted),
        has_webhook_secret=bool(row and row.webhook_secret_encrypted),
        env_configured=bool(payments._env_razorpay(1)),
        webhook_url=request.url_root.rstrip("/") + "/webhooks/razorpay",
    ), status


@bp.post("/sales/<int(min=1,max=2147483647):sale_id>/new")
@permission_required("payments.manage")
def create(sale_id):
    key = request.form.get("idempotency_key") or secrets.token_urlsafe(24)
    channel = request.form.get("channel", "upi")
    payment, created = None, False
    try:
        payment, created = payments.create_payment(sale_id, request.form, g.user, key, channel=channel if channel in ("upi", "upi_qr", "checkout") else "upi")
    except ServiceError as exc:
        flash(exc.message, "error")
        return redirect(f"/sales/{sale_id}#payments", code=303)
    if not created:
        flash("This payment request was already processed. Showing the original payment.", "info")
    else:
        flash("Payment request created." + (" Scan the UPI QR or complete checkout to pay." if payment.provider == "razorpay" else " Collect UPI payment and record the bank reference below."), "success")
    return redirect(f"/sales/{sale_id}#payments", code=303)


@bp.post("/<int(min=1,max=2147483647):payment_id>/manual-confirm")
@permission_required("payments.manage")
def manual_confirm(payment_id):
    payment = None
    try:
        payment = payments.record_manual_payment(payment_id, request.form, g.user)
        flash("Payment recorded as received. The invoice paid amount has been updated.", "success")
    except ServiceError as exc:
        flash(exc.message, "error")
    sale_id = (payment.sale_id if payment else payments.get_payment_or_404(payment_id).sale_id)
    return redirect(f"/sales/{sale_id}#payments", code=303)


@bp.post("/<int(min=1,max=2147483647):payment_id>/verify")
@permission_required("payments.manage")
def verify(payment_id):
    try:
        payment = payments.verify_checkout_payment(payment_id, request.form, g.user)
        flash("Payment verified with Razorpay and marked captured.", "success")
        sale_id = payment.sale_id
    except ServiceError as exc:
        sale_id = payments.get_payment_or_404(payment_id).sale_id
        flash(exc.message, "error")
    return redirect(f"/sales/{sale_id}#payments", code=303)


@bp.post("/<int(min=1,max=2147483647):payment_id>/refund")
@permission_required("payments.refund")
def refund(payment_id):
    payment = payments.get_payment_or_404(payment_id)
    key = request.form.get("idempotency_key") or secrets.token_urlsafe(24)
    sales_return_id = request.form.get("sales_return_id", type=int)
    if sales_return_id:
        from app.extensions import db
        from app.models import SalesReturn
        sales_return = db.session.get(SalesReturn, sales_return_id)
        if sales_return is None or sales_return.tenant_id != payment.tenant_id or sales_return.sale_id != payment.sale_id:
            flash("That credit note does not belong to this sale.", "error")
            return redirect(f"/sales/{payment.sale_id}#payments", code=303)
    try:
        refund_row, created = payments.initiate_refund(payment_id, request.form, g.user, key, sales_return_id=sales_return_id)
        if not created:
            flash("This refund request was already processed.", "info")
        elif refund_row.status in ("processed", "recorded_manually"):
            flash(f"Refund {refund_row.status.replace('_', ' ')} for the payment.", "success")
        else:
            flash("Refund requested from Razorpay. It will finalise when the provider confirms it via signed webhook.", "info")
    except ServiceError as exc:
        flash(exc.message, "error")
    target = f"/returns/{sales_return_id}" if sales_return_id else f"/sales/{payment.sale_id}#payments"
    return redirect(target, code=303)


@webhooks_bp.post("/webhooks/razorpay")
@csrf.exempt
def razorpay_webhook():
    from flask import jsonify
    raw = request.get_data(cache=False) or b""
    if len(raw) > 1024 * 1024:
        return jsonify({"status": "too_large"}), 413
    signature = request.headers.get("X-Razorpay-Signature", "")
    event_id = request.headers.get("X-Razorpay-Event-Id", "")
    status, body = payments.process_razorpay_webhook(raw, signature, event_id or None)
    return jsonify(body), status
