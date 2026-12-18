from flask import Blueprint, flash, g, redirect, render_template, request, session, url_for
from sqlalchemy import select

from app.extensions import db
from app.models import AuditEvent, User, utcnow
from app.security import clear_login_failures, reserve_login_attempt, login_required, safe_next_url, start_session
from app.security_crypto import (
    consume_recovery_code, decrypt_secret, hash_password, needs_rehash,
    verify_password, verify_totp,
)
from app.services import tenancy, team

from flask import current_app

bp = Blueprint("auth", __name__, url_prefix="/auth")
_dummy_hash = hash_password("not-a-real-account-password")


def _valid_mfa(user, code: str) -> bool:
    import json
    secret = decrypt_secret(user.mfa_secret_encrypted)
    if secret and verify_totp(secret, code):
        return True
    if code and user.recovery_codes_hash:
        try:
            hashes = json.loads(user.recovery_codes_hash)
        except Exception:
            return False
        ok, remaining = consume_recovery_code(code, hashes)
        if ok:
            user.recovery_codes_hash = json.dumps(remaining)
            return True
    return False


def _finish_login(user):
    from app.services.audit import log_event
    tenant_token = tenancy.set_context(user.tenant_id, user.branch_id or 1)
    try:
        user.last_login_at = utcnow()
        log_event("auth.login", "user", user.id, "User signed in", user_id=user.id)
        db.session.commit()
    finally:
        tenancy.restore_context(tenant_token)
    clear_login_failures()
    start_session(user)


@bp.route("/login", methods=["GET", "POST"])
def login():
    if getattr(g, "user", None):
        return redirect("/")
    errors, status = {}, 200
    target = safe_next_url(request.values.get("next"))
    pending_id = session.get("mfa_pending_user_id")
    if request.method == "POST":
        if pending_id:
            user = db.session.get(User, pending_id)
            code = request.form.get("mfa_code", "").strip()
            if not user or not user.is_active or not user.mfa_enabled:
                session.pop("mfa_pending_user_id", None)
                errors = {"_form": "Sign-in session expired. Enter your password again."}
                status = 401
            elif not _valid_mfa(user, code):
                errors = {"mfa_code": "Enter a valid authenticator or recovery code."}
                status = 401
            else:
                session.pop("mfa_pending_user_id", None)
                _finish_login(user)
                return redirect(target, code=303)
        elif not reserve_login_attempt():
            errors = {"_form": "Too many sign-in attempts. Please try again in 10 minutes."}
            status = 429
        else:
            username = request.form.get("username", "").strip().lower()[:80]
            password = request.form.get("password", "")
            user = db.session.scalar(select(User).where(User.username == username))
            valid = verify_password(user.password_hash if user else _dummy_hash, password[:1024])
            if user and user.is_active and valid and len(password) <= 1024:
                if user.mfa_enabled:
                    if not user.mfa_secret_encrypted:
                        errors = {"_form": "MFA is enabled but not configured. Contact the workspace owner."}
                        status = 401
                    else:
                        session.clear()
                        session["mfa_pending_user_id"] = user.id
                        session["mfa_started"] = utcnow().isoformat()
                        form = {"username": username}
                        return render_template("auth/login.html", errors=errors, next=target, form=form, mfa_step=True), 200
                if needs_rehash(user.password_hash):
                    user.password_hash = hash_password(password)
                _finish_login(user)
                return redirect(target, code=303)
            errors = {"_form": "Invalid username or password."}
            status = 401
    elif pending_id:
        user = db.session.get(User, pending_id)
        if not user:
            session.pop("mfa_pending_user_id", None)
        else:
            return render_template("auth/login.html", errors={}, next=target, form={"username": user.username}, mfa_step=True), 200
    return render_template(
        "auth/login.html", errors=errors, next=target,
        form={"username": request.form.get("username", "")} if request.method == "POST" else {},
        mfa_step=False,
    ), status


@bp.post("/logout")
@login_required
def logout():
    from app.services.audit import log_event
    log_event("auth.logout", "user", g.user.id, "User signed out", user_id=g.user.id)
    db.session.commit()
    session.clear()
    flash("You have been signed out.", "success")
    return redirect(url_for("auth.login"), code=303)


@bp.route("/signup", methods=["GET", "POST"])
def signup():
    if getattr(g, "user", None):
        return redirect("/")
    errors, status = {}, 200
    if request.method == "POST":
        if not current_app.config.get("ALLOW_SIGNUP", True):
            errors = {"_form": "Self-service signup is disabled. Contact your administrator."}
            status = 403
        elif not reserve_login_attempt("signup:" + str(request.remote_addr or "unknown")):
            errors = {"_form": "Too many signup attempts. Please try again later."}
            status = 429
        else:
            try:
                owner = team.register_workspace(request.form)
            except Exception as exc:
                from app.services.errors import ServiceError
                db.session.rollback()
                if isinstance(exc, ServiceError):
                    errors = {"_form": exc.message, **exc.field_errors}
                    status = exc.status_code
                else:
                    raise
            else:
                clear_login_failures("signup:" + str(request.remote_addr or "unknown"))
                _finish_login(owner)
                return redirect("/", code=303)
    return render_template(
        "auth/signup.html", errors=errors,
        form=request.form if request.method == "POST" else {},
    ), status
