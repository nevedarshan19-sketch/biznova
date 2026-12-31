"""Backend entitlement, expiry and business-module guards for workspace routes.

These decorators are the server-side gate: hiding a link in the UI is never
treated as enforcement. Every check reads the single entitlement source of
truth in ``app.services.commercial``.
"""
from functools import wraps

from flask import abort, g, jsonify, redirect, render_template, request, url_for

from app.services import business_types, commercial, billing


def _wants_json() -> bool:
    if request.path.startswith("/assistant") or request.path == "/payments/vault":
        return True
    best = request.accept_mimetypes.best
    return best == "application/json" and request.accept_mimetypes[best] > request.accept_mimetypes["text/html"]


def _login_redirect():
    return redirect(url_for("auth.login", next=request.full_path if request.method == "GET" else "/"))


def locked_response(entitlement, feature=None, reason="plan"):
    """Render the upgrade/locked page (or JSON for API-style endpoints)."""
    label = commercial.feature_label(feature) if feature else None
    if reason == "expired":
        message = (
            "Your free trial has expired. New business transactions and paid features are paused, "
            "but your records are preserved and exports remain available. Choose a plan to continue."
        )
    else:
        message = (
            f"{label} is not included in your current plan ({entitlement.plan_name}). "
            "Choose a plan that includes it to unlock this feature."
        )
    if _wants_json():
        return jsonify({
            "ok": False,
            "code": "trial_expired" if reason == "expired" else "feature_locked",
            "error": message,
            "message": message,
            "feature": feature,
            "upgrade_url": "/billing",
        }), (402 if reason == "expired" else 403)
    try:
        plans = commercial.list_plans()
        configured = billing.billing_configured()
    except Exception:
        plans = commercial.default_plans()
        configured = False
    relevant = [plan for plan in plans if feature and feature in plan["features"]] if reason == "plan" else plans
    status = 402 if reason == "expired" else 403
    body = render_template(
        "billing/locked.html", entitlement=entitlement, feature=feature,
        feature_label=label, reason=reason, message=message, plans=plans,
        relevant_plans=relevant, billing_configured=configured, entitlement_banner_hidden=True,
    )
    return body, status


def active_required(view):
    """Block new business writes and paid feature use after trial/plan expiry."""
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not getattr(g, "user", None):
            return _login_redirect()
        ent = commercial.effective_entitlements()
        if ent.is_expired:
            return locked_response(ent, None, "expired")
        return view(*args, **kwargs)
    return wrapped


def feature_required(feature, *, allow_expired=False):
    """Require a plan entitlement for a feature.

    ``allow_expired=True`` is used only for read-only viewing/exporting routes
    that must stay available after expiry so owners can keep their data.
    """
    def decorator(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if not getattr(g, "user", None):
                return _login_redirect()
            ent = commercial.effective_entitlements()
            if feature in ent.features:
                return view(*args, **kwargs)
            if ent.is_expired and allow_expired:
                return view(*args, **kwargs)
            if ent.is_expired:
                return locked_response(ent, feature, "expired")
            return locked_response(ent, feature, "plan")
        return wrapped
    return decorator


def module_required(module):
    """Blocks modules that the workspace's business type does not include."""
    def decorator(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if not commercial.module_enabled_for_tenant(module):
                message = (
                    f"The {module} module is not enabled for this business type "
                    f"({business_types.get(g.business_type or 'general')['label']})."
                )
                if _wants_json():
                    return jsonify({"ok": False, "code": "module_disabled", "error": message, "message": message}), 404
                abort(404, description=message)
            return view(*args, **kwargs)
        return wrapped
    return decorator
