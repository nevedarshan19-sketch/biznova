"""Separate platform-operator console for commercial administration.

Authentication uses its own ``PlatformAdmin`` table and session key and is
completely separate from tenant workspace users. Tenant sessions can never
open these routes and a platform session never authenticates a tenant.
"""
import hmac
from functools import wraps

from flask import Blueprint, flash, redirect, render_template, request, session, url_for

from sqlalchemy import select

from app.extensions import db
from app.models import PlatformAdmin
from app.security import client_ip, credential_stamp, rate_limit_message, reserve_attempt
from app.services import commercial
from app.services.errors import ServiceError

bp = Blueprint("platform", __name__, url_prefix="/platform")

SESSION_ADMIN_KEY = "platform_admin_id"
SESSION_STAMP_KEY = "platform_admin_stamp"
_dummy_hash = None


def _dummy_verify_hash() -> str:
    global _dummy_hash
    if _dummy_hash is None:
        from app.security_crypto import hash_password
        _dummy_hash = hash_password("not-a-real-platform-password")
    return _dummy_hash


def _current_admin() -> PlatformAdmin | None:
    admin_id = session.get(SESSION_ADMIN_KEY)
    if not admin_id:
        return None
    admin = db.session.get(PlatformAdmin, admin_id)
    if (
        admin is None or not admin.is_active
        or not hmac.compare_digest(session.get(SESSION_STAMP_KEY, ""), credential_stamp(admin))
    ):
        session.pop(SESSION_ADMIN_KEY, None)
        session.pop(SESSION_STAMP_KEY, None)
        return None
    return admin


def platform_admin_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        admin = _current_admin()
        if admin is None:
            return redirect(url_for("platform.login"))
        from flask import g
        g.platform_admin = admin
        return view(*args, **kwargs)
    return wrapped


@bp.route("/login", methods=["GET", "POST"])
def login():
    if _current_admin() is not None:
        return redirect(url_for("platform.dashboard"))
    errors, status, retry_after = {}, 200, 0
    if request.method == "POST":
        decision = reserve_attempt(
            f"platform-login:{client_ip()}",
            limit=5, window=600,
        )
        if not decision.allowed:
            retry_after = decision.retry_after
            errors = {"_form": rate_limit_message("Too many platform sign-in attempts.", retry_after)}
            status = 429
        else:
            username = (request.form.get("username") or "").strip().lower()[:80]
            password = request.form.get("password") or ""
            admin = db.session.scalar(select(PlatformAdmin).where(PlatformAdmin.username == username))
            from app.security_crypto import verify_password
            valid = verify_password(admin.password_hash if admin else _dummy_verify_hash(), password[:1024])
            if admin and admin.is_active and valid:
                session.clear()
                session.permanent = True
                session[SESSION_ADMIN_KEY] = admin.id
                session[SESSION_STAMP_KEY] = credential_stamp(admin)
                from app.models import utcnow
                admin.last_login_at = utcnow()
                commercial.platform_audit(
                    "platform.login", "platform_admin", admin.id,
                    f"Platform admin {admin.username} signed in",
                    {"admin_id": admin.id, "admin": admin.username},
                )
                db.session.commit()
                return redirect(url_for("platform.dashboard"), code=303)
            errors = {"_form": "Invalid platform username or password."}
            status = 401
    response = render_template("platform/login.html", errors=errors, form=request.form if request.method == "POST" else {})
    from flask import make_response
    result = make_response(response, status)
    if retry_after:
        result.headers["Retry-After"] = str(retry_after)
    return result


@bp.post("/logout")
def logout():
    admin = _current_admin()
    session.pop(SESSION_ADMIN_KEY, None)
    session.pop(SESSION_STAMP_KEY, None)
    if admin is not None:
        commercial.platform_audit(
            "platform.logout", "platform_admin", admin.id,
            f"Platform admin {admin.username} signed out",
            {"admin_id": admin.id, "admin": admin.username},
        )
        db.session.commit()
    flash("You have been signed out of the platform console.", "success")
    return redirect(url_for("platform.login"), code=303)


@bp.get("")
@platform_admin_required
def dashboard():
    from flask import g
    overview = commercial.platform_overview()
    return render_template(
        "platform/dashboard.html", admin=g.platform_admin, **overview,
        features=commercial.FEATURE_KEYS, feature_labels=commercial.FEATURE_LABELS,
        plans=commercial.list_plans(),
    )


@bp.post("/settings/trial-days")
@platform_admin_required
def update_trial_days():
    from flask import g
    try:
        days = commercial.update_trial_days(request.form.get("trial_days"), g.platform_admin)
    except ServiceError as exc:
        db.session.rollback()
        flash(exc.message, "error")
    else:
        flash(f"Default trial duration updated to {days} days for new workspaces.", "success")
    return redirect(url_for("platform.dashboard") + "#settings", code=303)


@bp.post("/tenants/<int(min=1, max=2147483647):tenant_id>/extend")
@platform_admin_required
def extend_trial(tenant_id):
    from flask import g
    try:
        tenant = commercial.extend_trial(
            tenant_id, request.form.get("days"), request.form.get("reason", ""), g.platform_admin,
        )
    except ServiceError as exc:
        db.session.rollback()
        flash(exc.message, "error")
    else:
        flash(f"Extended trial for {tenant.name} until {tenant.trial_ends_at.date().isoformat()} (UTC).", "success")
    return redirect(url_for("platform.dashboard") + "#tenants", code=303)


@bp.post("/plans/<code>")
@platform_admin_required
def update_plan(code):
    from flask import g
    try:
        plan = commercial.save_plan_configuration(
            code, request.form.getlist("features"),
            request.form.get("max_users", ""), request.form.get("max_branches", ""),
            g.platform_admin,
        )
    except ServiceError as exc:
        db.session.rollback()
        flash(exc.message, "error")
    else:
        flash(f"Updated entitlements for the {plan['name']} plan.", "success")
    return redirect(url_for("platform.dashboard") + "#plans", code=303)
