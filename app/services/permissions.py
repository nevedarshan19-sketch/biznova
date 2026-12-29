"""Role-based permissions for workspace users."""
from functools import wraps

from flask import abort, g, redirect, request, url_for

from app.models.user import (
    ROLE_ACCOUNTANT, ROLE_CASHIER, ROLE_INVENTORY_MANAGER, ROLE_MANAGER, ROLE_OWNER,
)

OWNER = ROLE_OWNER
MANAGER = ROLE_MANAGER
ACCOUNTANT = ROLE_ACCOUNTANT
CASHIER = ROLE_CASHIER
INVENTORY = ROLE_INVENTORY_MANAGER

ROLE_PERMISSIONS = {
    OWNER: {"*"},
    MANAGER: {
        "dashboard.view", "catalog.view", "catalog.manage", "sales.view", "sales.manage",
        "sales.void", "purchases.view", "purchases.manage", "purchases.void",
        "expenses.view", "expenses.manage", "reports.view", "returns.view", "returns.manage",
        "payments.view", "payments.manage", "payments.refund", "gst.view", "gst.export",
        "tally.view", "tally.export", "insights.view", "branches.view",
        "team.view", "branches.manage", "assistant.view",
    },
    ACCOUNTANT: {
        "dashboard.view", "catalog.view", "sales.view", "purchases.view", "purchases.manage",
        "purchases.void", "expenses.view", "expenses.manage", "reports.view", "returns.view",
        "payments.view", "payments.refund", "gst.view", "gst.export", "tally.view",
        "tally.export", "insights.view", "branches.view", "assistant.view",
    },
    CASHIER: {
        "dashboard.view", "catalog.view", "sales.view", "sales.manage", "returns.view",
        "returns.manage", "payments.view", "payments.manage", "branches.view", "assistant.view",
    },
    INVENTORY: {
        "dashboard.view", "catalog.view", "catalog.manage", "purchases.view",
        "purchases.manage", "purchases.void", "reports.view", "returns.view",
        "gst.view", "insights.view", "branches.view", "assistant.view",
    },
}


def has_permission(permission: str, user=None) -> bool:
    user = user if user is not None else getattr(g, "user", None)
    if not user or not getattr(user, "is_active", True):
        return False
    allowed = ROLE_PERMISSIONS.get(user.role, set())
    return "*" in allowed or permission in allowed


def permission_required(permission: str):
    def decorator(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if not getattr(g, "user", None):
                return redirect(url_for("auth.login", next=request.full_path if request.method == "GET" else "/"))
            if not has_permission(permission):
                abort(403, description="Your role does not allow this action.")
            return view(*args, **kwargs)
        return wrapped
    return decorator
