import re
import secrets
from urllib.parse import urlencode

from flask import Blueprint, abort, flash, g, make_response, redirect, render_template, request
from app.extensions import csrf

from app.blueprints.common import attempt
from app.blueprints.guards import active_required, locked_response
from app.services import payments
from app.services.clock import business_today
from app.services.errors import ServiceError, ValidationError
from app.services.money import MoneyError, format_money, money_input, parse_paise
from app.services.permissions import has_permission, permission_required

bp = Blueprint("payments", __name__, url_prefix="/payments")
webhooks_bp = Blueprint("webhooks", __name__)


def _can_manage_config() -> bool:
    return has_permission("settings.manage")


def _qr_requested_amount_paise() -> int | None:
    raw = (request.args.get("amount") or "").strip()
    if not raw:
        return None
    try:
        return parse_paise(raw, "UPI QR amount", required=True)
    except MoneyError as exc:
        raise ValidationError(str(exc), {"amount": str(exc)}) from exc


@bp.get("/vault")
@permission_required("payments.view")
def vault_data():
    from flask import jsonify
    from app.services import vault as vault_service
    try:
        payload = vault_service.vault_summary(
            period_key=request.args.get("period", "30d"),
            date_from=request.args.get("from"),
            date_to=request.args.get("to"),
        )
    except ServiceError as exc:
        return jsonify({"ok": False, "message": exc.message}), exc.status_code
    return jsonify({"ok": True, **payload}), 200


@bp.get("")
@bp.get("/reconciliation")
@permission_required("payments.view")
def index():
    data = payments.reconciliation_dashboard(
        q=request.args.get("q", ""),
        status=request.args.get("status", "open"),
        date_from=request.args.get("from", ""),
        date_to=request.args.get("to", ""),
        page=request.args.get("page", 1, type=int) or 1,
    )
    config = payments.get_config()
    creds = payments.active_credentials()
    return render_template(
        "payments/list.html", data=data, pagination=data["pagination"],
        filters=data["filters"], config=config,
        manual_config=payments.active_manual_config(),
        provider_live=bool(creds), masked_key=payments.masked_key_id(creds["key_id"] if creds else None),
    )


@bp.get("/cash")
@permission_required("payments.view")
def cash_book():
    data = payments.cash_dashboard(
        q=request.args.get("q", ""),
        date_from=request.args.get("from", ""),
        date_to=request.args.get("to", ""),
        page=request.args.get("page", 1, type=int) or 1,
    )
    return render_template(
        "payments/cash.html", data=data, pagination=data["pagination"],
        filters=data["filters"],
    )


@bp.route("/sales/<int(min=1,max=2147483647):sale_id>/cash", methods=["GET", "POST"])
@permission_required("payments.manage")
@active_required
def record_cash(sale_id):
    sale = payments.get_sale_for_tenant(sale_id)
    today = business_today(g.business.timezone)
    balance_paise = payments.invoice_balance_paise(sale)
    errors, status = {}, 200
    prefilled = request.args.get("amount")
    form = {
        "idempotency_key": secrets.token_urlsafe(24),
        "amount": prefilled if prefilled else money_input(balance_paise),
        "payment_date": today.isoformat(),
        "note": "",
        "confirm_received": "",
    }
    if request.method == "POST":
        result, errors, status = attempt(lambda: payments.record_cash_payment(
            sale_id, request.form, g.user,
            idempotency_key=request.form.get("idempotency_key") or secrets.token_urlsafe(24),
        ))
        if result is not None:
            payment, _created = result
            remaining = payments.invoice_balance_paise(payments.get_sale_for_tenant(sale_id))
            if remaining > 0:
                flash(
                    f"Cash payment {payment.provider_order_id} recorded for invoice {sale.invoice_no or sale.reference}. "
                    f"Outstanding balance: {format_money(remaining, g.business.currency)}.",
                    "success",
                )
            else:
                flash(
                    f"Cash payment {payment.provider_order_id} recorded for invoice {sale.invoice_no or sale.reference}. "
                    "The invoice is now fully paid.",
                    "success",
                )
            return redirect("/payments/cash", code=303)
        form = {
            "idempotency_key": request.form.get("idempotency_key") or secrets.token_urlsafe(24),
            "amount": request.form.get("amount", ""),
            "payment_date": request.form.get("payment_date", ""),
            "note": request.form.get("note", ""),
            "confirm_received": request.form.get("confirm_received", ""),
        }
        # attempt() rolled the session back; reload the invoice so the form
        # shows the current outstanding balance rather than a stale object.
        sale = payments.get_sale_for_tenant(sale_id)
        balance_paise = payments.invoice_balance_paise(sale)
    history = payments.sale_payment_history(sale_id)
    return render_template(
        "payments/cash_form.html", sale=sale, form=form, errors=errors,
        balance_paise=balance_paise, payments_history=history,
        max_date=today.isoformat(),
    ), status


@bp.get("/sales/<int(min=1,max=2147483647):sale_id>/qr")
@permission_required("payments.view")
def upi_qr(sale_id):
    sale = payments.get_sale_for_tenant(sale_id)
    details, errors = None, {}
    try:
        details = payments.upi_payment_details(sale, amount_paise=_qr_requested_amount_paise())
    except ServiceError as exc:
        errors = {"_form": exc.message, **exc.field_errors}
    qr_png_url = qr_download_url = None
    if details:
        query = ""
        if details["amount_paise"] != details["outstanding_paise"]:
            query = "?" + urlencode({"amount": details["amount_text"]})
        qr_png_url = f"/payments/sales/{sale.id}/qr.png{query}"
        qr_download_url = qr_png_url + ("&" if query else "?") + "download=1"
    return render_template(
        "payments/qr.html", sale=sale, details=details, errors=errors,
        qr_png_url=qr_png_url, qr_download_url=qr_download_url,
        reconcile_url=f"/payments/reconcile/{sale.id}",
    )


@bp.get("/sales/<int(min=1,max=2147483647):sale_id>/qr.png")
@permission_required("payments.view")
def upi_qr_png(sale_id):
    try:
        details = payments.upi_payment_details(sale_id, amount_paise=_qr_requested_amount_paise())
        png = payments.qr_png_bytes(details["upi_uri"])
    except ServiceError as exc:
        abort(exc.status_code if 400 <= exc.status_code < 600 else 400, exc.message)
    response = make_response(png)
    response.headers["Content-Type"] = "image/png"
    if request.args.get("download") in {"1", "true", "yes"}:
        safe_invoice = re.sub(r"[^A-Za-z0-9._-]", "-", details["invoice_no"])[:60] or f"sale-{sale_id}"
        response.headers["Content-Disposition"] = f'attachment; filename="biznova-upi-qr-{safe_invoice}.png"'
    return response


@bp.route("/reconcile/<int(min=1,max=2147483647):sale_id>", methods=["GET", "POST"])
@permission_required("payments.manage")
@active_required
def reconcile(sale_id):
    sale = payments.get_sale_for_tenant(sale_id)
    errors, status = {}, 200
    form = {
        "utr": "",
        "amount": money_input(payments.invoice_balance_paise(sale)),
        "payment_date": business_today(g.business.timezone).isoformat(),
        "confirm_received": "",
    }
    if request.method == "POST":
        payment, errors, status = attempt(lambda: payments.reconcile_invoice(sale_id, request.form, g.user))
        if payment is not None:
            remaining = payments.invoice_balance_paise(payments.get_sale_for_tenant(sale_id))
            if remaining > 0:
                flash(
                    f"Payment reconciled for invoice {sale.invoice_no or sale.reference}. "
                    f"Outstanding balance: {format_money(remaining, g.business.currency)}.",
                    "success",
                )
            else:
                flash(
                    f"Payment reconciled for invoice {sale.invoice_no or sale.reference}. "
                    "The invoice is now fully paid.",
                    "success",
                )
            return redirect("/payments", code=303)
        form = {
            "utr": request.form.get("utr", ""),
            "amount": request.form.get("amount", ""),
            "payment_date": request.form.get("payment_date", ""),
            "confirm_received": request.form.get("confirm_received", ""),
        }
    history = payments.sale_payment_history(sale_id)
    return render_template(
        "payments/reconcile.html", sale=sale, form=form, errors=errors,
        balance_paise=payments.invoice_balance_paise(sale),
        payments_history=history,
        manual_config=payments.active_manual_config(),
        max_date=business_today(g.business.timezone).isoformat(),
    ), status


@bp.route("/config", methods=["GET", "POST"])
@permission_required("settings.manage")
def config():
    row = payments.get_config()
    errors, status = {}, 200
    if request.method == "POST":
        from app.services import commercial
        entitlement = commercial.effective_entitlements(g.user.tenant_id)
        if entitlement.is_expired:
            return locked_response(entitlement, None, "expired")
        _, errors, status = attempt(lambda: payments.save_config(request.form, g.user))
        if not errors:
            flash("Payment settings saved. Secrets are stored encrypted.", "success")
            return redirect("/payments/config", code=303)
        form = {k: v for k, v in request.form.items() if k not in ("key_secret", "webhook_secret")}
    else:
        form = {
            "provider": (row.provider if row else "manual"),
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
@active_required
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
@active_required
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
@active_required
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
@active_required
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
