"""Add personalized shop profile columns and shop_media table

Revision ID: e9a1c4d72b30
Revises: b2d717e3d155
Create Date: 2026-12-28 23:45:00.000000

Purely additive migration. Preserves all existing tenants, settings, sales,
payments, products, GST records and historical data unchanged.
"""
from alembic import op
import sqlalchemy as sa


revision = "e9a1c4d72b30"
down_revision = "b2d717e3d155"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("business_settings", schema=None) as batch_op:
        batch_op.add_column(sa.Column("category", sa.String(length=60), nullable=True))
        batch_op.add_column(
            sa.Column(
                "dashboard_layout",
                sa.String(length=24),
                nullable=False,
                server_default="showcase",
            )
        )
        batch_op.add_column(sa.Column("onboarding_completed_at", sa.DateTime(), nullable=True))
        batch_op.add_column(sa.Column("onboarding_skipped_at", sa.DateTime(), nullable=True))
        batch_op.add_column(sa.Column("cash_balance_paise", sa.BigInteger(), nullable=True))
        batch_op.add_column(sa.Column("bank_balance_paise", sa.BigInteger(), nullable=True))
        batch_op.create_check_constraint(
            "ck_settings_dashboard_layout",
            "dashboard_layout IN ('showcase', 'balanced', 'compact')",
        )

    op.create_table(
        "shop_media",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("tenant_id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=20), nullable=False),
        sa.Column("title", sa.String(length=120), nullable=True),
        sa.Column("caption", sa.String(length=240), nullable=True),
        sa.Column("storage_key", sa.String(length=255), nullable=False),
        sa.Column("medium_key", sa.String(length=255), nullable=True),
        sa.Column("thumbnail_key", sa.String(length=255), nullable=True),
        sa.Column("original_name", sa.String(length=160), nullable=True),
        sa.Column("content_type", sa.String(length=40), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("width", sa.Integer(), nullable=False),
        sa.Column("height", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("crop_x", sa.Integer(), nullable=False, server_default="50"),
        sa.Column("crop_y", sa.Integer(), nullable=False, server_default="50"),
        sa.Column("zoom_pct", sa.Integer(), nullable=False, server_default="100"),
        sa.Column("is_primary", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("hotspots_json", sa.Text(), nullable=True),
        sa.Column("is_genuine_panorama", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "kind IN ('logo', 'hero', 'interior', 'display', 'panorama')",
            name="ck_shop_media_kind",
        ),
        sa.CheckConstraint("size_bytes > 0", name="ck_shop_media_size"),
        sa.CheckConstraint("crop_x >= 0 AND crop_x <= 100", name="ck_shop_media_crop_x"),
        sa.CheckConstraint("crop_y >= 0 AND crop_y <= 100", name="ck_shop_media_crop_y"),
        sa.CheckConstraint("zoom_pct >= 100 AND zoom_pct <= 200", name="ck_shop_media_zoom"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], ondelete="SET NULL"),
    )
    op.create_index("ix_shop_media_tenant_id", "shop_media", ["tenant_id"])
    op.create_index(
        "ix_shop_media_tenant_kind_sort",
        "shop_media",
        ["tenant_id", "kind", "sort_order", "id"],
    )


def downgrade():
    op.drop_index("ix_shop_media_tenant_kind_sort", table_name="shop_media")
    op.drop_index("ix_shop_media_tenant_id", table_name="shop_media")
    op.drop_table("shop_media")
    with op.batch_alter_table("business_settings", schema=None) as batch_op:
        batch_op.drop_constraint("ck_settings_dashboard_layout", type_="check")
        batch_op.drop_column("bank_balance_paise")
        batch_op.drop_column("cash_balance_paise")
        batch_op.drop_column("onboarding_skipped_at")
        batch_op.drop_column("onboarding_completed_at")
        batch_op.drop_column("dashboard_layout")
        batch_op.drop_column("category")
