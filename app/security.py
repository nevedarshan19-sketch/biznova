import hashlib
import hmac
import ipaddress
import math
import time
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import wraps
from threading import Lock
from urllib.parse import unquote, urlsplit

from flask import current_app, g, has_app_context, redirect, request, session, url_for
from sqlalchemy import delete, func, select, text
from app.extensions import db
from app.models import LoginAttempt, User, utcnow
from app.services.tenancy import set_context

_attempts = OrderedDict()
_attempt_lock = Lock()
_LOOPBACK_PEERS = {"127.0.0.1", "::1", "::ffff:127.0.0.1"}


@dataclass(frozen=True)
class LimitResult:
    allowed: bool
    retry_after: int = 0


def safe_next_url(target, fallback="/"):
    if not isinstance(target, str) or not target:
        return fallback
    decoded = unquote(target)
    if any(ord(char) < 32 for char in decoded) or "\\" in decoded:
        return fallback
    try:
        parts = urlsplit(decoded)
    except ValueError:
        return fallback
    if parts.scheme or parts.netloc or not decoded.startswith("/") or decoded.startswith("//"):
        return fallback
    return target


def safe_referrer_path(fallback="/"):
    """Return the same-origin path of the Referer header, never an external URL."""
    referrer = request.referrer or ""
    if not referrer:
        return fallback
    try:
        parts = urlsplit(referrer)
    except ValueError:
        return fallback
    if parts.scheme in ("http", "https") and parts.netloc == request.host:
        local = parts.path or "/"
        if parts.query:
            local = f"{local}?{parts.query}"
        return safe_next_url(local, fallback)
    if not parts.scheme and not parts.netloc:
        return safe_next_url(referrer, fallback)
    return fallback


def _canonical_ip(value):
    if not value:
        return None
    candidate = value.strip()
    if not candidate:
        return None
    try:
        return str(ipaddress.ip_address(candidate))
    except ValueError:
        return None


def _original_peer():
    original = request.environ.get("werkzeug.proxy_fix.orig") or {}
    return original.get("REMOTE_ADDR") or request.remote_addr or ""


def client_ip():
    """Return the end-client IP, never a shared Cloudflare/Render proxy hop.

    Render fronts services with Cloudflare and forwards ``CF-Connecting-IP``
    (set by Cloudflare, not the client). When configured, prefer that header
    instead of ``request.remote_addr``: Werkzeug's ProxyFix with one hop picks
    the rightmost X-Forwarded-For entry, which on Render is the Cloudflare edge
    IP shared by many visitors.
    """
    header = (current_app.config.get("CLIENT_IP_HEADER") or "").strip()
    if header and (_original_peer() in _LOOPBACK_PEERS or current_app.config.get("PROXY_FIX_HOPS", 0)):
        forwarded = request.headers.get(header, "")
        for part in forwarded.split(","):
            ip = _canonical_ip(part)
            if ip:
                return ip
    return _canonical_ip(request.remote_addr) or "unknown"


def _rate_key():
    return client_ip()


def _memory_reserve(key, window, limit):
    now = time.monotonic()
    recent = [stamp for stamp in _attempts.get(key, []) if now - stamp < window]
    _attempts[key] = recent
    _attempts.move_to_end(key)
    while len(_attempts) > 10000:
        _attempts.popitem(last=False)
    if len(recent) >= limit:
        return LimitResult(False, max(1, math.ceil(recent[0] + window - now)))
    recent.append(now)
    return LimitResult(True, 0)


def reserve_attempt(key=None, *, limit=None, window=None):
    """Sliding-window limiter shared through SQL when available.

    Returns a LimitResult with ``retry_after`` seconds when denied.
    """
    key = (key or _rate_key())[:160]
    limit = max(1, int(current_app.config["LOGIN_MAX_ATTEMPTS"] if limit is None else limit))
    window = max(1, int(current_app.config["LOGIN_WINDOW_SECONDS"] if window is None else window))
    with _attempt_lock:
        if has_app_context() and current_app.config.get("RATE_LIMIT_BACKEND", "db") == "db":
            try:
                now = utcnow()
                cutoff = now - timedelta(seconds=window)
                if db.session.get_bind().dialect.name == "postgresql":
                    lock_id = int.from_bytes(hashlib.sha256(key.encode()).digest()[:8], "big", signed=True)
                    db.session.execute(text("SELECT pg_advisory_xact_lock(:lock_id)"), {"lock_id": lock_id})
                db.session.execute(delete(LoginAttempt).where(LoginAttempt.attempted_at < cutoff))
                count = db.session.scalar(select(func.count(LoginAttempt.id)).where(LoginAttempt.bucket_key == key))
                if (count or 0) >= limit:
                    oldest = db.session.scalar(
                        select(func.min(LoginAttempt.attempted_at)).where(LoginAttempt.bucket_key == key)
                    )
                    db.session.commit()
                    if oldest is None:
                        return LimitResult(False, window)
                    remaining = (oldest + timedelta(seconds=window) - now).total_seconds()
                    return LimitResult(False, max(1, math.ceil(remaining)))
                db.session.add(LoginAttempt(bucket_key=key, attempted_at=now))
                db.session.commit()
                return LimitResult(True, 0)
            except Exception:
                db.session.rollback()
        return _memory_reserve(key, window, limit)


def reserve_login_attempt(key=None):
    """Sliding-window login limiter shared through SQL when available."""
    return reserve_attempt(
        key,
        limit=current_app.config["LOGIN_MAX_ATTEMPTS"],
        window=current_app.config["LOGIN_WINDOW_SECONDS"],
    ).allowed


def rate_limit_message(prefix, retry_after):
    seconds = max(1, int(retry_after or 1))
    if seconds >= 60:
        minutes = math.ceil(seconds / 60)
        unit = "minute" if minutes == 1 else "minutes"
        return f"{prefix} Please try again in {minutes} {unit}."
    unit = "second" if seconds == 1 else "seconds"
    return f"{prefix} Please try again in {seconds} {unit}."


def clear_rate_bucket(key):
    """Forget one throttle bucket (used after successful MFA verification)."""
    key = (key or _rate_key())[:160]
    with _attempt_lock:
        _attempts.pop(key, None)
        if has_app_context():
            try:
                db.session.execute(delete(LoginAttempt).where(LoginAttempt.bucket_key == key))
                db.session.commit()
            except Exception:
                db.session.rollback()


def clear_login_failures(key=None):
    clear_rate_bucket(key)


def reset_rate_limits():
    with _attempt_lock:
        _attempts.clear()
        if has_app_context():
            try:
                db.session.execute(delete(LoginAttempt))
                db.session.commit()
            except Exception:
                db.session.rollback()


def session_expired():
    if not session.get("user_id"):
        return False
    try:
        seen = datetime.fromisoformat(session["last_seen"])
        return utcnow() - seen > current_app.config["SESSION_IDLE_TIMEOUT"]
    except (KeyError, ValueError, TypeError):
        return True


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not getattr(g, "user", None):
            return redirect(url_for("auth.login", next=request.full_path if request.method == "GET" else "/"))
        return view(*args, **kwargs)
    return wrapped


def credential_stamp(user):
    return hmac.new(current_app.secret_key.encode(), user.password_hash.encode(), hashlib.sha256).hexdigest()


def start_session(user):
    session.clear()
    session.permanent = True
    session["user_id"] = user.id
    session["credential_stamp"] = credential_stamp(user)
    session["last_seen"] = utcnow().isoformat()


def load_user():
    g.user = None
    set_context(1, 1)
    if session_expired():
        session.clear()
    if session.get("user_id"):
        g.user = db.session.get(User, session["user_id"])
        if (
            not g.user
            or not g.user.is_active
            or not hmac.compare_digest(session.get("credential_stamp", ""), credential_stamp(g.user))
        ):
            session.clear()
            g.user = None
        else:
            set_context(g.user.tenant_id, session.get("branch_id") or g.user.branch_id or 1)
            session["last_seen"] = utcnow().isoformat()
