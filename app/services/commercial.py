"""Trial, subscription entitlement, notification and platform-admin services.

All timestamps are stored as naive UTC, matching the rest of BizNova. The
entitlement helpers are the single backend source of truth used by routes,
templates and team/branch limits.
"""
import json
import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from flask import current_app
from sqlalchemy import func, select

from app.extensions import db
from app.models import (
    AuditEvent, BillingOrder, Branch, Plan, PlatformAdmin, PlatformSetting,
    Tenant, TenantNotification, User,
    PLAN_STARTER, PLAN_PROFESSIONAL, PLAN_BUSINESS, PLAN_CODES,
    TRIAL_DAYS_DEFAULT, TRIAL_DAYS_MAX, TRIAL_EXTENSION_MAX_DAYS, TRIAL_MILESTONES, utcnow,
)
from app.services import audit, tenancy
from app.services.errors import ConflictError, ForbiddenError, NotFoundError, ValidationError

FEATURE_LABELS = {
    "core": "Dashboard, products, sales, purchases, expenses and payments",
    "reports": "Reports and CSV exports",
    "exports": "Data exports",
    "shop": "Digital shop studio",
    "gst": "GST working papers and exports (GSTR-1 / GSTR-3B preparation)",
    "returns": "Sales returns and credit notes",
    "insights": "Deterministic business insights",
    "assistant": "AI business assistant",
    "tally": "Tally XML / XLSX / CSV exports",
}
FEATURE_KEYS = tuple(FEATURE_LABELS)

# Default plan catalogue; platform admins can change features/limits in the DB.
PLAN_DEFAULTS = {
    PLAN_STARTER: {
        "code": PLAN_STARTER, "name": "Starter", "price_paise": 19900, "sort_order": 1,
        "features": ["core", "reports", "exports", "shop"],
        "limits": {"max_users": 3, "max_branches": 1},
        "summary": "Core billing, stock, expenses, payments and reports for one shop.",
    },
    PLAN_PROFESSIONAL: {
        "code": PLAN_PROFESSIONAL, "name": "Professional", "price_paise": 39900, "sort_order": 2,
        "features": ["core", "reports", "exports", "shop", "gst", "returns", "insights", "assistant"],
        "limits": {"max_users": 10, "max_branches": 3},
        "summary": "Adds GST working papers, returns, insights and the business assistant.",
    },
    PLAN_BUSINESS: {
        "code": PLAN_BUSINESS, "name": "Business", "price_paise": 79900, "sort_order": 3,
        "features": ["core", "reports", "exports", "shop", "gst", "returns", "insights", "assistant", "tally"],
        "limits": {"max_users": 50, "max_branches": 10},
        "summary": "Adds Tally exports and higher team and branch limits.",
    },
}
TRIAL_LIMITS = {"max_users": 10, "max_branches": 3}
ALL_FEATURES = frozenset(FEATURE_KEYS)


@dataclass(frozen=True)
class Entitlement:
    tenant_id: int
    status: str  # legacy | active | trial | expired
    plan_code: str | None
    plan_name: str
    price_paise: int
    features: frozenset = field(default_factory=frozenset)
    limits: dict = field(default_factory=dict)
    trial_ends_at: datetime | None = None
    plan_expires_at: datetime | None = None
    days_left: int = 0
    trial_extended_days: int = 0

    @property
    def is_active(self) -> bool:
        return self.status in ("legacy", "active", "trial")

    @property
    def is_trial(self) -> bool:
        return self.status == "trial"

    @property
    def is_expired(self) -> bool:
        return self.status == "expired"

    @property
    def is_paid(self) -> bool:
        return self.status == "active"

    @property
    def is_legacy(self) -> bool:
        return self.status == "legacy"

    @property
    def status_label(self) -> str:
        return {
            "legacy": "Legacy active",
            "active": "Active subscription",
            "trial": "Free trial",
            "expired": "Trial expired",
        }.get(self.status, self.status)


def _plan_limit(raw, key):
    if not isinstance(raw, dict):
        return None
    value = raw.get(key)
    if value in (None, ""):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _parse_json(raw, fallback):
    try:
        value = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return fallback
    return value if isinstance(value, type(fallback)) else fallback


def _plan_from_row(row: Plan | None, code: str) -> dict:
    default = PLAN_DEFAULTS[code]
    if row is None:
        return {
            "code": code, "name": default["name"], "price_paise": default["price_paise"],
            "features": list(default["features"]), "limits": dict(default["limits"]),
            "sort_order": default["sort_order"], "summary": default["summary"], "configured": False,
        }
    features = [item for item in _parse_json(row.features_json, []) if item in FEATURE_KEYS]
    limits_raw = _parse_json(row.limits_json, {})
    limits = {key: _plan_limit(limits_raw, key) for key in ("max_users", "max_branches")}
    return {
        "code": row.code, "name": row.name, "price_paise": row.price_paise,
        "features": features, "limits": limits,
        "sort_order": row.sort_order, "summary": default.get("summary", ""), "configured": True,
    }


def get_plan(code: str) -> dict | None:
    if code not in PLAN_DEFAULTS:
        return None
    row = db.session.scalar(select(Plan).where(Plan.code == code))
    return _plan_from_row(row, code)


def list_plans() -> list[dict]:
    rows = {row.code: row for row in db.session.scalars(select(Plan)).all()}
    plans = [_plan_from_row(rows.get(code), code) for code in PLAN_CODES]
    return sorted(plans, key=lambda item: item["sort_order"])


def default_plans() -> list[dict]:
    """Static plan catalogue used when the database is unavailable (error pages)."""
    plans = [_plan_from_row(None, code) for code in PLAN_CODES]
    return sorted(plans, key=lambda item: item["sort_order"])


def plans_with_feature(feature: str) -> list[dict]:
    return [plan for plan in list_plans() if feature in plan["features"]]


def trial_label(tenant: Tenant | None) -> str:
    if tenant is not None and tenant.trial_started_at and tenant.trial_ends_at:
        days = max(1, int(round((tenant.trial_ends_at - tenant.trial_started_at).total_seconds() / 86400)))
    else:
        try:
            days = get_trial_days()
        except Exception:
            days = TRIAL_DAYS_DEFAULT
    return f"{days}-day free trial"


def feature_label(feature: str) -> str:
    return FEATURE_LABELS.get(feature, feature.replace("_", " ").title())


def get_trial_days() -> int:
    """Configured default trial duration for new workspaces, always 1..60."""
    row = db.session.scalar(select(PlatformSetting).where(PlatformSetting.key == "trial_days"))
    raw = row.value if row is not None else None
    if raw is None:
        raw = current_app.config.get("TRIAL_DAYS", TRIAL_DAYS_DEFAULT)
    try:
        days = int(raw)
    except (TypeError, ValueError):
        days = TRIAL_DAYS_DEFAULT
    return max(1, min(TRIAL_DAYS_MAX, days))


def effective_entitlements(tenant: Tenant | int | None = None, *, now: datetime | None = None) -> Entitlement:
    if isinstance(tenant, int):
        tenant = db.session.get(Tenant, tenant)
    elif tenant is None:
        tenant = tenancy.get_tenant()
    now = now or utcnow()
    if tenant is None:
        return Entitlement(
            tenant_id=0, status="legacy", plan_code=None, plan_name="Legacy active",
            price_paise=0, features=ALL_FEATURES, limits={"max_users": None, "max_branches": None},
        )
    trial_started = tenant.trial_started_at
    trial_ends = tenant.trial_ends_at
    plan_expires = tenant.plan_expires_at
    # Existing pre-Commercial workspaces (and legacy single-workspace test data
    # with no trial timestamps) remain active without payment.
    if tenant.is_grandfathered or (trial_started is None and plan_expires is None and not tenant.plan_code):
        return Entitlement(
            tenant_id=tenant.id, status="legacy", plan_code=None, plan_name="Legacy active",
            price_paise=0, features=ALL_FEATURES, limits={"max_users": None, "max_branches": None},
            trial_ends_at=trial_ends, trial_extended_days=tenant.trial_extended_days or 0,
        )
    if tenant.plan_code and plan_expires and plan_expires > now:
        plan = get_plan(tenant.plan_code)
        if plan is not None:
            return Entitlement(
                tenant_id=tenant.id, status="active", plan_code=plan["code"], plan_name=plan["name"],
                price_paise=plan["price_paise"], features=frozenset(plan["features"]),
                limits={key: _plan_limit(plan["limits"], key) for key in ("max_users", "max_branches")},
                trial_ends_at=trial_ends, plan_expires_at=plan_expires,
                trial_extended_days=tenant.trial_extended_days or 0,
            )
    if trial_ends and trial_ends > now and not tenant.plan_code:
        seconds = (trial_ends - now).total_seconds()
        days_left = max(0, int(math.ceil(seconds / 86400)))
        return Entitlement(
            tenant_id=tenant.id, status="trial", plan_code=None, plan_name=trial_label(tenant),
            price_paise=0, features=ALL_FEATURES, limits=dict(TRIAL_LIMITS),
            trial_ends_at=trial_ends, days_left=days_left,
            trial_extended_days=tenant.trial_extended_days or 0,
        )
    return Entitlement(
        tenant_id=tenant.id, status="expired", plan_code=None, plan_name="Trial expired",
        price_paise=0, features=frozenset(), limits={"max_users": 0, "max_branches": 0},
        trial_ends_at=trial_ends, plan_expires_at=plan_expires,
        trial_extended_days=tenant.trial_extended_days or 0,
    )


def feature_enabled(feature: str, tenant: Tenant | int | None = None) -> bool:
    return feature in effective_entitlements(tenant).features


def module_enabled_for_tenant(module: str, tenant: Tenant | int | None = None) -> bool:
    from app.services import business_types
    if isinstance(tenant, int):
        tenant = db.session.get(Tenant, tenant)
    elif tenant is None:
        tenant = tenancy.get_tenant()
    code = tenant.business_type if tenant is not None else "general"
    return business_types.module_enabled(code, module)


def assert_can_add_user(tenant_id: int | None = None) -> None:
    tenant_id = tenant_id or tenancy.current_tenant_id()
    ent = effective_entitlements(tenant_id)
    if not ent.is_active:
        raise ForbiddenError("Your free trial has expired. Choose a paid plan to add team members.")
    limit = ent.limits.get("max_users")
    if limit is not None:
        count = db.session.scalar(select(func.count(User.id)).where(User.tenant_id == tenant_id)) or 0
        if count >= limit:
            plan_text = f" on the {ent.plan_name} plan" if ent.is_paid else ""
            raise ForbiddenError(
                f"Your workspace can have up to {limit} user{'s' if limit != 1 else ''}{plan_text}. "
                "Upgrade your plan to add more team members."
            )


def assert_can_add_branch(tenant_id: int | None = None) -> None:
    tenant_id = tenant_id or tenancy.current_tenant_id()
    ent = effective_entitlements(tenant_id)
    if not ent.is_active:
        raise ForbiddenError("Your free trial has expired. Choose a paid plan to add branches.")
    limit = ent.limits.get("max_branches")
    if limit is not None:
        count = db.session.scalar(select(func.count(Branch.id)).where(Branch.tenant_id == tenant_id)) or 0
        if count >= limit:
            plan_text = f" on the {ent.plan_name} plan" if ent.is_paid else ""
            raise ForbiddenError(
                f"Your workspace can have up to {limit} branch{'es' if limit != 1 else ''}{plan_text}. "
                "Upgrade your plan to add more branches."
            )


# ---------------------------------------------------------------------------
# Notifications
# ---------------------------------------------------------------------------
def add_notification(tenant_id: int, kind: str, dedupe_key: str, title: str, body: str, link: str | None = None):
    existing = db.session.scalar(select(TenantNotification.id).where(
        TenantNotification.tenant_id == tenant_id, TenantNotification.dedupe_key == dedupe_key,
    ))
    if existing:
        return None
    item = TenantNotification(
        tenant_id=tenant_id, kind=kind[:40], dedupe_key=dedupe_key[:80],
        title=title[:160], body=body[:400], link=(link or None),
    )
    db.session.add(item)
    return item


def sync_trial_notifications(tenant: Tenant, *, now: datetime | None = None) -> int:
    """Create any due trial notifications (30/15/7/3/2/1 days and expiry) once each."""
    now = now or utcnow()
    ent = effective_entitlements(tenant, now=now)
    added = 0
    if ent.status == "trial" and ent.trial_ends_at is not None:
        end_date = ent.trial_ends_at.date().isoformat()
        for milestone in sorted(TRIAL_MILESTONES, reverse=True):
            if ent.days_left <= milestone:
                item = add_notification(
                    tenant.id, "trial", f"trial_{milestone}",
                    f"{milestone} day{'s' if milestone != 1 else ''} left in your free trial",
                    f"Your free trial ends on {end_date} (UTC). Choose a plan to keep writing new transactions; "
                    "your data stays available and exports remain allowed.",
                    "/billing",
                )
                if item is not None:
                    added += 1
    elif ent.status == "expired" and tenant.trial_ends_at is not None:
        item = add_notification(
            tenant.id, "trial", "trial_expired",
            "Your free trial has expired",
            "New business transactions are read-only until you choose a plan. Your data and exports are preserved.",
            "/billing",
        )
        if item is not None:
            added += 1
    return added


def notifications_for(tenant_id: int, limit: int = 5):
    return db.session.scalars(
        select(TenantNotification).where(TenantNotification.tenant_id == tenant_id)
        .order_by(TenantNotification.read_at.is_not(None), TenantNotification.created_at.desc(), TenantNotification.id.desc())
        .limit(limit)
    ).all()


def unread_notification_count(tenant_id: int) -> int:
    return db.session.scalar(select(func.count(TenantNotification.id)).where(
        TenantNotification.tenant_id == tenant_id, TenantNotification.read_at.is_(None),
    )) or 0


def mark_notification_read(notification_id: int, tenant_id: int) -> TenantNotification:
    item = db.session.scalar(select(TenantNotification).where(
        TenantNotification.id == notification_id, TenantNotification.tenant_id == tenant_id,
    ))
    if item is None:
        raise NotFoundError("Notification not found.")
    if item.read_at is None:
        item.read_at = utcnow()
        db.session.commit()
    return item


def mark_all_notifications_read(tenant_id: int) -> int:
    rows = db.session.scalars(select(TenantNotification).where(
        TenantNotification.tenant_id == tenant_id, TenantNotification.read_at.is_(None),
    )).all()
    now = utcnow()
    for row in rows:
        row.read_at = now
    if rows:
        db.session.commit()
    return len(rows)


# ---------------------------------------------------------------------------
# Platform admin and configuration
# ---------------------------------------------------------------------------
def _platform_audit(event_type: str, entity_type: str, entity_id: int | None, summary: str,
                    details: dict, tenant_id: int = 0):
    token = tenancy.set_context(tenant_id or 0, 1)
    try:
        return audit.log_event(event_type, entity_type, entity_id, summary, details=details, user_id=None)
    finally:
        tenancy.restore_context(token)


def platform_audit(event_type: str, entity_type: str, entity_id: int | None, summary: str,
                   details: dict, tenant_id: int = 0):
    """Public audited platform action helper (tenant 0 = platform scope)."""
    return _platform_audit(event_type, entity_type, entity_id, summary, details, tenant_id=tenant_id)


def create_platform_admin(username: str, password: str, display_name: str | None = None) -> PlatformAdmin:
    username = (username or "").strip().lower()
    if not (3 <= len(username) <= 80) or not all(ch.isalnum() or ch in "._-" for ch in username):
        raise ValidationError("Use 3-80 lowercase letters, digits, dots, underscores or dashes.", {"username": "Invalid username."})
    from app.services.team import strong_password
    if not strong_password(password or ""):
        raise ValidationError("Use 12-128 characters with upper, lower, digit and symbol.", {"password": "Weak password."})
    if db.session.scalar(select(PlatformAdmin.id).where(PlatformAdmin.username == username)):
        raise ConflictError("That platform admin username already exists.")
    admin = PlatformAdmin(
        username=username, display_name=(display_name or username)[:120],
    )
    admin.set_password(password)
    db.session.add(admin)
    db.session.flush()
    _platform_audit("platform.admin_created", "platform_admin", admin.id, f"Created platform admin {username}", {})
    db.session.commit()
    return admin


def _active_admin(admin: PlatformAdmin | None) -> PlatformAdmin:
    if admin is None or not getattr(admin, "is_active", False):
        raise ForbiddenError("Platform administrator access is required.")
    return admin


def update_trial_days(days, admin: PlatformAdmin) -> int:
    _active_admin(admin)
    try:
        value = int(days)
    except (TypeError, ValueError):
        raise ValidationError("Trial days must be a whole number between 1 and 60.", {"trial_days": "Enter 1-60 days."})
    if not (1 <= value <= TRIAL_DAYS_MAX):
        raise ValidationError(
            f"Trial duration must be between 1 and {TRIAL_DAYS_MAX} days.", {"trial_days": "Enter 1-60 days."}
        )
    row = db.session.scalar(select(PlatformSetting).where(PlatformSetting.key == "trial_days"))
    before = row.value if row is not None else str(TRIAL_DAYS_DEFAULT)
    if row is None:
        row = PlatformSetting(key="trial_days", value=str(value))
        db.session.add(row)
    else:
        row.value = str(value)
    _platform_audit(
        "platform.trial_days_updated", "platform_setting", row.id,
        f"Default trial duration changed to {value} days",
        {"admin_id": admin.id, "admin": admin.username, "before": before, "after": str(value)},
    )
    db.session.commit()
    return value


def extend_trial(tenant_id: int, days, reason: str, admin: PlatformAdmin) -> Tenant:
    _active_admin(admin)
    tenant = db.session.get(Tenant, tenant_id)
    if tenant is None:
        raise NotFoundError("Workspace not found.")
    try:
        value = int(days)
    except (TypeError, ValueError):
        raise ValidationError("Extension days must be between 1 and 60.", {"days": "Enter 1-60 days."})
    if not (1 <= value <= TRIAL_EXTENSION_MAX_DAYS):
        raise ValidationError(
            f"Each extension must be between 1 and {TRIAL_EXTENSION_MAX_DAYS} days.", {"days": "Enter 1-60 days."}
        )
    reason = (reason or "").strip()
    if len(reason) < 3 or len(reason) > 300:
        raise ValidationError("Give a reason (3-300 characters) for the audit trail.", {"reason": "Reason is required."})
    ent = effective_entitlements(tenant)
    if tenant.is_grandfathered or ent.is_legacy:
        raise ConflictError("This legacy workspace is already active and does not need a trial extension.")
    if ent.is_paid:
        raise ConflictError("This workspace has an active paid plan; trial extensions do not apply until it expires.")
    total_extension = (tenant.trial_extended_days or 0) + value
    if total_extension > TRIAL_EXTENSION_MAX_DAYS:
        raise ConflictError(
            f"This workspace has already received {tenant.trial_extended_days or 0} extension day(s); "
            f"the maximum extension budget is {TRIAL_EXTENSION_MAX_DAYS} days."
        )
    now = utcnow()
    if tenant.trial_started_at is None:
        tenant.trial_started_at = now
    before_end = tenant.trial_ends_at
    base = max(now, before_end) if before_end is not None else now
    tenant.trial_ends_at = base + timedelta(days=value)
    tenant.trial_extended_days = total_extension
    # An extension restores trial access if the workspace had no paid plan.
    if tenant.plan_code and tenant.plan_expires_at and tenant.plan_expires_at <= now:
        tenant.plan_code = None
        tenant.plan_started_at = None
        tenant.plan_expires_at = None
    add_notification(
        tenant.id, "trial", f"trial_extended_{before_end.isoformat() if before_end else 'new'}_{value}",
        f"Your free trial was extended by {value} days",
        f"Your workspace can now use BizNova until {tenant.trial_ends_at.date().isoformat()} (UTC).",
        "/billing",
    )
    _platform_audit(
        "trial.extended", "tenant", tenant.id,
        f"Extended trial for {tenant.name} by {value} day(s)",
        {
            "admin_id": admin.id, "admin": admin.username, "days": value, "reason": reason,
            "before_ends_at": before_end.isoformat() if before_end else None,
            "after_ends_at": tenant.trial_ends_at.isoformat(),
            "total_extended_days": total_extension,
        },
        tenant_id=tenant.id,
    )
    db.session.commit()
    return tenant


def ensure_plans_seeded() -> None:
    existing = {row.code for row in db.session.scalars(select(Plan)).all()}
    for code in PLAN_CODES:
        if code in existing:
            continue
        default = PLAN_DEFAULTS[code]
        db.session.add(Plan(
            code=code, name=default["name"], price_paise=default["price_paise"],
            features_json=json.dumps(default["features"]), limits_json=json.dumps(default["limits"]),
            is_active=True, sort_order=default["sort_order"],
        ))
    db.session.flush()


def save_plan_configuration(code: str, features, max_users, max_branches, admin: PlatformAdmin) -> dict:
    _active_admin(admin)
    if code not in PLAN_DEFAULTS:
        raise NotFoundError("Plan not found.")
    if isinstance(features, str):
        features = [features]
    chosen = [feature for feature in FEATURE_KEYS if feature in set(features or [])]
    if "core" not in chosen:
        raise ValidationError("A plan must include the core ledger feature.", {"features": "Keep core enabled."})
    limits = {}
    for key, raw in (("max_users", max_users), ("max_branches", max_branches)):
        text = str(raw if raw is not None else "").strip()
        if text == "":
            limits[key] = None
            continue
        try:
            value = int(text)
        except (TypeError, ValueError):
            raise ValidationError("Limits must be whole numbers or blank for unlimited.", {key: "Invalid limit."})
        if not (1 <= value <= 100000):
            raise ValidationError("Limits must be between 1 and 100000, or blank for unlimited.", {key: "Invalid limit."})
        limits[key] = value
    ensure_plans_seeded()
    row = db.session.scalar(select(Plan).where(Plan.code == code))
    before = {"features": _parse_json(row.features_json, []), "limits": _parse_json(row.limits_json, {})}
    row.features_json = json.dumps(chosen)
    row.limits_json = json.dumps(limits)
    _platform_audit(
        "platform.plan_updated", "plan", row.id, f"Updated entitlements for the {row.name} plan",
        {"admin_id": admin.id, "admin": admin.username, "plan": code, "before": before, "after": {"features": chosen, "limits": limits}},
    )
    db.session.commit()
    return get_plan(code)


def platform_overview(now: datetime | None = None) -> dict:
    now = now or utcnow()
    tenants = db.session.scalars(select(Tenant).order_by(Tenant.created_at.desc(), Tenant.id.desc())).all()
    rows = []
    counts = {"legacy": 0, "active": 0, "trial": 0, "expired": 0}
    for tenant in tenants:
        ent = effective_entitlements(tenant, now=now)
        counts[ent.status] = counts.get(ent.status, 0) + 1
        row = {
            "tenant": tenant, "entitlement": ent,
            "user_count": db.session.scalar(select(func.count(User.id)).where(User.tenant_id == tenant.id)) or 0,
            "branch_count": db.session.scalar(select(func.count(Branch.id)).where(Branch.tenant_id == tenant.id)) or 0,
        }
        rows.append(row)
    return {
        "tenants": rows, "counts": counts,
        "trial_days": get_trial_days(),
        "recent_orders": db.session.scalars(
            select(BillingOrder).order_by(BillingOrder.created_at.desc(), BillingOrder.id.desc()).limit(10)
        ).all(),
        "recent_audit": db.session.scalars(
            select(AuditEvent).where(AuditEvent.event_type.in_((
                "trial.extended", "platform.trial_days_updated", "platform.plan_updated",
                "platform.admin_created", "billing.payment_captured",
            ))).order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc()).limit(15)
        ).all(),
    }
