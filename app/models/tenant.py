"""Tenant (business workspace) and branch models for BizNova 2.0."""
from sqlalchemy import event, inspect
from sqlalchemy.orm import Session

from app.extensions import db
from app.models.base import TimestampMixin, utcnow


class Tenant(db.Model):
    __tablename__ = "tenants"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    slug = db.Column(db.String(80), nullable=False, unique=True, index=True)
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    # Commercial 1.0 subscription and trial state (all timestamps are naive UTC).
    business_type = db.Column(db.String(40), nullable=False, default="general", server_default="general")
    trial_started_at = db.Column(db.DateTime, nullable=True)
    trial_ends_at = db.Column(db.DateTime, nullable=True)
    trial_extended_days = db.Column(db.Integer, nullable=False, default=0, server_default="0")
    is_grandfathered = db.Column(db.Boolean, nullable=False, default=False, server_default="0")
    plan_code = db.Column(db.String(24), nullable=True)
    plan_started_at = db.Column(db.DateTime, nullable=True)
    plan_expires_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    updated_at = db.Column(db.DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    __table_args__ = (
        db.CheckConstraint("length(name) >= 1 AND length(name) <= 120", name="ck_tenants_name"),
        db.CheckConstraint("length(slug) >= 2 AND length(slug) <= 80", name="ck_tenants_slug"),
    )


class Branch(TimestampMixin, db.Model):
    __tablename__ = "branches"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey("tenants.id"), nullable=False, index=True, default=1, server_default="1")
    name = db.Column(db.String(120), nullable=False)
    code = db.Column(db.String(24), nullable=False)
    address = db.Column(db.String(300), nullable=True)
    state_code = db.Column(db.String(2), nullable=False, default="27")
    phone = db.Column(db.String(30), nullable=True)
    is_default = db.Column(db.Boolean, nullable=False, default=False)
    is_active = db.Column(db.Boolean, nullable=False, default=True)

    __table_args__ = (
        db.UniqueConstraint("tenant_id", "code", name="uq_branches_tenant_code"),
        db.CheckConstraint("length(name) >= 1 AND length(name) <= 120", name="ck_branches_name"),
        db.CheckConstraint("length(code) >= 1 AND length(code) <= 24", name="ck_branches_code"),
        db.CheckConstraint("length(state_code) = 2", name="ck_branches_state_code"),
    )

    tenant = db.relationship("Tenant")


# Kept for existing single-workspace tests and pre-2.0 data: the first write to
# an unseeded SQLite database creates the default tenant/branch atomically.
@event.listens_for(Session, "before_flush")
def _ensure_default_scope(session, flush_context, instances):
    pending = list(session.new)
    if not pending:
        return
    needs_tenant = any(
        not isinstance(obj, (Tenant, Branch))
        and hasattr(obj, "tenant_id")
        and getattr(obj, "tenant_id", None) in (None, 1)
        for obj in pending
    )
    if not needs_tenant:
        return
    with session.no_autoflush:
        tenant = session.get(Tenant, 1)
        if tenant is None:
            tenant = next((obj for obj in pending if isinstance(obj, Tenant) and obj.id in (None, 1)), None)
        if tenant is None:
            tenant = Tenant(id=1, name="Default Workspace", slug="default")
            session.add(tenant)
        needs_branch = any(
            hasattr(obj, "branch_id") and getattr(obj, "branch_id", None) in (None, 1)
            for obj in pending
        ) or any(isinstance(obj, Tenant) and obj.id in (None, 1) for obj in pending)
        if needs_branch:
            branch = session.get(Branch, 1)
            if branch is None and not any(isinstance(obj, Branch) and obj.id in (None, 1) for obj in pending):
                session.add(Branch(
                    id=1, tenant_id=1, name="Main branch", code="MAIN",
                    state_code="27", is_default=True, tenant=tenant,
                ))
