"""Commercial 1.0 tests: trials, entitlements, billing, webhooks, platform console, business types."""
import hashlib
import hmac
import json
import re
from datetime import datetime, timedelta

import pytest
from sqlalchemy import func, select

from app.extensions import db
from app.models import (
    AuditEvent, BillingOrder, BillingWebhookEvent, Branch, BusinessSettings,
    Plan, PlatformAdmin, PlatformSetting, Tenant, TenantNotification, User, utcnow,
)
from app.security import reset_rate_limits
from app.services import billing, business_types, commercial, team, tenancy
from app.services.errors import ConflictError, ForbiddenError, ValidationError

PASSWORD = "Commercial-Test-42!"
ADMIN_PASSWORD = "Platform-Admin-77!"


def _signup(client, username="commercial1", business_name="Commercial Works", business_type=None,
            password=PASSWORD):
    data = {
        "business_name": business_name, "display_name": f"{username} Owner",
        "username": username, "state_code": "27", "password": password,
        "confirm_password": password,
    }
    if business_type is not None:
        data["business_type"] = business_type
    return client.post("/auth/signup", data=data)


def _tenant_for(app, username):
    with app.app_context():
        user = db.session.scalar(select(User).where(User.username == username))
        assert user is not None
        tenant = db.session.get(Tenant, user.tenant_id)
        return tenant.id, tenant.business_type


def _set_tenant(app, username, **values):
    with app.app_context():
        user = db.session.scalar(select(User).where(User.username == username))
        tenant = db.session.get(Tenant, user.tenant_id)
        for key, value in values.items():
            setattr(tenant, key, value)
        db.session.commit()


def _expire_trial(app, username):
    _set_tenant(app, username, trial_ends_at=utcnow() - timedelta(days=1), plan_code=None,
                plan_started_at=None, plan_expires_at=None)


def _activate_plan(app, username, plan_code="starter", expires_in_days=30):
    now = utcnow()
    _set_tenant(app, username, plan_code=plan_code, plan_started_at=now,
                plan_expires_at=now + timedelta(days=expires_in_days),
                trial_ends_at=now - timedelta(days=1))


def _admin(app, username="opsadmin"):
    with app.app_context():
        found = db.session.scalar(select(PlatformAdmin).where(PlatformAdmin.username == username))
        if found is not None:
            return found.id
        admin = commercial.create_platform_admin(username, ADMIN_PASSWORD, "Ops Admin")
        return admin.id


def _admin_client(app, username="opsadmin", password=ADMIN_PASSWORD):
    client = app.test_client()
    res = client.post("/platform/login", data={"username": username, "password": password})
    assert res.status_code == 303, res.get_data(as_text=True)
    return client


def _login(app, username="commercial1", password=PASSWORD):
    client = app.test_client()
    res = client.post("/auth/login", data={"username": username, "password": password})
    assert res.status_code in (302, 303)
    return client


def _strict_csp(response):
    csp = response.headers["Content-Security-Policy"]
    assert "script-src 'self'" in csp and "style-src 'self'" in csp
    assert "unsafe-inline" not in csp and "unsafe-eval" not in csp


# --------------------------------------------------------------------------- Trials

def test_signup_starts_one_60_day_trial_and_never_resets(app, client):
    before = utcnow()
    res = _signup(client)
    assert res.status_code == 303
    assert res.headers["Location"].endswith("/shop/onboarding")
    tenant_id, business_type = _tenant_for(app, "commercial1")
    assert business_type == "general"
    with app.app_context():
        tenant = db.session.get(Tenant, tenant_id)
        assert tenant.is_grandfathered is False
        assert tenant.trial_started_at is not None and tenant.trial_ends_at is not None
        assert abs((tenant.trial_ends_at - tenant.trial_started_at) - timedelta(days=60)) < timedelta(seconds=5)
        assert tenant.trial_started_at >= before - timedelta(seconds=5)
        first_start, first_end = tenant.trial_started_at, tenant.trial_ends_at
        ent = commercial.effective_entitlements(tenant)
        assert ent.status == "trial" and ent.is_trial and not ent.is_expired
        assert ent.features == frozenset(commercial.FEATURE_KEYS)
        assert ent.limits == {"max_users": 10, "max_branches": 3}
        assert ent.days_left in (59, 60)
        audit = db.session.scalar(select(AuditEvent).where(
            AuditEvent.event_type == "workspace.created", AuditEvent.tenant_id == tenant_id,
        ))
        assert audit is not None and "trial_ends_at" in audit.details_json
    # Re-login and adding a new user never resets the trial.
    client.post("/auth/logout")
    again = _login(app)
    assert again.get("/").status_code == 200
    with app.app_context():
        tenant = db.session.get(Tenant, tenant_id)
        assert (tenant.trial_started_at, tenant.trial_ends_at) == (first_start, first_end)
    # New employee login also does not move trial timestamps.
    with app.app_context():
        token = tenancy.set_context(tenant_id, 1)
        try:
            actor = db.session.scalar(select(User).where(User.username == "commercial1"))
            employee = team.create_employee({
                "username": "comm_emp", "display_name": "Employee", "role": "cashier",
                "branch_id": "", "password": PASSWORD,
            }, actor)
            assert employee.tenant_id == tenant_id
        finally:
            tenancy.restore_context(token)
    emp_client = _login(app, "comm_emp")
    assert emp_client.get("/").status_code == 200
    with app.app_context():
        tenant = db.session.get(Tenant, tenant_id)
        assert (tenant.trial_started_at, tenant.trial_ends_at) == (first_start, first_end)


def test_signup_rejects_unknown_business_type(app, client):
    res = _signup(client, business_type="not-a-real-type")
    assert res.status_code == 422
    assert "Choose a valid business type" in res.get_data(as_text=True)
    with app.app_context():
        assert db.session.scalar(select(func.count(User.id)).where(User.username == "commercial1")) == 0


def test_configurable_trial_days_apply_only_to_new_workspaces(app, client):
    _admin(app)
    admin_client = _admin_client(app)
    res = admin_client.post("/platform/settings/trial-days", data={"trial_days": "12"})
    assert res.status_code == 303
    _signup(client, username="trial12")
    with app.app_context():
        tenant = db.session.scalar(select(Tenant).join(User, User.tenant_id == Tenant.id).where(User.username == "trial12"))
        assert abs((tenant.trial_ends_at - tenant.trial_started_at) - timedelta(days=12)) < timedelta(seconds=5)
        assert commercial.get_trial_days() == 12
    # Out-of-range values are rejected server-side and never saved.
    bad = admin_client.post("/platform/settings/trial-days", data={"trial_days": "61"})
    assert bad.status_code == 303
    with app.app_context():
        assert commercial.get_trial_days() == 12
        row = db.session.scalar(select(PlatformSetting).where(PlatformSetting.key == "trial_days"))
        assert row.value == "12"


def test_migration_grandfather_rule_keeps_existing_workspaces_active(app, owner, client):
    with app.app_context():
        tenant = db.session.get(Tenant, 1)
        tenant.is_grandfathered = True
        db.session.commit()
        ent = commercial.effective_entitlements(tenant)
        assert ent.status == "legacy" and ent.is_legacy and not ent.is_expired
        assert ent.features == frozenset(commercial.FEATURE_KEYS)
        assert ent.limits == {"max_users": None, "max_branches": None}
    client.post("/auth/login", data={"username": "owner", "password": "Test-only-Owner42!"})
    for path in ("/", "/gst", "/returns", "/tally", "/insights", "/shop/studio", "/billing"):
        assert client.get(path).status_code == 200, path
    # Default tenant with no trial timestamps is also legacy even before the flag is set.
    with app.app_context():
        tenant = db.session.get(Tenant, 1)
        tenant.is_grandfathered = False
        db.session.commit()
        assert commercial.effective_entitlements(tenant).status == "legacy"
        admin = commercial.create_platform_admin("opsadmin", ADMIN_PASSWORD, "Ops")
        db.session.commit()
        with pytest.raises(ConflictError):
            commercial.extend_trial(tenant.id, 5, "legacy does not need extension", admin)


# --------------------------------------------------------------------------- Expiry & feature gates

def test_trial_expiry_blocks_writes_and_paid_features_but_preserves_data_exports_and_login(app, client):
    _signup(client)
    _expire_trial(app, "commercial1")
    with app.app_context():
        ent = commercial.effective_entitlements(_tenant_for(app, "commercial1")[0])
        assert ent.status == "expired" and ent.is_expired
        assert ent.features == frozenset() and ent.limits == {"max_users": 0, "max_branches": 0}
    # Login, read-only records, exports, billing and settings remain available.
    client.post("/auth/logout")
    client = _login(app)
    for path in ("/", "/products", "/sales", "/reports", "/reports/export/summary",
                 "/gst/export/hsn.csv", "/billing", "/billing/export/orders.csv", "/settings"):
        res = client.get(path)
        assert res.status_code == 200, (path, res.status_code)
    # New business writes and paid features are blocked with upgrade options.
    for path in ("/products/new", "/sales/new", "/purchases/new", "/expenses/new",
                 "/gst", "/returns", "/tally", "/insights", "/shop/studio", "/assistant/voice-settings"):
        res = client.get(path)
        assert res.status_code == 402, (path, res.status_code)
        body = res.get_data(as_text=True)
        assert "Choose a plan" in body or "View plans" in body or "Upgrade" in body
    for path, data in (
        ("/products/new", {"name": "Blocked", "sku": "BLOCK-1"}),
        ("/sales/new", {}),
        ("/purchases/new", {}),
        ("/expenses/new", {}),
        ("/payments/config", {"provider": "cash"}),
    ):
        res = client.post(path, data=data)
        assert res.status_code == 402, (path, res.status_code)
    status_res = client.get("/assistant/status")
    assert status_res.status_code == 402
    payload = status_res.get_json()
    assert payload["ok"] is False and payload["code"] == "trial_expired"
    # No product was created by the blocked POST.
    with app.app_context():
        from app.models import Product
        assert db.session.scalar(select(func.count(Product.id)).where(Product.name == "Blocked")) == 0
    # Customer-payment webhook remains reachable (provider callbacks are not blocked).
    assert client.post("/webhooks/razorpay", data=b"{}").status_code in (400, 401, 404, 503)


def test_plan_feature_entitlements_and_locked_upgrade_pages(app, client):
    _signup(client)
    _activate_plan(app, "commercial1", "starter")
    for path in ("/", "/products", "/sales", "/reports", "/shop/studio"):
        assert client.get(path).status_code == 200, path
    for path in ("/gst", "/returns", "/tally", "/insights", "/assistant/voice-settings"):
        res = client.get(path)
        assert res.status_code == 403, (path, res.status_code)
        body = res.get_data(as_text=True)
        assert "not in your plan" in body or "not included" in body
        assert "Starter" in body
    locked = client.get("/gst")
    assert "Professional" in locked.get_data(as_text=True)
    assert "Business" in locked.get_data(as_text=True)
    assistant = client.get("/assistant/status")
    assert assistant.status_code == 403
    assert assistant.get_json()["code"] == "feature_locked"
    # Window-shop read exports remain available only when the feature is included.
    assert client.get("/gst/export/hsn.csv").status_code == 403
    # Professional adds GST, returns, insights and assistant, but not Tally.
    _activate_plan(app, "commercial1", "professional")
    for path in ("/gst", "/returns", "/insights", "/assistant/status"):
        assert client.get(path).status_code == 200, path
    assert client.get("/tally").status_code == 403
    assert client.post("/tally/export", data={}).status_code == 403
    # Business includes Tally.
    _activate_plan(app, "commercial1", "business")
    assert client.get("/tally").status_code == 200
    assert client.get("/assistant/status").status_code == 200


def test_trial_milestone_notifications_dedupe_mark_read_and_tenant_isolation(app, client):
    _signup(client, username="notif_a")
    with app.app_context():
        tenant = db.session.scalar(select(Tenant).join(User, User.tenant_id == Tenant.id).where(User.username == "notif_a"))
        fixed = utcnow().replace(microsecond=0)
        tenant.trial_ends_at = fixed + timedelta(days=30)
        db.session.commit()
        assert commercial.sync_trial_notifications(tenant, now=fixed) == 1
        assert commercial.sync_trial_notifications(tenant, now=fixed) == 0
        tenant.trial_ends_at = fixed + timedelta(days=15)
        db.session.commit()
        assert commercial.sync_trial_notifications(tenant, now=fixed) == 1
        tenant.trial_ends_at = fixed + timedelta(days=7)
        db.session.commit()
        assert commercial.sync_trial_notifications(tenant, now=fixed) == 1
        tenant.trial_ends_at = fixed + timedelta(days=1)
        db.session.commit()
        assert commercial.sync_trial_notifications(tenant, now=fixed) == 3
        keys = {row.dedupe_key for row in db.session.scalars(select(TenantNotification).where(TenantNotification.tenant_id == tenant.id))}
        assert keys == {"trial_30", "trial_15", "trial_7", "trial_3", "trial_2", "trial_1"}
        tenant.trial_ends_at = fixed - timedelta(hours=1)
        db.session.commit()
        assert commercial.sync_trial_notifications(tenant, now=fixed) == 1
        assert commercial.unread_notification_count(tenant.id) == 7
    # The workspace page shows notifications and marking read works.
    page = client.get("/")
    assert page.status_code == 200 and "Notifications" in page.get_data(as_text=True)
    with app.app_context():
        tenant = db.session.scalar(select(Tenant).join(User, User.tenant_id == Tenant.id).where(User.username == "notif_a"))
        first = db.session.scalars(select(TenantNotification).where(TenantNotification.tenant_id == tenant.id)).first()
        first_id = first.id
    res = client.post(f"/billing/notifications/{first_id}/read")
    assert res.status_code == 303
    with app.app_context():
        assert db.session.get(TenantNotification, first_id).read_at is not None
    # Another tenant cannot mark this tenant's notification read.
    with app.app_context():
        second_notif = db.session.scalars(select(TenantNotification).where(
            TenantNotification.tenant_id == tenant.id, TenantNotification.read_at.is_(None))).first()
        second_id = second_notif.id
    other = app.test_client()
    _signup(other, username="notif_b")
    cross = other.post(f"/billing/notifications/{second_id}/read")
    assert cross.status_code in (303, 404)
    with app.app_context():
        assert db.session.get(TenantNotification, second_id).read_at is None
    other.post("/billing/notifications/read-all")
    with app.app_context():
        assert db.session.get(TenantNotification, second_id).read_at is None
    res = client.post("/billing/notifications/read-all")
    assert res.status_code == 303
    with app.app_context():
        assert commercial.unread_notification_count(tenant.id) == 0
        assert commercial.unread_notification_count(_tenant_for(app, "notif_b")[0]) >= 0


def test_team_and_branch_limits_follow_entitlements(app, client):
    _signup(client)
    tenant_id, _ = _tenant_for(app, "commercial1")
    with app.app_context():
        token = tenancy.set_context(tenant_id, 1)
        try:
            actor = db.session.scalar(select(User).where(User.username == "commercial1"))
            for index in range(9):
                actor = db.session.scalar(select(User).where(User.username == "commercial1"))
                team.create_employee({
                    "username": f"staff_{index}", "display_name": f"Staff {index}", "role": "cashier",
                    "branch_id": "", "password": PASSWORD,
                }, actor)
            actor = db.session.scalar(select(User).where(User.username == "commercial1"))
            with pytest.raises(ForbiddenError):
                team.create_employee({
                    "username": "staff_over", "display_name": "Over", "role": "cashier",
                    "branch_id": "", "password": PASSWORD,
                }, actor)
            for code in ("BR2", "BR3"):
                actor = db.session.scalar(select(User).where(User.username == "commercial1"))
                team.create_branch({"name": f"Branch {code}", "code": code, "state_code": "27"}, actor)
            actor = db.session.scalar(select(User).where(User.username == "commercial1"))
            with pytest.raises(ForbiddenError):
                team.create_branch({"name": "Branch BR4", "code": "BR4", "state_code": "27"}, actor)
        finally:
            tenancy.restore_context(token)
    # Starter plan limits: 3 users and 1 branch; existing over-limit data stays intact.
    _activate_plan(app, "commercial1", "starter")
    with app.app_context():
        token = tenancy.set_context(tenant_id, 1)
        try:
            with pytest.raises(ForbiddenError):
                commercial.assert_can_add_user(tenant_id)
            with pytest.raises(ForbiddenError):
                commercial.assert_can_add_branch(tenant_id)
            ent = commercial.effective_entitlements(tenant_id)
            assert ent.limits == {"max_users": 3, "max_branches": 1}
            assert db.session.scalar(select(func.count(User.id)).where(User.tenant_id == tenant_id)) == 10
        finally:
            tenancy.restore_context(token)
    # Expired workspaces cannot add users/branches at all.
    _expire_trial(app, "commercial1")
    with app.app_context():
        with pytest.raises(ForbiddenError):
            commercial.assert_can_add_user(tenant_id)
        with pytest.raises(ForbiddenError):
            commercial.assert_can_add_branch(tenant_id)


# --------------------------------------------------------------------------- Platform admin

def test_platform_console_auth_is_separate_csrf_protected_and_does_not_authenticate_workspace(app, client):
    _signup(client)
    tenant_id, _ = _tenant_for(app, "commercial1")
    # Tenant owner cannot open the platform console.
    res = client.get("/platform")
    assert res.status_code == 302 and "/platform/login" in res.headers["Location"]
    # No platform admin exists yet: login fails safely.
    bad = app.test_client().post("/platform/login", data={"username": "nobody", "password": "wrong-password-123"})
    assert bad.status_code == 401 and "Invalid platform username or password" in bad.get_data(as_text=True)
    _admin(app)
    admin_client = _admin_client(app)
    dash = admin_client.get("/platform")
    assert dash.status_code == 200
    body = dash.get_data(as_text=True)
    assert "Platform console" in body and "Commercial Works" in body and "Trial days" in body
    # Platform session is not a workspace user session.
    redirect = admin_client.get("/billing")
    assert redirect.status_code == 302 and "/auth/login" in redirect.headers["Location"]
    # Tenant session is still not a platform session.
    assert client.get("/platform/tenants").status_code in (302, 404)
    # Brute-force protection returns 429 after the configured limit.
    reset_rate_limits()
    attacker = app.test_client()
    statuses = [attacker.post("/platform/login", data={"username": "opsadmin", "password": "wrong-password-123"}).status_code
                for _ in range(6)]
    assert 429 in statuses


def test_platform_csrf_is_enforced_when_enabled(app_factory):
    app = app_factory(WTF_CSRF_ENABLED=True)
    client = app.test_client()
    page = client.get("/platform/login")
    assert page.status_code == 200
    assert client.post("/platform/login", data={"username": "a", "password": "b"}).status_code == 400
    token = re.search(r'name="csrf_token" value="([^"]+)"', page.get_data(as_text=True)).group(1)
    _admin(app)
    res = client.post("/platform/login", data={"username": "opsadmin", "password": ADMIN_PASSWORD, "csrf_token": token})
    assert res.status_code == 303
    dash = client.get("/platform")
    assert dash.status_code == 200
    assert client.post("/platform/settings/trial-days", data={"trial_days": "30"}).status_code == 400
    token = re.search(r'name="csrf_token" value="([^"]+)"', dash.get_data(as_text=True)).group(1)
    res = client.post("/platform/settings/trial-days", data={"trial_days": "30", "csrf_token": token})
    assert res.status_code == 303


def test_platform_trial_extension_is_bounded_audited_and_tenant_cannot_call_it(app, client):
    _signup(client)
    tenant_id, _ = _tenant_for(app, "commercial1")
    _admin(app)
    admin_client = _admin_client(app)
    # Tenant owner cannot extend its own trial through the platform endpoint.
    assert client.post(f"/platform/tenants/{tenant_id}/extend", data={"days": "10", "reason": "self extend"}).status_code == 302
    with app.app_context():
        before = db.session.get(Tenant, tenant_id).trial_ends_at
        assert before is not None
    # Reason is required.
    res = admin_client.post(f"/platform/tenants/{tenant_id}/extend", data={"days": "10", "reason": " "})
    assert res.status_code == 303
    with app.app_context():
        tenant = db.session.get(Tenant, tenant_id)
        assert tenant.trial_ends_at == before and tenant.trial_extended_days == 0
    # Valid extension moves trial end, records notification and an audited reason/admin.
    res = admin_client.post(f"/platform/tenants/{tenant_id}/extend", data={"days": "10", "reason": "Customer requested evaluation"})
    assert res.status_code == 303
    with app.app_context():
        tenant = db.session.get(Tenant, tenant_id)
        assert tenant.trial_extended_days == 10
        assert tenant.trial_ends_at - before >= timedelta(days=10, seconds=-5)
        event = db.session.scalar(select(AuditEvent).where(
            AuditEvent.event_type == "trial.extended", AuditEvent.tenant_id == tenant_id,
        ))
        assert event is not None and "Customer requested evaluation" in event.details_json
        assert '"days": 10' in event.details_json and '"admin": "opsadmin"' in event.details_json
        notif = db.session.scalar(select(TenantNotification).where(
            TenantNotification.tenant_id == tenant_id, TenantNotification.kind == "trial",
            TenantNotification.title.like("Your free trial was extended%"),
        ))
        assert notif is not None
    # Extension budget caps at 60 days total and each request at 1..60.
    res = admin_client.post(f"/platform/tenants/{tenant_id}/extend", data={"days": "60", "reason": "Too much"})
    assert res.status_code == 303
    with app.app_context():
        assert db.session.get(Tenant, tenant_id).trial_extended_days == 10
    res = admin_client.post(f"/platform/tenants/{tenant_id}/extend", data={"days": "50", "reason": "Approved final extension"})
    assert res.status_code == 303
    with app.app_context():
        tenant = db.session.get(Tenant, tenant_id)
        assert tenant.trial_extended_days == 60
    res = admin_client.post(f"/platform/tenants/{tenant_id}/extend", data={"days": "1", "reason": "One more day"})
    assert res.status_code == 303
    with app.app_context():
        assert db.session.get(Tenant, tenant_id).trial_extended_days == 60


def test_platform_extension_rejected_for_paid_and_grandfathered_tenants(app, client, owner):
    _signup(client)
    tenant_id, _ = _tenant_for(app, "commercial1")
    _activate_plan(app, "commercial1", "starter")
    _admin(app)
    admin_client = _admin_client(app)
    with app.app_context():
        admin = db.session.scalar(select(PlatformAdmin).where(PlatformAdmin.username == "opsadmin"))
        with pytest.raises(ConflictError):
            commercial.extend_trial(tenant_id, 5, "paid plan active", admin)
        with pytest.raises(ConflictError):
            commercial.extend_trial(1, 5, "legacy active", admin)
        with pytest.raises(ValidationError):
            commercial.extend_trial(tenant_id, 0, "zero days", admin)
        with pytest.raises(ValidationError):
            commercial.extend_trial(tenant_id, 61, "too many days", admin)
    res = admin_client.post(f"/platform/tenants/{tenant_id}/extend", data={"days": "5", "reason": "paid plan"})
    assert res.status_code == 303
    with app.app_context():
        assert db.session.get(Tenant, tenant_id).trial_extended_days == 0


def test_platform_plan_configuration_changes_entitlements_and_is_audited(app, client):
    _signup(client)
    _activate_plan(app, "commercial1", "starter")
    _admin(app)
    admin_client = _admin_client(app)
    assert client.get("/gst").status_code == 403
    # Invalid configuration without core is rejected.
    res = admin_client.post("/platform/plans/starter", data={"features": ["reports"], "max_users": "5", "max_branches": "2"})
    assert res.status_code == 303
    with app.app_context():
        plan = commercial.get_plan("starter")
        assert plan["features"] == ["core", "reports", "exports", "shop"]
        assert plan["limits"] == {"max_users": 3, "max_branches": 1}
    res = admin_client.post("/platform/plans/starter", data={
        "features": ["core", "reports", "gst"], "max_users": "5", "max_branches": "2",
    })
    assert res.status_code == 303
    with app.app_context():
        plan = commercial.get_plan("starter")
        assert plan["features"] == ["core", "reports", "gst"]
        assert plan["limits"] == {"max_users": 5, "max_branches": 2}
        assert db.session.scalar(select(Plan).where(Plan.code == "starter")) is not None
        event = db.session.scalar(select(AuditEvent).where(AuditEvent.event_type == "platform.plan_updated").order_by(AuditEvent.id.desc()))
        assert event is not None and "opsadmin" in event.details_json
        tenant = db.session.scalar(select(Tenant).join(User, User.tenant_id == Tenant.id).where(User.username == "commercial1"))
        ent = commercial.effective_entitlements(tenant)
        assert "gst" in ent.features and "shop" not in ent.features
        assert ent.limits == {"max_users": 5, "max_branches": 2}
    # Route gate now reflects the saved configuration.
    assert client.get("/gst").status_code == 200
    assert client.get("/shop/studio").status_code == 403
    # Blank limit means unlimited.
    res = admin_client.post("/platform/plans/starter", data={
        "features": ["core", "reports"], "max_users": "", "max_branches": "",
    })
    assert res.status_code == 303
    with app.app_context():
        plan = commercial.get_plan("starter")
        assert plan["limits"] == {"max_users": None, "max_branches": None}


# --------------------------------------------------------------------------- Billing / Razorpay

BILLING_CONFIG = {
    "BILLING_RAZORPAY_KEY_ID": "rzp_test_billing_key",
    "BILLING_RAZORPAY_KEY_SECRET": "billing-secret-value",
    "BILLING_RAZORPAY_WEBHOOK_SECRET": "billing-webhook-secret",
}


def _billing_app(app_factory):
    return app_factory(**BILLING_CONFIG, WTF_CSRF_ENABLED=False)


def _login_tenant(app_factory):
    app = _billing_app(app_factory)
    client = app.test_client()
    assert _signup(client).status_code == 303
    return app, client


def _checkout_sig(secret, order_id, payment_id):
    return hmac.new(secret.encode(), f"{order_id}|{payment_id}".encode(), hashlib.sha256).hexdigest()


def test_billing_page_not_configured_and_order_creation_validation(app, client, monkeypatch):
    _signup(client)
    page = client.get("/billing")
    assert page.status_code == 200
    body = page.get_data(as_text=True)
    assert "Starter" in body and "Professional" in body and "Business" in body
    assert "₹199" in body and "₹399" in body and "₹799" in body
    assert "not configured" in body
    with app.app_context():
        token = tenancy.set_context(_tenant_for(app, "commercial1")[0], 1)
        try:
            actor = db.session.scalar(select(User).where(User.username == "commercial1"))
            with pytest.raises(billing.BillingNotConfigured):
                billing.create_order(actor.tenant_id, "starter", actor)
        finally:
            tenancy.restore_context(token)
    # Bad plan and non-owner attempts are rejected.
    _admin(app)
    res = client.post("/billing/checkout", data={"plan_code": "platinum"})
    assert res.status_code == 303
    app.config.update(BILLING_CONFIG)
    calls = []

    def fake_provider(method, path, payload=None):
        calls.append((method, path, payload))
        amount = payload["amount"] if payload else 39900
        return {"id": "order_TEST_1", "amount": amount, "currency": "INR", "status": "created"}

    monkeypatch.setattr(billing, "_provider_request", fake_provider)
    with app.app_context():
        actor = db.session.scalar(select(User).where(User.username == "commercial1"))
        employee = team.create_employee({
            "username": "billing_emp", "display_name": "Billing Emp", "role": "cashier",
            "branch_id": "", "password": PASSWORD,
        }, actor)
    emp_client = _login(app, "billing_emp")
    emp_res = emp_client.post("/billing/checkout", data={"plan_code": "starter"})
    assert emp_res.status_code == 303  # no order created for non-owner
    assert not calls
    # Owner creates a pending order; duplicate same-plan click reuses it.
    res = client.post("/billing/checkout", data={"plan_code": "professional"})
    assert res.status_code == 303 and "/billing/checkout/" in res.headers["Location"]
    order_location = res.headers["Location"]
    res2 = client.post("/billing/checkout", data={"plan_code": "professional"})
    assert res2.status_code == 303 and res2.headers["Location"] == order_location
    assert len(calls) == 1 and calls[0][1] == "orders"
    assert calls[0][2]["amount"] == 39900 and calls[0][2]["currency"] == "INR"
    with app.app_context():
        assert db.session.scalar(select(func.count(BillingOrder.id))) == 1
        order = db.session.scalar(select(BillingOrder))
        assert order.status == "created" and order.provider_order_id == "order_TEST_1"
        assert order.amount_paise == 39900 and order.plan_code == "professional"
    # Different plan while pending is rejected with a conflict message.
    res3 = client.post("/billing/checkout", data={"plan_code": "starter"})
    assert res3.status_code == 303 and res3.headers["Location"].endswith("/billing#plans")
    assert len(calls) == 1
    # Provider response mismatch never creates an order.
    with app.app_context():
        actor = db.session.scalar(select(User).where(User.username == "commercial1"))
        token = tenancy.set_context(_tenant_for(app, "commercial1")[0], 1)
        try:
            order = db.session.scalar(select(BillingOrder))
            billing.cancel_order(order.id, actor)
        finally:
            tenancy.restore_context(token)

    def bad_provider(method, path, payload=None):
        return {"id": "order_BAD", "amount": 1, "currency": "INR"}

    monkeypatch.setattr(billing, "_provider_request", bad_provider)
    res = client.post("/billing/checkout", data={"plan_code": "starter"})
    assert res.status_code == 303
    with app.app_context():
        assert db.session.scalar(select(func.count(BillingOrder.id)).where(BillingOrder.status == "created")) == 0
        assert db.session.scalar(select(func.count(BillingOrder.id))) == 1


def test_billing_checkout_verification_activates_only_after_signature_and_provider_check(app_factory, monkeypatch):
    app, client = _login_tenant(app_factory)
    tenant_id, _ = _tenant_for(app, "commercial1")
    state = {"payments": {}}

    def fake_provider(method, path, payload=None):
        if method == "POST" and path == "orders":
            return {"id": f"order_TEST_{len(state['payments']) + 1}", "amount": payload["amount"], "currency": "INR", "status": "created"}
        if method == "GET" and path.startswith("payments/"):
            payment_id = path.split("/", 1)[1]
            return state["payments"].get(payment_id, {})
        raise AssertionError((method, path))

    monkeypatch.setattr(billing, "_provider_request", fake_provider)
    res = client.post("/billing/checkout", data={"plan_code": "starter"})
    assert res.status_code == 303
    with app.app_context():
        order = db.session.scalar(select(BillingOrder))
        order_id, provider_order_id = order.id, order.provider_order_id
    page = client.get(f"/billing/checkout/{order_id}")
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert provider_order_id in html and "Razorpay signature" in html and 'name="razorpay_signature"' in html
    # Wrong signature is rejected and never activates.
    res = client.post(f"/billing/checkout/{order_id}", data={
        "razorpay_order_id": provider_order_id, "razorpay_payment_id": "pay_TEST_1",
        "razorpay_signature": "0" * 64,
    })
    assert res.status_code == 422
    state["payments"]["pay_TEST_1"] = {
        "id": "pay_TEST_1", "order_id": provider_order_id, "amount": 19900, "currency": "INR", "status": "captured",
    }
    with app.app_context():
        assert db.session.get(BillingOrder, order_id).status == "created"
        assert commercial.effective_entitlements(tenant_id).is_trial
    # Right signature but wrong amount is rejected.
    sig = _checkout_sig(BILLING_CONFIG["BILLING_RAZORPAY_KEY_SECRET"], provider_order_id, "pay_TEST_1")
    state["payments"]["pay_TEST_1"]["amount"] = 1
    res = client.post(f"/billing/checkout/{order_id}", data={
        "razorpay_order_id": provider_order_id, "razorpay_payment_id": "pay_TEST_1", "razorpay_signature": sig,
    })
    assert res.status_code == 409
    # Uncaptured payment is rejected.
    state["payments"]["pay_TEST_1"]["amount"] = 19900
    state["payments"]["pay_TEST_1"]["status"] = "authorized"
    res = client.post(f"/billing/checkout/{order_id}", data={
        "razorpay_order_id": provider_order_id, "razorpay_payment_id": "pay_TEST_1", "razorpay_signature": sig,
    })
    assert res.status_code == 409
    # Valid captured payment activates the plan for 30 days, once.
    state["payments"]["pay_TEST_1"]["status"] = "captured"
    res = client.post(f"/billing/checkout/{order_id}", data={
        "razorpay_order_id": provider_order_id, "razorpay_payment_id": "pay_TEST_1", "razorpay_signature": sig,
    })
    assert res.status_code == 303 and res.headers["Location"].endswith("/billing")
    with app.app_context():
        order = db.session.get(BillingOrder, order_id)
        assert order.status == "paid" and order.provider_payment_id == "pay_TEST_1"
        assert order.period_end - order.period_start == timedelta(days=30)
        tenant = db.session.get(Tenant, tenant_id)
        assert tenant.plan_code == "starter"
        assert abs((tenant.plan_expires_at - utcnow()) - timedelta(days=30)) < timedelta(seconds=10)
        ent = commercial.effective_entitlements(tenant)
        assert ent.status == "active" and ent.plan_code == "starter"
        assert ent.features == frozenset(["core", "reports", "exports", "shop"])
        assert db.session.scalar(select(func.count(TenantNotification.id)).where(
            TenantNotification.tenant_id == tenant_id, TenantNotification.kind == "billing")) == 1
        event = db.session.scalar(select(AuditEvent).where(
            AuditEvent.event_type == "billing.payment_captured", AuditEvent.tenant_id == tenant_id))
        assert event is not None and "pay_TEST_1" in event.details_json
    # Repeating the verification is idempotent, no second period granted.
    res = client.post(f"/billing/checkout/{order_id}", data={
        "razorpay_order_id": provider_order_id, "razorpay_payment_id": "pay_TEST_1", "razorpay_signature": sig,
    })
    assert res.status_code == 303
    with app.app_context():
        tenant = db.session.get(Tenant, tenant_id)
        assert abs((tenant.plan_expires_at - utcnow()) - timedelta(days=30)) < timedelta(seconds=10)
        assert db.session.scalar(select(func.count(BillingOrder.id)).where(BillingOrder.status == "paid")) == 1
    # Other workspaces cannot view this order.
    other = app.test_client()
    _signup(other, username="othershop", business_name="Other Shop")
    assert other.get(f"/billing/checkout/{order_id}").status_code == 404
    assert other.post(f"/billing/orders/{order_id}/cancel").status_code == 303
    with app.app_context():
        assert db.session.get(BillingOrder, order_id).status == "paid"


def test_billing_webhooks_signature_idempotency_failure_and_duplicate_payment(app_factory, monkeypatch):
    app, client = _login_tenant(app_factory)
    tenant_id, _ = _tenant_for(app, "commercial1")
    counter = {"n": 0}

    def fake_provider(method, path, payload=None):
        if method == "POST" and path == "orders":
            counter["n"] += 1
            return {"id": f"order_WH_{counter['n']}", "amount": payload["amount"], "currency": "INR", "status": "created"}
        raise AssertionError((method, path))

    monkeypatch.setattr(billing, "_provider_request", fake_provider)
    client.post("/billing/checkout", data={"plan_code": "starter"})
    with app.app_context():
        order = db.session.scalar(select(BillingOrder))
        provider_order_id = order.provider_order_id

    def signed(event_type, entity, event_id=None, secret=BILLING_CONFIG["BILLING_RAZORPAY_WEBHOOK_SECRET"]):
        payload = {"event": event_type, "payload": {"payment": {"entity": entity}}}
        body = json.dumps(payload).encode()
        sig = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        headers = {"X-Razorpay-Signature": sig, "Content-Type": "application/json"}
        if event_id:
            headers["X-Razorpay-Event-Id"] = event_id
        return client.post("/billing/webhooks/razorpay", data=body, headers=headers)

    good_entity = {
        "id": "pay_WH_1", "order_id": provider_order_id, "amount": 19900, "currency": "INR", "status": "captured",
    }
    # Invalid signature and unconfigured secret are rejected.
    bad = signed("payment.captured", good_entity, "evt_bad", secret="wrong-secret")
    assert bad.status_code == 401 and bad.get_json()["status"] == "invalid_signature"
    saved_secret = app.config.pop("BILLING_RAZORPAY_WEBHOOK_SECRET")
    assert signed("payment.captured", good_entity, "evt_nosecret").status_code == 503
    app.config["BILLING_RAZORPAY_WEBHOOK_SECRET"] = saved_secret
    # Amount mismatch is not captured.
    mismatch = dict(good_entity, amount=1)
    res = signed("payment.captured", mismatch, "evt_mismatch")
    assert res.status_code == 200 and res.get_json()["status"] == "amount_mismatch"
    with app.app_context():
        assert db.session.get(BillingOrder, order.id).status == "created"
    # Valid capture activates once; duplicate delivery is idempotent.
    res = signed("payment.captured", good_entity, "evt_capture_1")
    assert res.status_code == 200 and res.get_json()["status"] == "activated"
    res = signed("payment.captured", good_entity, "evt_capture_1")
    assert res.status_code == 200 and res.get_json()["status"] == "duplicate"
    res = signed("payment.captured", good_entity, "evt_capture_2")
    assert res.status_code == 200 and res.get_json()["status"] == "already_paid"
    with app.app_context():
        assert db.session.scalar(select(func.count(BillingWebhookEvent.id))) == 3
        order = db.session.get(BillingOrder, order.id)
        assert order.status == "paid" and order.provider_payment_id == "pay_WH_1"
        tenant = db.session.get(Tenant, tenant_id)
        end_after_first = tenant.plan_expires_at
        ent = commercial.effective_entitlements(tenant)
        assert ent.status == "active" and ent.plan_code == "starter"
    # Unknown order events are ignored.
    unknown = signed("payment.captured", dict(good_entity, order_id="order_UNKNOWN", id="pay_UNKNOWN"), "evt_unknown")
    assert unknown.status_code == 200 and unknown.get_json()["status"] == "ignored_unknown_order"
    # Second order: a duplicate provider payment is rejected and leaves the order unactivated.
    client.post("/billing/checkout", data={"plan_code": "professional"})
    with app.app_context():
        second = db.session.scalar(select(BillingOrder).where(BillingOrder.status == "created"))
        second_provider_id = second.provider_order_id
    dup = signed("payment.captured", dict(good_entity, id="pay_WH_1", order_id=second_provider_id, amount=39900), "evt_dup_payment")
    assert dup.status_code == 200 and dup.get_json()["status"] == "duplicate_payment_rejected"
    with app.app_context():
        assert db.session.get(BillingOrder, second.id).status == "created"
        assert db.session.get(Tenant, tenant_id).plan_code == "starter"
        assert db.session.get(Tenant, tenant_id).plan_expires_at == end_after_first
        audit = db.session.scalar(select(AuditEvent).where(AuditEvent.event_type == "billing.duplicate_payment_rejected"))
        assert audit is not None
    # Payment failure marks the pending order failed without changing the active plan.
    fail = signed("payment.failed", {
        "id": "pay_FAIL_1", "order_id": second_provider_id, "amount": 39900, "currency": "INR",
        "status": "failed", "error_description": "Card declined",
    }, "evt_fail_1")
    assert fail.status_code == 200 and fail.get_json()["status"] == "marked_failed"
    with app.app_context():
        second = db.session.get(BillingOrder, second.id)
        assert second.status == "failed" and "Card declined" in second.failure_reason
        assert db.session.get(Tenant, tenant_id).plan_code == "starter"


def test_legacy_workspace_cannot_be_charged_and_renewal_extends_from_expiry(app_factory, monkeypatch):
    app = _billing_app(app_factory)
    # Legacy default workspace cannot create a billing order.
    with app.app_context():
        owner = User(username="owner", display_name="Owner")
        owner.set_password(PASSWORD)
        db.session.add(owner)
        db.session.commit()
        actor_id = owner.id
        with pytest.raises(ConflictError):
            billing.create_order(1, "starter", owner)
    # Tenant pays for a plan, then renewal within 7 days extends from the current period end.
    client = app.test_client()
    assert _signup(client).status_code == 303
    tenant_id, _ = _tenant_for(app, "commercial1")
    counter = {"n": 0}

    def fake_provider(method, path, payload=None):
        if method == "POST" and path == "orders":
            counter["n"] += 1
            return {"id": f"order_REN_{counter['n']}", "amount": payload["amount"], "currency": "INR", "status": "created"}
        raise AssertionError((method, path))

    monkeypatch.setattr(billing, "_provider_request", fake_provider)
    expiry = utcnow() + timedelta(days=3)
    _set_tenant(app, "commercial1", plan_code="starter", plan_started_at=utcnow() - timedelta(days=27),
                plan_expires_at=expiry, trial_ends_at=utcnow() - timedelta(days=1))
    with app.app_context():
        token = tenancy.set_context(tenant_id, 1)
        try:
            actor = db.session.scalar(select(User).where(User.username == "commercial1"))
            order, created = billing.create_order(tenant_id, "starter", actor)
            assert created and order.plan_code == "starter"
            order_id = order.id
            provider_order_id = order.provider_order_id
            with pytest.raises(ConflictError):
                # A pending order for another plan is not silently replaced.
                billing.create_order(tenant_id, "professional", actor)
        finally:
            tenancy.restore_context(token)
    # Complete the renewal payment via webhook and verify period start is the old expiry.
    body = json.dumps({"event": "payment.captured", "payload": {"payment": {"entity": {
        "id": "pay_REN_1", "order_id": provider_order_id, "amount": 19900, "currency": "INR", "status": "captured",
    }}}}).encode()
    sig = hmac.new(BILLING_CONFIG["BILLING_RAZORPAY_WEBHOOK_SECRET"].encode(), body, hashlib.sha256).hexdigest()
    res = client.post("/billing/webhooks/razorpay", data=body, headers={
        "X-Razorpay-Signature": sig, "X-Razorpay-Event-Id": "evt_ren_1", "Content-Type": "application/json",
    })
    assert res.status_code == 200 and res.get_json()["status"] == "activated"
    with app.app_context():
        renewed = db.session.get(BillingOrder, order_id)
        assert renewed.period_start == expiry
        assert renewed.period_end == expiry + timedelta(days=30)
        tenant = db.session.get(Tenant, tenant_id)
        assert tenant.plan_expires_at == expiry + timedelta(days=30)
    # Renewal outside the 7-day window is refused.
    _set_tenant(app, "commercial1", plan_code="starter", plan_expires_at=utcnow() + timedelta(days=20))
    with app.app_context():
        token = tenancy.set_context(tenant_id, 1)
        try:
            actor = db.session.scalar(select(User).where(User.username == "commercial1"))
            with pytest.raises(ConflictError):
                billing.create_order(tenant_id, "starter", actor)
        finally:
            tenancy.restore_context(token)


def test_order_cancel_and_billing_export_tenant_scoped(app_factory, monkeypatch):
    app = _billing_app(app_factory)
    client = app.test_client()
    assert _signup(client, username="bill_a", business_name="Bill A").status_code == 303

    seq = {"n": 0}

    def fake_provider(method, path, payload=None):
        seq["n"] += 1
        return {"id": f"order_CAN_{seq['n']}", "amount": payload["amount"], "currency": "INR", "status": "created"}

    monkeypatch.setattr(billing, "_provider_request", fake_provider)
    res = client.post("/billing/checkout", data={"plan_code": "starter"})
    with app.app_context():
        order = db.session.scalar(select(BillingOrder))
        order_id = order.id
    # Another workspace cannot cancel or view the order.
    other = app.test_client()
    assert _signup(other, username="bill_b", business_name="Bill B").status_code == 303
    other.post(f"/billing/orders/{order_id}/cancel")
    with app.app_context():
        assert db.session.get(BillingOrder, order_id).status == "created"
    assert other.get(f"/billing/checkout/{order_id}").status_code == 404
    export = other.get("/billing/export/orders.csv")
    assert export.status_code == 200
    assert f"Order ID" in export.get_data(as_text=True)
    assert "\n1," not in export.get_data(as_text=True)
    # Owner cancels, then can choose another plan.
    res = client.post(f"/billing/orders/{order_id}/cancel")
    assert res.status_code == 303
    with app.app_context():
        assert db.session.get(BillingOrder, order_id).status == "cancelled"
        audit = db.session.scalar(select(AuditEvent).where(AuditEvent.event_type == "billing.order_cancelled"))
        assert audit is not None
    res = client.post("/billing/checkout", data={"plan_code": "business"})
    assert res.status_code == 303
    with app.app_context():
        assert db.session.scalar(select(func.count(BillingOrder.id)).where(BillingOrder.status == "created")) == 1
    # CSV export includes the owner's orders.
    export = client.get("/billing/export/orders.csv")
    assert export.status_code == 200
    body = export.get_data(as_text=True)
    assert "cancelled" in body and "created" in body and "Business" in body
    # Non-owner cannot export billing history.
    with app.app_context():
        tenant_id, _ = _tenant_for(app, "bill_a")
        token = tenancy.set_context(tenant_id, 1)
        try:
            actor = db.session.scalar(select(User).where(User.username == "bill_a"))
            team.create_employee({
                "username": "bill_emp", "display_name": "Bill Emp", "role": "cashier",
                "branch_id": "", "password": PASSWORD,
            }, actor)
        finally:
            tenancy.restore_context(token)
    emp = _login(app, "bill_emp")
    assert emp.get("/billing/export/orders.csv").status_code == 403
    assert emp.get("/billing").status_code == 200


# --------------------------------------------------------------------------- Business types, UI, CSP

def test_business_type_catalogue_is_consistent_and_shop_categories_align():
    categories = {item["category"] for item in business_types.choices() if item["category"]}
    from app.models import SHOP_CATEGORIES
    assert set(SHOP_CATEGORIES).issubset(categories)
    for item in business_types.choices():
        assert item["modules"] and set(item["modules"]).issubset(business_types.ALL_MODULES)
        assert item["default_unit"] and item["category"] is None or item["category"] in SHOP_CATEGORIES
        assert len(item["onboarding_focus"]) >= 2
        for step in business_types.onboarding_steps(item["code"], has_shop_module="shop" in item["modules"]):
            assert step["href"].startswith("/")
    for code in ("salon", "services", "wholesale"):
        assert not business_types.module_enabled(code, "shop")
        assert "shop" not in business_types.get(code)["modules"]
    assert business_types.category_for("pharmacy") == "Pharmacy & Wellness"
    assert business_types.valid("cafe") and not business_types.valid("unknown")


def test_no_shop_business_type_signup_redirect_and_ui(app, client):
    res = _signup(client, username="salonowner", business_name="Glow Salon", business_type="salon")
    assert res.status_code == 303
    assert res.headers["Location"].endswith("/") and "/shop/onboarding" not in res.headers["Location"]
    tenant_id, business_type = _tenant_for(app, "salonowner")
    assert business_type == "salon"
    with app.app_context():
        settings = db.session.scalar(select(BusinessSettings).where(BusinessSettings.tenant_id == tenant_id))
        assert settings.category == "Salon & Beauty"
    dash = client.get("/")
    assert dash.status_code == 200
    html = dash.get_data(as_text=True)
    assert "Glow Salon" in html and "Salon &amp; Beauty" in html
    assert "Set up my shop" not in html and "/shop/studio" not in html
    assert "Services" in html and "Invoices" in html and "/products/new" in html
    # Shop module is disabled for this business type.
    for path in ("/shop/onboarding", "/shop/studio", "/shop/media"):
        assert client.get(path).status_code == 404, path
    # Product form uses business-type defaults for unit, GST and category.
    form = client.get("/products/new")
    assert form.status_code == 200
    form_html = form.get_data(as_text=True)
    assert 'value="service"' in form_html and 'value="18"' in form_html
    # A shop-enabled type still starts with onboarding.
    other = app.test_client()
    res = _signup(other, username="cafeowner", business_name="Corner Cafe", business_type="cafe")
    assert res.status_code == 303 and res.headers["Location"].endswith("/shop/onboarding")
    dash = other.get("/")
    dash_html = dash.get_data(as_text=True)
    assert "Menu items" in dash_html and "New bill" in dash_html


def test_signup_page_exposes_business_types_and_trial_pricing(client):
    page = client.get("/auth/signup")
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert 'name="business_type"' in html
    for label in ("Retail &amp; General Store", "Salon &amp; Beauty", "Cafe &amp; Bakery", "Wholesale &amp; Distribution"):
        assert label in html
    assert "60-day free trial" in html and "₹199" in html and "₹399" in html and "₹799" in html
    home = client.get("/")
    home_html = home.get_data(as_text=True)
    assert 'id="pricing"' in home_html and "Starter" in home_html and "Professional" in home_html and "Business" in home_html
    assert "Start 60-day free trial" in home_html
    assert "checkout.razorpay.com" not in home_html and "checkout.razorpay.com" not in html


def test_commercial_pages_use_strict_csp_and_external_assets_only(app_factory, monkeypatch):
    app = _billing_app(app_factory)
    client = app.test_client()
    assert _signup(client).status_code == 303
    monkeypatch.setattr(billing, "_provider_request", lambda method, path, payload=None: {
        "id": "order_CSP_1", "amount": payload["amount"], "currency": "INR", "status": "created",
    })
    client.post("/billing/checkout", data={"plan_code": "starter"})
    with app.app_context():
        order_id = db.session.scalar(select(BillingOrder.id))
    _admin(app)
    admin_client = _admin_client(app)
    pages = [
        (client, "/billing", 200),
        (client, f"/billing/checkout/{order_id}", 200),
        (app.test_client(), "/platform/login", 200),
        (admin_client, "/platform", 200),
    ]
    for c, path, expected in pages:
        res = c.get(path)
        assert res.status_code == expected, path
        _strict_csp(res)
        html = res.get_data(as_text=True)
        for script_src in re.findall(r'<script[^>]+src="([^"]+)"', html):
            assert script_src.startswith("/static/"), (path, script_src)
        assert "checkout.razorpay.com" not in html
        assert "cdn." not in html.lower()
    asset_css = client.get("/static/css/commercial.css")
    asset_js = client.get("/static/js/commercial.js")
    assert asset_css.status_code == 200 and asset_js.status_code == 200
    # Locked page (expired workspace) also meets strict CSP and removes assistant UI.
    _expire_trial(app, "commercial1")
    locked = client.get("/gst")
    assert locked.status_code == 402
    _strict_csp(locked)
    locked_html = locked.get_data(as_text=True)
    assert "Choose a plan" in locked_html
    assert "checkout.razorpay.com" not in locked_html
    assert 'id="assistant-launcher"' not in locked_html
