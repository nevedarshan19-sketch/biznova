import re

from flask import Blueprint, abort, flash, g, redirect, render_template, request

from app.blueprints.common import attempt
from app.extensions import db
from app.models import BusinessSettings
from app.security_crypto import (
    consume_recovery_code, decrypt_secret, encrypt_secret, generate_recovery_codes,
    generate_totp_secret, provisioning_uri, qr_png_bytes, verify_totp,
)
import json
from flask import Response, session
from app.security import login_required, start_session
from app.services import gst, tenancy
from app.services.audit import log_event
from app.services.clock import COMMON_TIMEZONES
from app.services.errors import FormValidator, ValidationError
from app.services.permissions import has_permission

bp = Blueprint("settings", __name__, url_prefix="/settings")


def save_settings():
    action = request.form.get("action")
    validator = FormValidator(request.form)
    if action == "business":
        if not has_permission("settings.manage"):
            abort(403, description="Only the workspace owner can change business settings.")
        name = validator.text("business_name", "Business name", required=True, max_len=120)
        currency = validator.choice("currency", "Currency", {"INR", "USD", "EUR", "GBP"})
        timezone = validator.choice("timezone", "Timezone", COMMON_TIMEZONES)
        theme = request.form.get("theme", "light")
        if theme not in {"system", "light", "dark"}:
            validator.errors["theme"] = "Choose a valid theme."
        gstin = validator.text("gstin", "GSTIN", required=False, max_len=15).upper()
        if gstin and not gst.valid_gstin(gstin):
            validator.errors["gstin"] = "Enter a valid 15-character GSTIN."
        state_code = validator.text("state_code", "State code", required=False, max_len=2, default="27") or "27"
        if not gst.valid_state_code(state_code):
            validator.errors["state_code"] = "Choose a valid two-digit GST state code."
        if gstin and not validator.errors.get("state_code") and gstin[:2] != state_code:
            validator.errors["state_code"] = "State code must match the GSTIN prefix."
        address = validator.text("address", "Address", required=False, max_len=300)
        phone = validator.text("phone", "Phone", required=False, max_len=30)
        prefix = validator.text("invoice_prefix", "Invoice prefix", required=False, max_len=8, default="INV") or "INV"
        if not re.fullmatch(r"[A-Za-z0-9-]{1,8}", prefix):
            validator.errors["invoice_prefix"] = "Use 1–8 letters, digits or hyphens."
        validator.raise_if_errors()
        settings = db.session.scalar(
            db.select(BusinessSettings).where(BusinessSettings.tenant_id == tenancy.current_tenant_id())
        )
        if settings is None:
            settings = BusinessSettings(tenant_id=tenancy.current_tenant_id())
            db.session.add(settings)
        settings.business_name = name
        settings.currency = currency
        settings.timezone = timezone
        settings.theme = theme
        settings.gstin = gstin or None
        settings.state_code = state_code
        settings.address = address or None
        settings.phone = phone or None
        settings.invoice_prefix = prefix.upper()
        log_event("settings.updated", "settings", settings.id, "Business settings updated", user_id=g.user.id)
    elif action == "mfa_start":
        if g.user.mfa_enabled:
            raise ValidationError("MFA is already enabled. Disable it before setting up again.")
        secret = session.get("mfa_setup_secret") or generate_totp_secret()
        session["mfa_setup_secret"] = secret
        return action
    elif action == "mfa_enable":
        if g.user.mfa_enabled:
            raise ValidationError("MFA is already enabled.")
        secret = session.get("mfa_setup_secret")
        code = request.form.get("mfa_code", "").strip()
        if not secret:
            validator.errors["mfa_code"] = "Start MFA setup first and scan the QR code."
        elif not verify_totp(secret, code):
            validator.errors["mfa_code"] = "Enter the current 6-digit code from your authenticator app."
        validator.raise_if_errors()
        plain_codes, hashed = generate_recovery_codes()
        g.user.mfa_secret_encrypted = encrypt_secret(secret)
        g.user.mfa_enabled = True
        g.user.recovery_codes_hash = json.dumps(hashed)
        session.pop("mfa_setup_secret", None)
        session["mfa_new_recovery_codes"] = plain_codes
        log_event("mfa.enabled", "user", g.user.id, "Multi-factor authentication enabled", user_id=g.user.id)
    elif action == "mfa_disable":
        password = request.form.get("old_password", "")[:1024]
        code = request.form.get("mfa_code", "").strip()
        if not g.user.check_password(password):
            validator.errors["old_password"] = "Current password is incorrect."
        if not g.user.mfa_enabled:
            validator.errors["mfa_code"] = "MFA is not enabled."
        elif not verify_totp(decrypt_secret(g.user.mfa_secret_encrypted), code):
            validator.errors["mfa_code"] = "Enter a valid authenticator or recovery code."
        validator.raise_if_errors()
        g.user.mfa_enabled = False
        g.user.mfa_secret_encrypted = None
        g.user.recovery_codes_hash = None
        session.pop("mfa_new_recovery_codes", None)
        log_event("mfa.disabled", "user", g.user.id, "Multi-factor authentication disabled", user_id=g.user.id)
    elif action == "password":
        from app.services.team import strong_password
        password = request.form.get("password", "")
        if not g.user.check_password(request.form.get("old_password", "")[:1024]):
            validator.errors["old_password"] = "Current password is incorrect."
        if not strong_password(password):
            validator.errors["password"] = (
                "Use 12–128 characters with upper, lower, digit and symbol."
            )
        if password != request.form.get("confirm_password"):
            validator.errors["confirm_password"] = "Passwords do not match."
        validator.raise_if_errors()
        g.user.set_password(password)
        log_event("password.changed", "user", g.user.id, "User password changed", user_id=g.user.id)
    else:
        raise ValidationError("Unknown settings action.")
    db.session.commit()
    if action == "password":
        start_session(g.user)
    return action


def _settings_form(settings):
    return {
        "business_name": settings.business_name, "currency": settings.currency,
        "timezone": settings.timezone, "theme": settings.theme,
        "gstin": settings.gstin or "", "state_code": settings.state_code or "27",
        "address": settings.address or "", "phone": settings.phone or "",
        "invoice_prefix": settings.invoice_prefix or "INV",
    }


@bp.route("", methods=["GET", "POST"])
@login_required
def index():
    errors, status = {}, 200
    if request.method == "POST":
        _, errors, status = attempt(save_settings)
        if not errors:
            if request.form.get("action") == "mfa_enable":
                flash("MFA enabled. Save your recovery codes now; they are shown only once.", "success")
            elif request.form.get("action") == "mfa_start":
                flash("Scan the QR code with an authenticator app, then enter the code.", "success")
            else:
                flash("Settings saved.", "success")
            return redirect("/settings", code=303)
        form = {key: value for key, value in request.form.items() if "password" not in key}
    else:
        form = _settings_form(g.business)
    mfa_secret = session.get("mfa_setup_secret") if not g.user.mfa_enabled else None
    return render_template(
        "settings.html", form=form, errors=errors, timezones=COMMON_TIMEZONES,
        state_codes=gst.STATE_CODES,
        mfa_setup=bool(mfa_secret),
        mfa_uri=provisioning_uri(mfa_secret, g.user.username) if mfa_secret else None,
        recovery_codes=session.pop("mfa_new_recovery_codes", None),
    ), status


@bp.get("/mfa/qr.png")
@login_required
def mfa_qr():
    secret = session.get("mfa_setup_secret")
    if not secret or g.user.mfa_enabled:
        abort(404)
    response = Response(qr_png_bytes(provisioning_uri(secret, g.user.username)), mimetype="image/png")
    response.headers["Cache-Control"] = "no-store"
    return response
