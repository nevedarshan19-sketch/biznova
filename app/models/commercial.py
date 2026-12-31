"""Commercial SaaS models: plans, billing orders, webhooks, notifications and platform admins.

These tables are intentionally separate from the customer invoice payment
tables (``payments``, ``payment_configs``, ``payment_webhook_events``) so SaaS
subscription billing can never be mixed up with a tenant's customer receipts.
"""
from app.extensions import db
from app.models.base import TimestampMixin, utcnow

BILLING_CREATED = "created"
BILLING_PAID = "paid"
BILLING_FAILED = "failed"
BILLING_CANCELLED = "cancelled"
BILLING_STATUSES = (BILLING_CREATED, BILLING_PAID, BILLING_FAILED, BILLING_CANCELLED)

PLAN_STARTER = "starter"
PLAN_PROFESSIONAL = "professional"
PLAN_BUSINESS = "business"
PLAN_CODES = (PLAN_STARTER, PLAN_PROFESSIONAL, PLAN_BUSINESS)

TRIAL_DAYS_DEFAULT = 60
TRIAL_DAYS_MAX = 60
TRIAL_EXTENSION_MAX_DAYS = 60
TRIAL_MILESTONES = (30, 15, 7, 3, 2, 1)


class PlatformAdmin(TimestampMixin, db.Model):
    """Platform operator account, separate from every tenant workspace user."""

    __tablename__ = "platform_admins"

    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), nullable=False, unique=True, index=True)
    display_name = db.Column(db.String(120), nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    last_login_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    updated_at = db.Column(db.DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    def set_password(self, password: str) -> None:
        from app.security_crypto import hash_password
        self.password_hash = hash_password(password)

    def check_password(self, password: str) -> bool:
        from app.security_crypto import verify_password
        return verify_password(self.password_hash, password)


class PlatformSetting(TimestampMixin, db.Model):
    """Small key/value store for platform-wide commercial configuration."""

    __tablename__ = "platform_settings"

    id = db.Column(db.Integer, primary_key=True)
    key = db.Column(db.String(64), nullable=False, unique=True, index=True)
    value = db.Column(db.String(255), nullable=False)
    updated_at = db.Column(db.DateTime, nullable=False, default=utcnow, onupdate=utcnow)


class Plan(TimestampMixin, db.Model):
    """Paid plan catalogue with configurable feature entitlements and limits."""

    __tablename__ = "plans"

    id = db.Column(db.Integer, primary_key=True)
    code = db.Column(db.String(24), nullable=False, unique=True, index=True)
    name = db.Column(db.String(80), nullable=False)
    price_paise = db.Column(db.Integer, nullable=False)
    features_json = db.Column(db.Text, nullable=False, default="[]")
    limits_json = db.Column(db.Text, nullable=False, default="{}")
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    sort_order = db.Column(db.Integer, nullable=False, default=0)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    updated_at = db.Column(db.DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    __table_args__ = (
        db.CheckConstraint("price_paise > 0", name="ck_plans_price_positive"),
    )


class BillingOrder(TimestampMixin, db.Model):
    """Server-created SaaS subscription order (monthly plan purchase)."""

    __tablename__ = "billing_orders"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True)
    plan_code = db.Column(db.String(24), nullable=False)
    plan_name = db.Column(db.String(80), nullable=False)
    amount_paise = db.Column(db.Integer, nullable=False)
    currency = db.Column(db.String(3), nullable=False, default="INR", server_default="INR")
    status = db.Column(db.String(20), nullable=False, default=BILLING_CREATED, server_default=BILLING_CREATED)
    provider = db.Column(db.String(24), nullable=False, default="razorpay", server_default="razorpay")
    provider_order_id = db.Column(db.String(120), nullable=True, unique=True, index=True)
    provider_payment_id = db.Column(db.String(120), nullable=True, unique=True, index=True)
    receipt = db.Column(db.String(40), nullable=False, unique=True)
    created_by = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)
    paid_at = db.Column(db.DateTime, nullable=True)
    period_start = db.Column(db.DateTime, nullable=True)
    period_end = db.Column(db.DateTime, nullable=True)
    failure_reason = db.Column(db.String(300), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow, index=True)
    updated_at = db.Column(db.DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    __table_args__ = (
        db.CheckConstraint("amount_paise > 0", name="ck_billing_orders_amount_positive"),
        db.CheckConstraint(
            "status IN ('created', 'paid', 'failed', 'cancelled')",
            name="ck_billing_orders_status",
        ),
        db.Index("ix_billing_orders_tenant_created", "tenant_id", "created_at"),
    )

    tenant = db.relationship("Tenant")


class BillingWebhookEvent(db.Model):
    """Idempotency ledger for SaaS billing provider webhooks."""

    __tablename__ = "billing_webhook_events"

    id = db.Column(db.Integer, primary_key=True)
    provider = db.Column(db.String(24), nullable=False, default="razorpay")
    event_id = db.Column(db.String(160), nullable=False, unique=True, index=True)
    event_type = db.Column(db.String(80), nullable=False)
    tenant_id = db.Column(db.Integer, nullable=True, index=True)
    payload_sha256 = db.Column(db.String(64), nullable=False)
    outcome = db.Column(db.String(80), nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)


class TenantNotification(db.Model):
    """Persistent in-app tenant notification with deduplication key."""

    __tablename__ = "tenant_notifications"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True)
    kind = db.Column(db.String(40), nullable=False)
    dedupe_key = db.Column(db.String(80), nullable=False)
    title = db.Column(db.String(160), nullable=False)
    body = db.Column(db.String(400), nullable=False)
    link = db.Column(db.String(200), nullable=True)
    read_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow, index=True)

    __table_args__ = (
        db.UniqueConstraint("tenant_id", "dedupe_key", name="uq_tenant_notifications_dedupe"),
        db.Index("ix_tenant_notifications_tenant_created", "tenant_id", "created_at"),
    )
