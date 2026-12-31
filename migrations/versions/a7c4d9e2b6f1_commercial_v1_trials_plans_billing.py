"""Commercial 1.0: tenant trials, plans, billing orders, webhooks, notifications and platform admins

Revision ID: a7c4d9e2b6f1
Revises: f3b8c2a1d4e9
Create Date: 2026-12-30 12:00:00.000000

Additive migration. Existing workspaces are marked as grandfathered (legacy
active) so no existing tenant loses access. New signups start a trial through
the application service, never through this migration.
"""
from alembic import op
import sqlalchemy as sa


revision = "a7c4d9e2b6f1"
down_revision = "f3b8c2a1d4e9"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("tenants", schema=None) as batch_op:
        batch_op.add_column(sa.Column("business_type", sa.String(length=40), nullable=False, server_default="general"))
        batch_op.add_column(sa.Column("trial_started_at", sa.DateTime(), nullable=True))
        batch_op.add_column(sa.Column("trial_ends_at", sa.DateTime(), nullable=True))
        batch_op.add_column(sa.Column("trial_extended_days", sa.Integer(), nullable=False, server_default="0"))
        batch_op.add_column(sa.Column("is_grandfathered", sa.Boolean(), nullable=False, server_default=sa.false()))
        batch_op.add_column(sa.Column("plan_code", sa.String(length=24), nullable=True))
        batch_op.add_column(sa.Column("plan_started_at", sa.DateTime(), nullable=True))
        batch_op.add_column(sa.Column("plan_expires_at", sa.DateTime(), nullable=True))

    # Every workspace that existed before Commercial 1.0 keeps full unrestricted
    # access without payment. New signups get trial timestamps in the app layer.
    bind = op.get_bind()
    bind.execute(sa.text("UPDATE tenants SET is_grandfathered = :val"), {"val": True})

    op.create_table(
        "platform_admins",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("username", sa.String(length=80), nullable=False),
        sa.Column("display_name", sa.String(length=120), nullable=False),
        sa.Column("password_hash", sa.String(length=255), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("last_login_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_platform_admins_username", "platform_admins", ["username"], unique=True)

    op.create_table(
        "platform_settings",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("key", sa.String(length=64), nullable=False),
        sa.Column("value", sa.String(length=255), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_platform_settings_key", "platform_settings", ["key"], unique=True)

    op.create_table(
        "plans",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("code", sa.String(length=24), nullable=False),
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column("price_paise", sa.Integer(), nullable=False),
        sa.Column("features_json", sa.Text(), nullable=False),
        sa.Column("limits_json", sa.Text(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("price_paise > 0", name="ck_plans_price_positive"),
    )
    op.create_index("ix_plans_code", "plans", ["code"], unique=True)

    op.create_table(
        "billing_orders",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("tenant_id", sa.Integer(), nullable=False),
        sa.Column("plan_code", sa.String(length=24), nullable=False),
        sa.Column("plan_name", sa.String(length=80), nullable=False),
        sa.Column("amount_paise", sa.Integer(), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False, server_default="INR"),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="created"),
        sa.Column("provider", sa.String(length=24), nullable=False, server_default="razorpay"),
        sa.Column("provider_order_id", sa.String(length=120), nullable=True),
        sa.Column("provider_payment_id", sa.String(length=120), nullable=True),
        sa.Column("receipt", sa.String(length=40), nullable=False),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column("paid_at", sa.DateTime(), nullable=True),
        sa.Column("period_start", sa.DateTime(), nullable=True),
        sa.Column("period_end", sa.DateTime(), nullable=True),
        sa.Column("failure_reason", sa.String(length=300), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"]),
        sa.UniqueConstraint("receipt", name="uq_billing_orders_receipt"),
        sa.CheckConstraint("amount_paise > 0", name="ck_billing_orders_amount_positive"),
        sa.CheckConstraint("status IN ('created', 'paid', 'failed', 'cancelled')", name="ck_billing_orders_status"),
    )
    op.create_index("ix_billing_orders_tenant_id", "billing_orders", ["tenant_id"])
    op.create_index("ix_billing_orders_provider_order_id", "billing_orders", ["provider_order_id"], unique=True)
    op.create_index("ix_billing_orders_provider_payment_id", "billing_orders", ["provider_payment_id"], unique=True)
    op.create_index("ix_billing_orders_created_at", "billing_orders", ["created_at"])
    op.create_index("ix_billing_orders_tenant_created", "billing_orders", ["tenant_id", "created_at"])

    op.create_table(
        "billing_webhook_events",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("provider", sa.String(length=24), nullable=False, server_default="razorpay"),
        sa.Column("event_id", sa.String(length=160), nullable=False),
        sa.Column("event_type", sa.String(length=80), nullable=False),
        sa.Column("tenant_id", sa.Integer(), nullable=True),
        sa.Column("payload_sha256", sa.String(length=64), nullable=False),
        sa.Column("outcome", sa.String(length=80), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_billing_webhook_events_event_id", "billing_webhook_events", ["event_id"], unique=True)
    op.create_index("ix_billing_webhook_events_tenant_id", "billing_webhook_events", ["tenant_id"])

    op.create_table(
        "tenant_notifications",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("tenant_id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=40), nullable=False),
        sa.Column("dedupe_key", sa.String(length=80), nullable=False),
        sa.Column("title", sa.String(length=160), nullable=False),
        sa.Column("body", sa.String(length=400), nullable=False),
        sa.Column("link", sa.String(length=200), nullable=True),
        sa.Column("read_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("tenant_id", "dedupe_key", name="uq_tenant_notifications_dedupe"),
    )
    op.create_index("ix_tenant_notifications_tenant_id", "tenant_notifications", ["tenant_id"])
    op.create_index("ix_tenant_notifications_created_at", "tenant_notifications", ["created_at"])
    op.create_index("ix_tenant_notifications_tenant_created", "tenant_notifications", ["tenant_id", "created_at"])


def downgrade():
    op.drop_index("ix_tenant_notifications_tenant_created", table_name="tenant_notifications")
    op.drop_index("ix_tenant_notifications_created_at", table_name="tenant_notifications")
    op.drop_index("ix_tenant_notifications_tenant_id", table_name="tenant_notifications")
    op.drop_table("tenant_notifications")

    op.drop_index("ix_billing_webhook_events_tenant_id", table_name="billing_webhook_events")
    op.drop_index("ix_billing_webhook_events_event_id", table_name="billing_webhook_events")
    op.drop_table("billing_webhook_events")

    op.drop_index("ix_billing_orders_tenant_created", table_name="billing_orders")
    op.drop_index("ix_billing_orders_created_at", table_name="billing_orders")
    op.drop_index("ix_billing_orders_provider_payment_id", table_name="billing_orders")
    op.drop_index("ix_billing_orders_provider_order_id", table_name="billing_orders")
    op.drop_index("ix_billing_orders_tenant_id", table_name="billing_orders")
    op.drop_table("billing_orders")

    op.drop_index("ix_plans_code", table_name="plans")
    op.drop_table("plans")

    op.drop_index("ix_platform_settings_key", table_name="platform_settings")
    op.drop_table("platform_settings")

    op.drop_index("ix_platform_admins_username", table_name="platform_admins")
    op.drop_table("platform_admins")

    with op.batch_alter_table("tenants", schema=None) as batch_op:
        batch_op.drop_column("plan_expires_at")
        batch_op.drop_column("plan_started_at")
        batch_op.drop_column("plan_code")
        batch_op.drop_column("is_grandfathered")
        batch_op.drop_column("trial_extended_days")
        batch_op.drop_column("trial_ends_at")
        batch_op.drop_column("trial_started_at")
        batch_op.drop_column("business_type")
