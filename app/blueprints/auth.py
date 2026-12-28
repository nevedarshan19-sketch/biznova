from datetime import datetime, timedelta

from flask import (
    Blueprint, current_app, flash, g, make_response, redirect, render_template, request, session, url_for,
)
from sqlalchemy import select

from app.extensions import db
from app.models import AuditEvent, User, utcnow
from app.security import (
    clear_login_failures, clear_rate_bucket, client_ip, login_required, rate_limit_message,
    reserve_attempt, safe_next_url, start_session,
)
from app.security_crypto import (
    consume_recovery_code, decrypt_secret, hash_password, needs_rehash,
    verify_password, verify_totp,
)
from app.services import tenancy, team

bp = Blueprint("auth", __name__, url_prefix="/auth")
_dummy_hash = None


def _dummy_verify_hash() -> str:
    """Build the timing-equalization hash lazily (not at import/CLI time)."""
    global _dummy_hash
    if _dummy_hash is None:
        _dummy_hash = hash_password("not-a-real-account-password")
    return _dummy_hash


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


def _finish_login(user, *, clear_failures=True):
    from app.services.audit import log_event
    tenant_token = tenancy.set_context(user.tenant_id, user.branch_id or 1)
    try:
        user.last_login_at = utcnow()
        log_event("auth.login", "user", user.id, "User signed in", user_id=user.id)
        db.session.commit()
    finally:
        tenancy.restore_context(tenant_token)
    if clear_failures:
        clear_login_failures()
    start_session(user)


def _mfa_pending_expired() -> bool:
    started = session.get("mfa_started")
    if not started:
        return True
    try:
        started_at = datetime.fromisoformat(started)
    except (TypeError, ValueError):
        return True
    seconds = current_app.config.get("MFA_PENDING_SECONDS", 300)
    return seconds <= 0 or utcnow() - started_at > timedelta(seconds=seconds)


@bp.route("/login", methods=["GET", "POST"])
def login():
    if getattr(g, "user", None):
        return redirect("/")
    errors, status, retry_after = {}, 200, 0
    target = safe_next_url(request.values.get("next"))
    pending_id = session.get("mfa_pending_user_id")
    mfa_expired = False
    if pending_id and _mfa_pending_expired():
        # A password-verified MFA challenge is only valid for a short window.
        mfa_expired = True
        session.pop("mfa_pending_user_id", None)
        session.pop("mfa_started", None)
        pending_id = None
    if request.method == "POST":
        if mfa_expired:
            errors = {"_form": "Your sign-in session expired. Enter your username and password again."}
            status = 401
        elif pending_id:
            user = db.session.get(User, pending_id)
            if not user or not user.is_active or not user.mfa_enabled:
                session.pop("mfa_pending_user_id", None)
                session.pop("mfa_started", None)
                errors = {"_form": "Sign-in session expired. Enter your password again."}
                status = 401
            else:
                code = request.form.get("mfa_code", "").strip()
                mfa_key = f"mfa:{client_ip()}:{user.id}"
                decision = reserve_attempt(
                    mfa_key,
                    limit=current_app.config.get("MFA_MAX_ATTEMPTS", 5),
                    window=current_app.config.get("MFA_WINDOW_SECONDS", 300),
                )
                if not decision.allowed:
                    retry_after = decision.retry_after
                    errors = {"_form": rate_limit_message("Too many authentication code attempts.", retry_after)}
                    status = 429
                    # Do not leave a usable pending-MFA cookie after repeated failures.
                    session.pop("mfa_pending_user_id", None)
                    session.pop("mfa_started", None)
                elif not _valid_mfa(user, code):
                    errors = {"mfa_code": "Enter a valid authenticator or recovery code."}
                    status = 401
                else:
                    clear_rate_bucket(mfa_key)
                    clear_rate_bucket(f"login-account:{user.username}")
                    session.pop("mfa_pending_user_id", None)
                    session.pop("mfa_started", None)
                    _finish_login(user)
                    return redirect(target, code=303)
        elif not (decision := reserve_attempt()).allowed:
            retry_after = decision.retry_after
            errors = {"_form": rate_limit_message("Too many sign-in attempts.", retry_after)}
            status = 429
        else:
            username = request.form.get("username", "").strip().lower()[:80]
            password = request.form.get("password", "")
            # A second, more generous bucket per account slows distributed
            # guessing across many client IPs without making lockout trivial.
            account_key = f"login-account:{username}" if username else None
            account = reserve_attempt(
                account_key,
                limit=current_app.config.get("LOGIN_ACCOUNT_MAX_ATTEMPTS", 10),
                window=current_app.config.get("LOGIN_WINDOW_SECONDS", 600),
            ) if account_key else None
            if account is not None and not account.allowed:
                retry_after = account.retry_after
                errors = {"_form": rate_limit_message("Too many sign-in attempts.", retry_after)}
                status = 429
            else:
                user = db.session.scalar(select(User).where(User.username == username))
                valid = verify_password(user.password_hash if user else _dummy_verify_hash(), password[:1024])
                if user and user.is_active and valid and len(password) <= 1024:
                    if account_key:
                        clear_rate_bucket(account_key)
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
            session.pop("mfa_started", None)
        else:
            return render_template("auth/login.html", errors={}, next=target, form={"username": user.username}, mfa_step=True), 200
    response = make_response(render_template(
        "auth/login.html", errors=errors, next=target,
        form={"username": request.form.get("username", "")} if request.method == "POST" else {},
        mfa_step=False,
    ), status)
    if retry_after:
        response.headers["Retry-After"] = str(retry_after)
    return response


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
    errors, status, retry_after = {}, 200, 0
    if request.method == "POST":
        signup_key = "signup:" + client_ip()
        if not current_app.config.get("ALLOW_SIGNUP", True):
            errors = {"_form": "Self-service signup is disabled. Contact your administrator."}
            status = 403
        elif not (decision := reserve_attempt(
            signup_key,
            limit=current_app.config.get("SIGNUP_MAX_ATTEMPTS", 10),
            window=current_app.config.get("SIGNUP_WINDOW_SECONDS", 3600),
        )).allowed:
            retry_after = decision.retry_after
            errors = {"_form": rate_limit_message("Too many signup attempts.", retry_after)}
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
                # A successful workspace creation is a signup attempt too:
                # keep it in the quota so repeated registrations are bounded.
                # It must not clear the login throttle bucket for this IP.
                _finish_login(owner, clear_failures=False)
                return redirect("/", code=303)
    response = make_response(render_template(
        "auth/signup.html", errors=errors,
        form=request.form if request.method == "POST" else {},
    ), status)
    if retry_after:
        response.headers["Retry-After"] = str(retry_after)
    return response
