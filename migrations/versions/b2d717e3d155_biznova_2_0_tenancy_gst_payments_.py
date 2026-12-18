"""BizNova 2.0: tenancy, branches, GST, returns, payments, images, Tally, MFA

Revision ID: b2d717e3d155
Revises: fd04d60c7839
Create Date: 2026-12-18 19:17:27.521265

The upgrade is additive and backfills legacy single-workspace data to tenant 1.
Existing records remain intact; legacy tax-free amounts become the taxable value
and previously assumed-settled sales are marked paid (no payment rows invented).
"""
from datetime import datetime

from alembic import op
import sqlalchemy as sa


revision = "b2d717e3d155"
down_revision = "fd04d60c7839"
branch_labels = None
depends_on = None

_OLD_PRODUCT_CHECKS = (
    "ck_products_prices_bounded_integer", "ck_products_purchase_price",
    "ck_products_selling_price", "ck_products_stock_integer",
    "ck_products_stock_max", "ck_products_stock_non_negative",
    "ck_products_threshold_bounded_integer", "ck_products_threshold_non_negative",
)
_OLD_SALES_CHECKS = (
    "ck_sales_void_state", "ck_sales_status", "ck_sales_money_integer",
    "ck_sales_discount_within_subtotal", "ck_sales_discount",
    "ck_sales_subtotal_max", "ck_sales_subtotal", "ck_sales_total_math",
    "ck_sales_total",
)
_OLD_PURCHASE_CHECKS = (
    "ck_purchases_void_state", "ck_purchases_status", "ck_purchases_total",
)
_OLD_SALE_ITEM_CHECKS = (
    "ck_sale_items_integer", "ck_sale_items_line_math", "ck_sale_items_qty",
    "ck_sale_items_money_max", "ck_sale_items_price",
)
_OLD_PURCHASE_ITEM_CHECKS = (
    "ck_purchase_items_integer", "ck_purchase_items_line_math",
    "ck_purchase_items_qty", "ck_purchase_items_money_max",
    "ck_purchase_items_cost",
)
_OLD_MOVEMENT_CHECKS = (
    "ck_movements_integer", "ck_movements_balance_max",
    "ck_movements_balance_non_negative", "ck_movements_type",
    "ck_movements_reference",
)


def _drop_checks(table, names):
    with op.batch_alter_table(table, schema=None) as batch_op:
        for name in names:
            batch_op.drop_constraint(name, type_="check")


def _create_sales_constraints():
    with op.batch_alter_table("sales", schema=None) as batch_op:
        batch_op.create_check_constraint(
            "ck_sales_subtotal_range",
            "subtotal_paise >= 0 AND subtotal_paise <= 1000000000000000",
        )
        batch_op.create_check_constraint(
            "ck_sales_discount_within_subtotal",
            "discount_paise >= 0 AND discount_paise <= subtotal_paise",
        )
        batch_op.create_check_constraint(
            "ck_sales_taxable_math",
            "taxable_paise >= 0 AND taxable_paise <= subtotal_paise - discount_paise",
        )
        batch_op.create_check_constraint(
            "ck_sales_tax_nonnegative",
            "cgst_paise >= 0 AND sgst_paise >= 0 AND igst_paise >= 0",
        )
        batch_op.create_check_constraint(
            "ck_sales_total_math",
            "total_paise = taxable_paise + cgst_paise + sgst_paise + igst_paise",
        )
        batch_op.create_check_constraint(
            "ck_sales_total_range",
            "total_paise >= 0 AND total_paise <= 1000000000000000",
        )
        batch_op.create_check_constraint(
            "ck_sales_paid_range",
            "amount_paid_paise >= 0 AND amount_paid_paise <= total_paise",
        )
        batch_op.create_check_constraint(
            "ck_sales_payment_status",
            "payment_status IN ('unpaid','partial','paid')",
        )
        batch_op.create_check_constraint(
            "ck_sales_status", "status IN ('completed', 'voided')"
        )
        batch_op.create_check_constraint(
            "ck_sales_void_state",
            "(status = 'completed' AND voided_at IS NULL) OR "
            "(status = 'voided' AND voided_at IS NOT NULL)",
        )


def _backfill_legacy_data(bind, now):
    """Preserve legacy totals while introducing tenant/GST/payment fields."""
    settings = bind.execute(sa.text("SELECT id, state_code FROM business_settings LIMIT 1")).first()
    state_code = "27"
    if settings is not None and getattr(settings, "state_code", None):
        state_code = settings.state_code

    if bind.execute(sa.text("SELECT id FROM tenants WHERE id = 1")).first() is None:
        bind.execute(
            sa.text(
                "INSERT INTO tenants (id, name, slug, is_active, created_at, updated_at) "
                "VALUES (1, :name, 'default', :active, :now, :now)"
            ),
            {"name": "Default Workspace", "active": True, "now": now},
        )
    if bind.execute(sa.text("SELECT id FROM branches WHERE id = 1")).first() is None:
        bind.execute(
            sa.text(
                "INSERT INTO branches (id, tenant_id, name, code, state_code, is_default, "
                "is_active, created_at) VALUES (1, 1, :name, 'MAIN', :state, :default, "
                ":active, :now)"
            ),
            {
                "name": "Main branch", "state": state_code, "default": True,
                "active": True, "now": now,
            },
        )

    # Legacy sales were tax-free and treated as settled at the counter.
    bind.execute(sa.text(
        "UPDATE sales SET taxable_paise = total_paise, amount_paid_paise = total_paise, "
        "payment_status = 'paid', place_of_supply = COALESCE(place_of_supply, :state), "
        "tenant_id = 1, branch_id = 1"
    ), {"state": state_code})
    bind.execute(sa.text(
        "UPDATE purchases SET taxable_paise = total_paise, itc_eligible = :true, "
        "tenant_id = 1, branch_id = 1"
    ), {"true": True})
    bind.execute(sa.text(
        "UPDATE sale_items SET discount_share_paise = 0, taxable_paise = line_total_paise"
    ))
    # Allocate each legacy sale's absolute discount across its lines so taxable
    # line totals add up to the legacy invoice total.
    rows = bind.execute(sa.text(
        "SELECT si.sale_id, si.id, si.line_total_paise, s.discount_paise "
        "FROM sale_items si JOIN sales s ON s.id = si.sale_id ORDER BY si.sale_id, si.id"
    )).all()
    by_sale = {}
    for sale_id, item_id, line_total, discount in rows:
        by_sale.setdefault(sale_id, {"discount": int(discount or 0), "items": []})
        by_sale[sale_id]["items"].append((item_id, int(line_total)))
    for data in by_sale.values():
        items = data["items"]
        discount = min(data["discount"], sum(line for _, line in items))
        allocated = 0
        for index, (item_id, line_total) in enumerate(items):
            if index == len(items) - 1:
                share = discount - allocated
            else:
                share = min(line_total, (discount * line_total) // sum(line for _, line in items))
                allocated += share
            # Correct any flooring shortfall on earlier lines while keeping the cap.
            if index == len(items) - 1:
                share = max(0, min(line_total, discount - allocated))
            bind.execute(
                sa.text(
                    "UPDATE sale_items SET discount_share_paise = :share, "
                    "taxable_paise = line_total_paise - :share WHERE id = :id"
                ),
                {"share": share, "id": item_id},
            )
    bind.execute(sa.text(
        "UPDATE purchase_items SET taxable_paise = line_total_paise"
    ))
    bind.execute(sa.text(
        "UPDATE products SET gst_rate_bps = 0, tax_inclusive = :false, tenant_id = 1"
    ), {"false": False})
    bind.execute(sa.text(
        "UPDATE expenses SET tenant_id = 1, branch_id = 1"
    ))
    bind.execute(sa.text("UPDATE categories SET tenant_id = 1"))
    bind.execute(sa.text(
        "UPDATE stock_movements SET tenant_id = 1, branch_id = 1"
    ))
    bind.execute(sa.text(
        "UPDATE audit_events SET tenant_id = 1"
    ))
    bind.execute(sa.text(
        "UPDATE idempotency_records SET tenant_id = 1"
    ))
    bind.execute(sa.text(
        "UPDATE business_settings SET tenant_id = 1, "
        "state_code = COALESCE(state_code, :state), invoice_prefix = COALESCE(invoice_prefix, 'INV')"
    ), {"state": state_code})
    bind.execute(sa.text(
        "UPDATE users SET tenant_id = 1, role = 'owner', is_active = :true, mfa_enabled = :false"
    ), {"true": True, "false": False})

    # Keep sequences ahead of explicitly seeded id=1 rows on PostgreSQL.
    if bind.dialect.name == "postgresql":
        for table in ("tenants", "branches"):
            bind.execute(sa.text(
                f"SELECT setval(pg_get_serial_sequence('{table}', 'id'), "
                f"COALESCE((SELECT MAX(id) FROM {table}), 1), true)"
            ))


def upgrade():
    bind = op.get_bind()
    is_sqlite = bind.dialect.name == "sqlite"

    # ------------------------------------------------------------------ new tables
    op.create_table(
        "tenants",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("slug", sa.String(length=80), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("length(name) >= 1 AND length(name) <= 120", name="ck_tenants_name"),
        sa.CheckConstraint("length(slug) >= 2 AND length(slug) <= 80", name="ck_tenants_slug"),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("tenants", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_tenants_slug"), ["slug"], unique=True)

    op.create_table(
        "branches",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("tenant_id", sa.Integer(), server_default="1", nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("code", sa.String(length=24), nullable=False),
        sa.Column("address", sa.String(length=300), nullable=True),
        sa.Column("state_code", sa.String(length=2), nullable=False),
        sa.Column("phone", sa.String(length=30), nullable=True),
        sa.Column("is_default", sa.Boolean(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("length(code) >= 1 AND length(code) <= 24", name="ck_branches_code"),
        sa.CheckConstraint("length(name) >= 1 AND length(name) <= 120", name="ck_branches_name"),
        sa.CheckConstraint("length(state_code) = 2", name="ck_branches_state_code"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "code", name="uq_branches_tenant_code"),
    )
    with op.batch_alter_table("branches", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_branches_tenant_id"), ["tenant_id"], unique=False)

    op.create_table(
        "login_attempts",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("bucket_key", sa.String(length=160), nullable=False),
        sa.Column("attempted_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("login_attempts", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_login_attempts_attempted_at"), ["attempted_at"], unique=False)
        batch_op.create_index(batch_op.f("ix_login_attempts_bucket_key"), ["bucket_key"], unique=False)

    op.create_table(
        "payment_configs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("tenant_id", sa.Integer(), nullable=False),
        sa.Column("provider", sa.String(length=24), nullable=False),
        sa.Column("key_id", sa.String(length=80), nullable=True),
        sa.Column("key_secret_encrypted", sa.Text(), nullable=True),
        sa.Column("webhook_secret_encrypted", sa.Text(), nullable=True),
        sa.Column("upi_vpa", sa.String(length=120), nullable=True),
        sa.Column("payee_name", sa.String(length=120), nullable=True),
        sa.Column("is_enabled", sa.Boolean(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("provider IN ('razorpay','manual')", name="ck_payment_configs_provider"),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("payment_configs", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_payment_configs_tenant_id"), ["tenant_id"], unique=True)

    op.create_table(
        "payment_webhook_events",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("provider", sa.String(length=24), nullable=False),
        sa.Column("event_id", sa.String(length=160), nullable=False),
        sa.Column("event_type", sa.String(length=80), nullable=False),
        sa.Column("tenant_id", sa.Integer(), nullable=True),
        sa.Column("payload_sha256", sa.String(length=64), nullable=False),
        sa.Column("processed_at", sa.DateTime(), nullable=False),
        sa.Column("outcome", sa.String(length=80), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("provider", "event_id", name="uq_webhook_provider_event"),
    )
    with op.batch_alter_table("payment_webhook_events", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_payment_webhook_events_tenant_id"), ["tenant_id"], unique=False)

    op.create_table(
        "tally_ledger_mappings",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("tenant_id", sa.Integer(), nullable=False),
        sa.Column("mapping_type", sa.String(length=32), nullable=False),
        sa.Column("source_name", sa.String(length=120), nullable=False),
        sa.Column("tally_name", sa.String(length=120), nullable=False),
        sa.Column("tally_group", sa.String(length=80), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "mapping_type", "source_name", name="uq_tally_mapping_scope"),
    )
    with op.batch_alter_table("tally_ledger_mappings", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_tally_ledger_mappings_tenant_id"), ["tenant_id"], unique=False)

    op.create_table(
        "tally_exports",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("tenant_id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=40), nullable=False),
        sa.Column("export_format", sa.String(length=12), nullable=False),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("end_date", sa.Date(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("row_count", sa.Integer(), nullable=False),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("tally_exports", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_tally_exports_tenant_id"), ["tenant_id"], unique=False)
        batch_op.create_index(
            "ix_tally_exports_tenant_period", ["tenant_id", "start_date", "end_date"], unique=False
        )

    op.create_table(
        "inventory_balances",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("tenant_id", sa.Integer(), server_default="1", nullable=False),
        sa.Column("branch_id", sa.Integer(), server_default="1", nullable=False),
        sa.Column("product_id", sa.Integer(), nullable=False),
        sa.Column("current_stock", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "current_stock >= 0 AND current_stock <= 1000000000",
            name="ck_inventory_balances_stock_range",
        ),
        sa.ForeignKeyConstraint(["product_id"], ["products.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "branch_id", "product_id", name="uq_inventory_balances_scope"),
    )
    with op.batch_alter_table("inventory_balances", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_inventory_balances_branch_id"), ["branch_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_inventory_balances_product_id"), ["product_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_inventory_balances_tenant_id"), ["tenant_id"], unique=False)

    op.create_table(
        "product_variants",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("tenant_id", sa.Integer(), server_default="1", nullable=False),
        sa.Column("product_id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("sku", sa.String(length=40), nullable=False),
        sa.Column("barcode", sa.String(length=64), nullable=True),
        sa.Column("purchase_price_paise", sa.Integer(), nullable=True),
        sa.Column("selling_price_paise", sa.Integer(), nullable=True),
        sa.Column("gst_rate_bps", sa.Integer(), nullable=True),
        sa.Column("tax_inclusive", sa.Boolean(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "gst_rate_bps IS NULL OR (gst_rate_bps >= 0 AND gst_rate_bps <= 10000)",
            name="ck_variants_gst_rate",
        ),
        sa.CheckConstraint(
            "purchase_price_paise IS NULL OR "
            "(purchase_price_paise >= 0 AND purchase_price_paise <= 99999999999)",
            name="ck_variants_purchase_price",
        ),
        sa.CheckConstraint(
            "selling_price_paise IS NULL OR "
            "(selling_price_paise >= 0 AND selling_price_paise <= 99999999999)",
            name="ck_variants_selling_price",
        ),
        sa.ForeignKeyConstraint(["product_id"], ["products.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "barcode", name="uq_variants_tenant_barcode"),
        sa.UniqueConstraint("tenant_id", "sku", name="uq_variants_tenant_sku"),
    )
    with op.batch_alter_table("product_variants", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_product_variants_product_id"), ["product_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_product_variants_tenant_id"), ["tenant_id"], unique=False)

    op.create_table(
        "product_images",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("tenant_id", sa.Integer(), server_default="1", nullable=False),
        sa.Column("product_id", sa.Integer(), nullable=False),
        sa.Column("storage_key", sa.String(length=300), nullable=False),
        sa.Column("thumbnail_key", sa.String(length=300), nullable=True),
        sa.Column("original_name", sa.String(length=160), nullable=True),
        sa.Column("content_type", sa.String(length=32), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("width", sa.Integer(), nullable=False),
        sa.Column("height", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("sort_order", sa.Integer(), nullable=False),
        sa.Column("is_primary", sa.Boolean(), nullable=False),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("size_bytes >= 0 AND size_bytes <= 5242880", name="ck_product_images_size"),
        sa.CheckConstraint("width >= 0 AND height >= 0", name="ck_product_images_dimensions"),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"]),
        sa.ForeignKeyConstraint(["product_id"], ["products.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("storage_key"),
    )
    with op.batch_alter_table("product_images", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_product_images_product_id"), ["product_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_product_images_tenant_id"), ["tenant_id"], unique=False)
        batch_op.create_index("ix_product_images_tenant_product", ["tenant_id", "product_id"], unique=False)

    op.create_table(
        "sales_returns",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("tenant_id", sa.Integer(), server_default="1", nullable=False),
        sa.Column("branch_id", sa.Integer(), server_default="1", nullable=False),
        sa.Column("sale_id", sa.Integer(), nullable=False),
        sa.Column("credit_note_no", sa.String(length=40), nullable=False),
        sa.Column("business_date", sa.Date(), nullable=False),
        sa.Column("reason", sa.String(length=300), nullable=False),
        sa.Column("taxable_paise", sa.Integer(), nullable=False),
        sa.Column("cgst_paise", sa.Integer(), nullable=False),
        sa.Column("sgst_paise", sa.Integer(), nullable=False),
        sa.Column("igst_paise", sa.Integer(), nullable=False),
        sa.Column("total_paise", sa.Integer(), nullable=False),
        sa.Column("refund_status", sa.String(length=12), server_default="pending", nullable=False),
        sa.Column("amount_refunded_paise", sa.Integer(), server_default="0", nullable=False),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "refund_status IN ('pending','partial','refunded')",
            name="ck_sales_returns_refund_status",
        ),
        sa.CheckConstraint(
            "amount_refunded_paise >= 0 AND amount_refunded_paise <= total_paise",
            name="ck_sales_returns_refund_range",
        ),
        sa.CheckConstraint(
            "taxable_paise >= 0 AND cgst_paise >= 0 AND sgst_paise >= 0 AND igst_paise >= 0",
            name="ck_sales_returns_tax",
        ),
        sa.CheckConstraint(
            "total_paise = taxable_paise + cgst_paise + sgst_paise + igst_paise",
            name="ck_sales_returns_total_math",
        ),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"]),
        sa.ForeignKeyConstraint(["sale_id"], ["sales.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "credit_note_no", name="uq_sales_returns_tenant_credit_note"),
    )
    with op.batch_alter_table("sales_returns", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_sales_returns_branch_id"), ["branch_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_sales_returns_business_date"), ["business_date"], unique=False)
        batch_op.create_index(batch_op.f("ix_sales_returns_sale_id"), ["sale_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_sales_returns_tenant_id"), ["tenant_id"], unique=False)

    op.create_table(
        "sales_return_items",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("return_id", sa.Integer(), nullable=False),
        sa.Column("sale_item_id", sa.Integer(), nullable=False),
        sa.Column("product_id", sa.Integer(), nullable=False),
        sa.Column("product_name", sa.String(length=160), nullable=False),
        sa.Column("sku", sa.String(length=40), nullable=False),
        sa.Column("hsn_code", sa.String(length=8), nullable=True),
        sa.Column("unit", sa.String(length=16), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("gst_rate_bps", sa.Integer(), nullable=False),
        sa.Column("taxable_paise", sa.Integer(), nullable=False),
        sa.Column("cgst_paise", sa.Integer(), nullable=False),
        sa.Column("sgst_paise", sa.Integer(), nullable=False),
        sa.Column("igst_paise", sa.Integer(), nullable=False),
        sa.CheckConstraint("quantity > 0 AND quantity <= 1000000", name="ck_sales_return_items_qty"),
        sa.CheckConstraint(
            "taxable_paise >= 0 AND cgst_paise >= 0 AND sgst_paise >= 0 AND igst_paise >= 0",
            name="ck_sales_return_items_tax",
        ),
        sa.ForeignKeyConstraint(["product_id"], ["products.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["return_id"], ["sales_returns.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["sale_item_id"], ["sale_items.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("sales_return_items", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_sales_return_items_product_id"), ["product_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_sales_return_items_return_id"), ["return_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_sales_return_items_sale_item_id"), ["sale_item_id"], unique=False)

    op.create_table(
        "payments",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("tenant_id", sa.Integer(), nullable=False),
        sa.Column("branch_id", sa.Integer(), nullable=False),
        sa.Column("sale_id", sa.Integer(), nullable=False),
        sa.Column("provider", sa.String(length=24), nullable=False),
        sa.Column("idempotency_key", sa.String(length=80), nullable=False),
        sa.Column("provider_order_id", sa.String(length=120), nullable=True),
        sa.Column("provider_payment_id", sa.String(length=120), nullable=True),
        sa.Column("provider_qr_id", sa.String(length=120), nullable=True),
        sa.Column("amount_paise", sa.Integer(), nullable=False),
        sa.Column("amount_refunded_paise", sa.Integer(), server_default="0", nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("method", sa.String(length=24), nullable=True),
        sa.Column("vpa", sa.String(length=120), nullable=True),
        sa.Column("utr", sa.String(length=64), nullable=True),
        sa.Column("provider_txn_id", sa.String(length=120), nullable=True),
        sa.Column("failure_reason", sa.String(length=300), nullable=True),
        sa.Column("upi_uri", sa.Text(), nullable=True),
        sa.Column("qr_image_url", sa.Text(), nullable=True),
        sa.Column("paid_at", sa.DateTime(), nullable=True),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "status IN ('created','pending','captured','failed','refunded','partially_refunded')",
            name="ck_payments_status",
        ),
        sa.CheckConstraint(
            "amount_paise > 0 AND amount_paise <= 1000000000000000",
            name="ck_payments_amount",
        ),
        sa.ForeignKeyConstraint(["branch_id"], ["branches.id"]),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"]),
        sa.ForeignKeyConstraint(["sale_id"], ["sales.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("provider", "provider_order_id", name="uq_payments_provider_order"),
        sa.UniqueConstraint("provider", "provider_payment_id", name="uq_payments_provider_payment"),
        sa.UniqueConstraint("tenant_id", "idempotency_key", name="uq_payments_tenant_idempotency"),
    )
    with op.batch_alter_table("payments", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_payments_branch_id"), ["branch_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_payments_provider_order_id"), ["provider_order_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_payments_provider_payment_id"), ["provider_payment_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_payments_sale_id"), ["sale_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_payments_status"), ["status"], unique=False)
        batch_op.create_index(batch_op.f("ix_payments_tenant_id"), ["tenant_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_payments_utr"), ["utr"], unique=False)

    op.create_table(
        "refunds",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("tenant_id", sa.Integer(), nullable=False),
        sa.Column("payment_id", sa.Integer(), nullable=False),
        sa.Column("sales_return_id", sa.Integer(), nullable=True),
        sa.Column("provider", sa.String(length=24), nullable=False),
        sa.Column("provider_refund_id", sa.String(length=120), nullable=True),
        sa.Column("idempotency_key", sa.String(length=80), nullable=False),
        sa.Column("amount_paise", sa.Integer(), nullable=False),
        sa.Column("reason", sa.String(length=300), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("method", sa.String(length=24), nullable=True),
        sa.Column("manual_reference", sa.String(length=120), nullable=True),
        sa.Column("applied_at", sa.DateTime(), nullable=True),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "status IN ('requested','processed','failed','recorded_manually')",
            name="ck_refunds_status",
        ),
        sa.CheckConstraint(
            "amount_paise > 0 AND amount_paise <= 1000000000000000",
            name="ck_refunds_amount",
        ),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"]),
        sa.ForeignKeyConstraint(["payment_id"], ["payments.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["sales_return_id"], ["sales_returns.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("provider", "provider_refund_id", name="uq_refunds_provider_refund"),
        sa.UniqueConstraint("tenant_id", "idempotency_key", name="uq_refunds_tenant_idempotency"),
    )
    with op.batch_alter_table("refunds", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_refunds_payment_id"), ["payment_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_refunds_provider_refund_id"), ["provider_refund_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_refunds_sales_return_id"), ["sales_return_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_refunds_tenant_id"), ["tenant_id"], unique=False)

    # ------------------------------------------------------------------ categories
    if is_sqlite:
        # Rebuild removes the legacy global UNIQUE(name) auto-index, which cannot
        # be dropped by name on older SQLite databases.
        op.create_table(
            "categories_v2",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("tenant_id", sa.Integer(), server_default="1", nullable=False),
            sa.Column(
                "name",
                sa.String(length=80).with_variant(
                    sa.String(length=80, collation="NOCASE"), "sqlite"
                ),
                nullable=False,
            ),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("tenant_id", "name", name="uq_categories_tenant_name"),
        )
        op.execute(
            "INSERT INTO categories_v2 (id, tenant_id, name, created_at) "
            "SELECT id, 1, name, created_at FROM categories"
        )
        op.drop_table("categories")
        op.rename_table("categories_v2", "categories")
        op.create_index("ix_categories_tenant_id", "categories", ["tenant_id"], unique=False)
    else:
        with op.batch_alter_table("categories", schema=None) as batch_op:
            batch_op.add_column(sa.Column("tenant_id", sa.Integer(), server_default="1", nullable=False))
            batch_op.drop_constraint("uq_categories_name", type_="unique")
            batch_op.create_unique_constraint("uq_categories_tenant_name", ["tenant_id", "name"])
            batch_op.create_index(batch_op.f("ix_categories_tenant_id"), ["tenant_id"], unique=False)

    # ------------------------------------------------------------------ existing tables, phase 1: columns
    with op.batch_alter_table("audit_events", schema=None) as batch_op:
        batch_op.add_column(sa.Column("tenant_id", sa.Integer(), server_default="1", nullable=False))
        batch_op.add_column(sa.Column("branch_id", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("ip_address", sa.String(length=64), nullable=True))
        batch_op.alter_column(
            "event_type", existing_type=sa.VARCHAR(length=40), type_=sa.String(length=60),
            existing_nullable=False,
        )
        batch_op.create_index(batch_op.f("ix_audit_events_branch_id"), ["branch_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_audit_events_tenant_id"), ["tenant_id"], unique=False)

    with op.batch_alter_table("business_settings", schema=None) as batch_op:
        batch_op.add_column(sa.Column("tenant_id", sa.Integer(), server_default="1", nullable=False))
        batch_op.add_column(sa.Column("gstin", sa.String(length=15), nullable=True))
        batch_op.add_column(sa.Column("state_code", sa.String(length=2), server_default="27", nullable=False))
        batch_op.add_column(sa.Column("address", sa.String(length=300), nullable=True))
        batch_op.add_column(sa.Column("phone", sa.String(length=30), nullable=True))
        batch_op.add_column(sa.Column("invoice_prefix", sa.String(length=8), server_default="INV", nullable=False))
        batch_op.create_index(batch_op.f("ix_business_settings_tenant_id"), ["tenant_id"], unique=True)

    with op.batch_alter_table("expenses", schema=None) as batch_op:
        batch_op.add_column(sa.Column("tenant_id", sa.Integer(), server_default="1", nullable=False))
        batch_op.add_column(sa.Column("branch_id", sa.Integer(), server_default="1", nullable=False))
        batch_op.create_index(batch_op.f("ix_expenses_branch_id"), ["branch_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_expenses_tenant_id"), ["tenant_id"], unique=False)

    with op.batch_alter_table("idempotency_records", schema=None) as batch_op:
        batch_op.add_column(sa.Column("tenant_id", sa.Integer(), server_default="1", nullable=False))
        batch_op.drop_index(batch_op.f("ix_idempotency_records_key"))
        batch_op.create_index(batch_op.f("ix_idempotency_records_key"), ["key"], unique=False)
        batch_op.create_index(batch_op.f("ix_idempotency_records_tenant_id"), ["tenant_id"], unique=False)
        batch_op.create_unique_constraint("uq_idempotency_tenant_key", ["tenant_id", "key"])

    with op.batch_alter_table("products", schema=None) as batch_op:
        batch_op.add_column(sa.Column("tenant_id", sa.Integer(), server_default="1", nullable=False))
        batch_op.add_column(sa.Column("barcode", sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column("hsn_code", sa.String(length=8), nullable=True))
        batch_op.add_column(sa.Column("gst_rate_bps", sa.Integer(), server_default="0", nullable=False))
        batch_op.add_column(sa.Column("tax_inclusive", sa.Boolean(), server_default=sa.false(), nullable=False))
    with op.batch_alter_table("products", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_products_name_stock"))
        batch_op.drop_index(batch_op.f("ix_products_sku"))
        batch_op.create_index(batch_op.f("ix_products_sku"), ["sku"], unique=False)
        batch_op.create_index(batch_op.f("ix_products_barcode"), ["barcode"], unique=False)
        batch_op.create_index(batch_op.f("ix_products_tenant_id"), ["tenant_id"], unique=False)
        batch_op.create_index("ix_products_tenant_name_stock", ["tenant_id", "name", "current_stock"], unique=False)
        batch_op.create_unique_constraint("uq_products_tenant_barcode", ["tenant_id", "barcode"])
        batch_op.create_unique_constraint("uq_products_tenant_sku", ["tenant_id", "sku"])

    with op.batch_alter_table("purchase_items", schema=None) as batch_op:
        batch_op.add_column(sa.Column("variant_id", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("variant_name", sa.String(length=120), nullable=True))
        batch_op.add_column(sa.Column("hsn_code", sa.String(length=8), nullable=True))
        batch_op.add_column(sa.Column("gst_rate_bps", sa.Integer(), server_default="0", nullable=False))
        batch_op.add_column(sa.Column("tax_inclusive", sa.Boolean(), server_default=sa.false(), nullable=False))
        batch_op.add_column(sa.Column("taxable_paise", sa.Integer(), server_default="0", nullable=False))
        batch_op.add_column(sa.Column("cgst_paise", sa.Integer(), server_default="0", nullable=False))
        batch_op.add_column(sa.Column("sgst_paise", sa.Integer(), server_default="0", nullable=False))
        batch_op.add_column(sa.Column("igst_paise", sa.Integer(), server_default="0", nullable=False))
        batch_op.create_foreign_key(
            "fk_purchase_items_variant", "product_variants", ["variant_id"], ["id"], ondelete="SET NULL"
        )

    with op.batch_alter_table("purchases", schema=None) as batch_op:
        batch_op.add_column(sa.Column("tenant_id", sa.Integer(), server_default="1", nullable=False))
        batch_op.add_column(sa.Column("branch_id", sa.Integer(), server_default="1", nullable=False))
        batch_op.add_column(sa.Column("supplier_gstin", sa.String(length=15), nullable=True))
        batch_op.add_column(sa.Column("supplier_invoice_number", sa.String(length=40), nullable=True))
        batch_op.add_column(sa.Column("supplier_state_code", sa.String(length=2), nullable=True))
        batch_op.add_column(sa.Column("place_of_supply", sa.String(length=2), nullable=True))
        batch_op.add_column(sa.Column("taxable_paise", sa.Integer(), server_default="0", nullable=False))
        batch_op.add_column(sa.Column("cgst_paise", sa.Integer(), server_default="0", nullable=False))
        batch_op.add_column(sa.Column("sgst_paise", sa.Integer(), server_default="0", nullable=False))
        batch_op.add_column(sa.Column("igst_paise", sa.Integer(), server_default="0", nullable=False))
        batch_op.add_column(sa.Column("itc_eligible", sa.Boolean(), server_default=sa.true(), nullable=False))
        batch_op.create_index(batch_op.f("ix_purchases_branch_id"), ["branch_id"], unique=False)
        batch_op.create_index("ix_purchases_tenant_branch_date", ["tenant_id", "branch_id", "business_date"], unique=False)
        batch_op.create_index(batch_op.f("ix_purchases_tenant_id"), ["tenant_id"], unique=False)

    with op.batch_alter_table("sale_items", schema=None) as batch_op:
        batch_op.add_column(sa.Column("variant_id", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("variant_name", sa.String(length=120), nullable=True))
        batch_op.add_column(sa.Column("hsn_code", sa.String(length=8), nullable=True))
        batch_op.add_column(sa.Column("discount_share_paise", sa.Integer(), server_default="0", nullable=False))
        batch_op.add_column(sa.Column("gst_rate_bps", sa.Integer(), server_default="0", nullable=False))
        batch_op.add_column(sa.Column("tax_inclusive", sa.Boolean(), server_default=sa.false(), nullable=False))
        batch_op.add_column(sa.Column("taxable_paise", sa.Integer(), server_default="0", nullable=False))
        batch_op.add_column(sa.Column("cgst_paise", sa.Integer(), server_default="0", nullable=False))
        batch_op.add_column(sa.Column("sgst_paise", sa.Integer(), server_default="0", nullable=False))
        batch_op.add_column(sa.Column("igst_paise", sa.Integer(), server_default="0", nullable=False))
        batch_op.create_foreign_key(
            "fk_sale_items_variant", "product_variants", ["variant_id"], ["id"], ondelete="SET NULL"
        )

    with op.batch_alter_table("sales", schema=None) as batch_op:
        batch_op.add_column(sa.Column("tenant_id", sa.Integer(), server_default="1", nullable=False))
        batch_op.add_column(sa.Column("branch_id", sa.Integer(), server_default="1", nullable=False))
        batch_op.add_column(sa.Column("invoice_no", sa.String(length=40), nullable=True))
        batch_op.add_column(sa.Column("customer_gstin", sa.String(length=15), nullable=True))
        batch_op.add_column(sa.Column("customer_state_code", sa.String(length=2), nullable=True))
        batch_op.add_column(sa.Column("place_of_supply", sa.String(length=2), nullable=True))
        batch_op.add_column(sa.Column("taxable_paise", sa.Integer(), server_default="0", nullable=False))
        batch_op.add_column(sa.Column("cgst_paise", sa.Integer(), server_default="0", nullable=False))
        batch_op.add_column(sa.Column("sgst_paise", sa.Integer(), server_default="0", nullable=False))
        batch_op.add_column(sa.Column("igst_paise", sa.Integer(), server_default="0", nullable=False))
        batch_op.add_column(sa.Column("amount_paid_paise", sa.Integer(), server_default="0", nullable=False))
        batch_op.add_column(
            sa.Column("payment_status", sa.String(length=12), server_default="unpaid", nullable=False)
        )
        batch_op.create_index(batch_op.f("ix_sales_branch_id"), ["branch_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_sales_invoice_no"), ["invoice_no"], unique=False)
        batch_op.create_index("ix_sales_tenant_branch_date", ["tenant_id", "branch_id", "business_date"], unique=False)
        batch_op.create_index(batch_op.f("ix_sales_tenant_id"), ["tenant_id"], unique=False)
        batch_op.create_unique_constraint("uq_sales_tenant_invoice_no", ["tenant_id", "invoice_no"])

    with op.batch_alter_table("stock_movements", schema=None) as batch_op:
        batch_op.add_column(sa.Column("tenant_id", sa.Integer(), server_default="1", nullable=False))
        batch_op.add_column(sa.Column("branch_id", sa.Integer(), server_default="1", nullable=False))
        batch_op.create_index("ix_movements_tenant_branch_product", ["tenant_id", "branch_id", "product_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_stock_movements_branch_id"), ["branch_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_stock_movements_tenant_id"), ["tenant_id"], unique=False)

    with op.batch_alter_table("users", schema=None) as batch_op:
        batch_op.add_column(sa.Column("tenant_id", sa.Integer(), server_default="1", nullable=False))
        batch_op.add_column(sa.Column("branch_id", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("role", sa.String(length=24), server_default="owner", nullable=False))
        batch_op.add_column(sa.Column("is_active", sa.Boolean(), server_default=sa.true(), nullable=False))
        batch_op.add_column(sa.Column("mfa_enabled", sa.Boolean(), server_default=sa.false(), nullable=False))
        batch_op.add_column(sa.Column("mfa_secret_encrypted", sa.Text(), nullable=True))
        batch_op.add_column(sa.Column("recovery_codes_hash", sa.Text(), nullable=True))
        batch_op.alter_column(
            "username", existing_type=sa.VARCHAR(length=40), type_=sa.String(length=80),
            existing_nullable=False,
        )
        batch_op.create_index(batch_op.f("ix_users_branch_id"), ["branch_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_users_tenant_id"), ["tenant_id"], unique=False)
        batch_op.create_check_constraint(
            "ck_users_role", "role IN ('owner','manager','accountant','cashier','inventory_manager')"
        )

    # ------------------------------------------------------------------ backfill legacy rows
    _backfill_legacy_data(bind, datetime.utcnow())

    # ------------------------------------------------------------------ phase 2: replace constraints
    _drop_checks("products", _OLD_PRODUCT_CHECKS)
    with op.batch_alter_table("products", schema=None) as batch_op:
        batch_op.create_check_constraint(
            "ck_products_purchase_price",
            "purchase_price_paise >= 0 AND purchase_price_paise <= 99999999999",
        )
        batch_op.create_check_constraint(
            "ck_products_selling_price",
            "selling_price_paise >= 0 AND selling_price_paise <= 99999999999",
        )
        batch_op.create_check_constraint(
            "ck_products_stock_range", "current_stock >= 0 AND current_stock <= 1000000000"
        )
        batch_op.create_check_constraint(
            "ck_products_threshold_range",
            "low_stock_threshold >= 0 AND low_stock_threshold <= 1000000000",
        )
        batch_op.create_check_constraint(
            "ck_products_gst_rate", "gst_rate_bps >= 0 AND gst_rate_bps <= 10000"
        )
        batch_op.create_check_constraint(
            "ck_products_hsn_length", "hsn_code IS NULL OR (length(hsn_code) BETWEEN 4 AND 8)"
        )

    _drop_checks("purchases", _OLD_PURCHASE_CHECKS)
    with op.batch_alter_table("purchases", schema=None) as batch_op:
        batch_op.create_check_constraint(
            "ck_purchases_taxable_range",
            "taxable_paise >= 0 AND taxable_paise <= 1000000000000000",
        )
        batch_op.create_check_constraint(
            "ck_purchases_tax_nonnegative",
            "cgst_paise >= 0 AND sgst_paise >= 0 AND igst_paise >= 0",
        )
        batch_op.create_check_constraint(
            "ck_purchases_total_math",
            "total_paise = taxable_paise + cgst_paise + sgst_paise + igst_paise",
        )
        batch_op.create_check_constraint(
            "ck_purchases_total_range",
            "total_paise >= 0 AND total_paise <= 1000000000000000",
        )
        batch_op.create_check_constraint(
            "ck_purchases_status", "status IN ('completed', 'voided')"
        )
        batch_op.create_check_constraint(
            "ck_purchases_void_state",
            "(status = 'completed' AND voided_at IS NULL) OR "
            "(status = 'voided' AND voided_at IS NOT NULL)",
        )

    _drop_checks("sale_items", _OLD_SALE_ITEM_CHECKS)
    with op.batch_alter_table("sale_items", schema=None) as batch_op:
        batch_op.create_check_constraint(
            "ck_sale_items_qty", "quantity > 0 AND quantity <= 1000000"
        )
        batch_op.create_check_constraint(
            "ck_sale_items_price",
            "unit_price_paise >= 0 AND unit_price_paise <= 99999999999",
        )
        batch_op.create_check_constraint(
            "ck_sale_items_line_math", "line_total_paise = quantity * unit_price_paise"
        )
        batch_op.create_check_constraint(
            "ck_sale_items_money_max",
            "line_total_paise >= 0 AND line_total_paise <= 1000000000000000",
        )
        batch_op.create_check_constraint(
            "ck_sale_items_discount",
            "discount_share_paise >= 0 AND discount_share_paise <= line_total_paise",
        )
        batch_op.create_check_constraint(
            "ck_sale_items_gst_rate", "gst_rate_bps >= 0 AND gst_rate_bps <= 10000"
        )
        batch_op.create_check_constraint(
            "ck_sale_items_tax_nonnegative",
            "taxable_paise >= 0 AND cgst_paise >= 0 AND sgst_paise >= 0 AND igst_paise >= 0",
        )

    _drop_checks("purchase_items", _OLD_PURCHASE_ITEM_CHECKS)
    with op.batch_alter_table("purchase_items", schema=None) as batch_op:
        batch_op.create_check_constraint(
            "ck_purchase_items_qty", "quantity > 0 AND quantity <= 1000000"
        )
        batch_op.create_check_constraint(
            "ck_purchase_items_cost",
            "unit_cost_paise >= 0 AND unit_cost_paise <= 99999999999",
        )
        batch_op.create_check_constraint(
            "ck_purchase_items_line_math", "line_total_paise = quantity * unit_cost_paise"
        )
        batch_op.create_check_constraint(
            "ck_purchase_items_money_max",
            "line_total_paise >= 0 AND line_total_paise <= 1000000000000000",
        )
        batch_op.create_check_constraint(
            "ck_purchase_items_gst_rate", "gst_rate_bps >= 0 AND gst_rate_bps <= 10000"
        )
        batch_op.create_check_constraint(
            "ck_purchase_items_tax_nonnegative",
            "taxable_paise >= 0 AND cgst_paise >= 0 AND sgst_paise >= 0 AND igst_paise >= 0",
        )

    _drop_checks("sales", _OLD_SALES_CHECKS)
    _create_sales_constraints()

    _drop_checks("stock_movements", _OLD_MOVEMENT_CHECKS)
    with op.batch_alter_table("stock_movements", schema=None) as batch_op:
        batch_op.create_check_constraint(
            "ck_movements_balance_range", "balance_after >= 0 AND balance_after <= 1000000000"
        )
        batch_op.create_check_constraint(
            "ck_movements_type",
            "movement_type IN ('opening','sale','purchase','adjustment','sale_void',"
            "'purchase_void','sales_return')",
        )
        batch_op.create_check_constraint(
            "ck_movements_reference",
            "(reference_type IS NULL AND reference_id IS NULL) OR "
            "(reference_type IN ('sale','purchase','sales_return') AND reference_id IS NOT NULL)",
        )


def downgrade():
    # Remove post-2.0 data tables only in dependency-safe order. Downgrade is
    # destructive for 2.0-only data, as expected for reversing this revision.
    for table in (
        "refunds", "payments", "sales_return_items", "sales_returns", "product_images",
        "inventory_balances", "tally_exports", "tally_ledger_mappings",
        "payment_webhook_events", "payment_configs", "login_attempts",
    ):
        op.drop_table(table)

    # ----- sales
    _drop_checks("sales", (
        "ck_sales_subtotal_range", "ck_sales_discount_within_subtotal", "ck_sales_taxable_math",
        "ck_sales_tax_nonnegative", "ck_sales_total_math", "ck_sales_total_range",
        "ck_sales_paid_range", "ck_sales_payment_status", "ck_sales_status", "ck_sales_void_state",
    ))
    with op.batch_alter_table("sales", schema=None) as batch_op:
        batch_op.drop_constraint("uq_sales_tenant_invoice_no", type_="unique")
        batch_op.drop_index(batch_op.f("ix_sales_tenant_id"))
        batch_op.drop_index("ix_sales_tenant_branch_date")
        batch_op.drop_index(batch_op.f("ix_sales_invoice_no"))
        batch_op.drop_index(batch_op.f("ix_sales_branch_id"))
        batch_op.drop_column("payment_status")
        batch_op.drop_column("amount_paid_paise")
        batch_op.drop_column("igst_paise")
        batch_op.drop_column("sgst_paise")
        batch_op.drop_column("cgst_paise")
        batch_op.drop_column("taxable_paise")
        batch_op.drop_column("place_of_supply")
        batch_op.drop_column("customer_state_code")
        batch_op.drop_column("customer_gstin")
        batch_op.drop_column("invoice_no")
        batch_op.drop_column("branch_id")
        batch_op.drop_column("tenant_id")
    with op.batch_alter_table("sales", schema=None) as batch_op:
        batch_op.create_check_constraint("ck_sales_void_state", "(status = 'completed' AND voided_at IS NULL) OR (status = 'voided' AND voided_at IS NOT NULL)")
        batch_op.create_check_constraint("ck_sales_status", "status IN ('completed', 'voided')")
        batch_op.create_check_constraint("ck_sales_money_integer", "subtotal_paise >= 0 AND discount_paise >= 0 AND total_paise >= 0")
        batch_op.create_check_constraint("ck_sales_discount_within_subtotal", "discount_paise <= subtotal_paise")
        batch_op.create_check_constraint("ck_sales_discount", "discount_paise >= 0")
        batch_op.create_check_constraint("ck_sales_subtotal_max", "subtotal_paise <= 1000000000000000")
        batch_op.create_check_constraint("ck_sales_subtotal", "subtotal_paise >= 0")
        batch_op.create_check_constraint("ck_sales_total_math", "total_paise = subtotal_paise - discount_paise")
        batch_op.create_check_constraint("ck_sales_total", "total_paise >= 0")

    # ----- sale_items
    _drop_checks("sale_items", (
        "ck_sale_items_qty", "ck_sale_items_price", "ck_sale_items_line_math",
        "ck_sale_items_money_max", "ck_sale_items_discount", "ck_sale_items_gst_rate",
        "ck_sale_items_tax_nonnegative",
    ))
    with op.batch_alter_table("sale_items", schema=None) as batch_op:
        batch_op.drop_constraint("fk_sale_items_variant", type_="foreignkey")
        batch_op.drop_column("igst_paise")
        batch_op.drop_column("sgst_paise")
        batch_op.drop_column("cgst_paise")
        batch_op.drop_column("taxable_paise")
        batch_op.drop_column("tax_inclusive")
        batch_op.drop_column("gst_rate_bps")
        batch_op.drop_column("discount_share_paise")
        batch_op.drop_column("hsn_code")
        batch_op.drop_column("variant_name")
        batch_op.drop_column("variant_id")
    with op.batch_alter_table("sale_items", schema=None) as batch_op:
        batch_op.create_check_constraint("ck_sale_items_integer", "quantity > 0 AND unit_price_paise >= 0 AND line_total_paise >= 0")
        batch_op.create_check_constraint("ck_sale_items_line_math", "line_total_paise = quantity * unit_price_paise")
        batch_op.create_check_constraint("ck_sale_items_qty", "quantity > 0 AND quantity <= 1000000")
        batch_op.create_check_constraint("ck_sale_items_money_max", "unit_price_paise <= 99999999999 AND line_total_paise <= 1000000000000000")
        batch_op.create_check_constraint("ck_sale_items_price", "unit_price_paise >= 0")

    # ----- purchases
    _drop_checks("purchases", (
        "ck_purchases_taxable_range", "ck_purchases_tax_nonnegative", "ck_purchases_total_math",
        "ck_purchases_total_range", "ck_purchases_status", "ck_purchases_void_state",
    ))
    with op.batch_alter_table("purchases", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_purchases_tenant_id"))
        batch_op.drop_index("ix_purchases_tenant_branch_date")
        batch_op.drop_index(batch_op.f("ix_purchases_branch_id"))
        batch_op.drop_column("itc_eligible")
        batch_op.drop_column("igst_paise")
        batch_op.drop_column("sgst_paise")
        batch_op.drop_column("cgst_paise")
        batch_op.drop_column("taxable_paise")
        batch_op.drop_column("place_of_supply")
        batch_op.drop_column("supplier_state_code")
        batch_op.drop_column("supplier_invoice_number")
        batch_op.drop_column("supplier_gstin")
        batch_op.drop_column("branch_id")
        batch_op.drop_column("tenant_id")
    with op.batch_alter_table("purchases", schema=None) as batch_op:
        batch_op.create_check_constraint("ck_purchases_void_state", "(status = 'completed' AND voided_at IS NULL) OR (status = 'voided' AND voided_at IS NOT NULL)")
        batch_op.create_check_constraint("ck_purchases_status", "status IN ('completed', 'voided')")
        batch_op.create_check_constraint("ck_purchases_total", "total_paise >= 0 AND total_paise <= 1000000000000000")

    # ----- purchase_items
    _drop_checks("purchase_items", (
        "ck_purchase_items_qty", "ck_purchase_items_cost", "ck_purchase_items_line_math",
        "ck_purchase_items_money_max", "ck_purchase_items_gst_rate",
        "ck_purchase_items_tax_nonnegative",
    ))
    with op.batch_alter_table("purchase_items", schema=None) as batch_op:
        batch_op.drop_constraint("fk_purchase_items_variant", type_="foreignkey")
        batch_op.drop_column("igst_paise")
        batch_op.drop_column("sgst_paise")
        batch_op.drop_column("cgst_paise")
        batch_op.drop_column("taxable_paise")
        batch_op.drop_column("tax_inclusive")
        batch_op.drop_column("gst_rate_bps")
        batch_op.drop_column("hsn_code")
        batch_op.drop_column("variant_name")
        batch_op.drop_column("variant_id")
    with op.batch_alter_table("purchase_items", schema=None) as batch_op:
        batch_op.create_check_constraint("ck_purchase_items_integer", "quantity > 0 AND unit_cost_paise >= 0 AND line_total_paise >= 0")
        batch_op.create_check_constraint("ck_purchase_items_line_math", "line_total_paise = quantity * unit_cost_paise")
        batch_op.create_check_constraint("ck_purchase_items_qty", "quantity > 0 AND quantity <= 1000000")
        batch_op.create_check_constraint("ck_purchase_items_money_max", "unit_cost_paise <= 99999999999 AND line_total_paise <= 1000000000000000")
        batch_op.create_check_constraint("ck_purchase_items_cost", "unit_cost_paise >= 0")

    # ----- products
    _drop_checks("products", (
        "ck_products_purchase_price", "ck_products_selling_price", "ck_products_stock_range",
        "ck_products_threshold_range", "ck_products_gst_rate", "ck_products_hsn_length",
    ))
    with op.batch_alter_table("products", schema=None) as batch_op:
        batch_op.drop_constraint("uq_products_tenant_sku", type_="unique")
        batch_op.drop_constraint("uq_products_tenant_barcode", type_="unique")
        batch_op.drop_index("ix_products_tenant_name_stock")
        batch_op.drop_index(batch_op.f("ix_products_tenant_id"))
        batch_op.drop_index(batch_op.f("ix_products_barcode"))
        batch_op.drop_index(batch_op.f("ix_products_sku"))
        batch_op.create_index(batch_op.f("ix_products_sku"), ["sku"], unique=True)
        batch_op.create_index(batch_op.f("ix_products_name_stock"), ["name", "current_stock"], unique=False)
        batch_op.drop_column("tax_inclusive")
        batch_op.drop_column("gst_rate_bps")
        batch_op.drop_column("hsn_code")
        batch_op.drop_column("barcode")
        batch_op.drop_column("tenant_id")
    with op.batch_alter_table("products", schema=None) as batch_op:
        batch_op.create_check_constraint("ck_products_threshold_bounded_integer", "low_stock_threshold >= 0 AND low_stock_threshold <= 1000000000")
        batch_op.create_check_constraint("ck_products_stock_integer", "current_stock >= 0")
        batch_op.create_check_constraint("ck_products_prices_bounded_integer", "purchase_price_paise >= 0 AND purchase_price_paise <= 99999999999 AND selling_price_paise >= 0 AND selling_price_paise <= 99999999999")
        batch_op.create_check_constraint("ck_products_stock_max", "current_stock <= 1000000000")
        batch_op.create_check_constraint("ck_products_stock_non_negative", "current_stock >= 0")
        batch_op.create_check_constraint("ck_products_threshold_non_negative", "low_stock_threshold >= 0")
        batch_op.create_check_constraint("ck_products_purchase_price", "purchase_price_paise >= 0")
        batch_op.create_check_constraint("ck_products_selling_price", "selling_price_paise >= 0")

    # ----- stock movements
    _drop_checks("stock_movements", (
        "ck_movements_balance_range", "ck_movements_type", "ck_movements_reference",
    ))
    with op.batch_alter_table("stock_movements", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_stock_movements_tenant_id"))
        batch_op.drop_index(batch_op.f("ix_stock_movements_branch_id"))
        batch_op.drop_index("ix_movements_tenant_branch_product")
        batch_op.drop_column("branch_id")
        batch_op.drop_column("tenant_id")
    with op.batch_alter_table("stock_movements", schema=None) as batch_op:
        batch_op.create_check_constraint("ck_movements_reference", "(reference_type IS NULL AND reference_id IS NULL) OR (reference_type IN ('sale','purchase') AND reference_id IS NOT NULL)")
        batch_op.create_check_constraint("ck_movements_type", "movement_type IN ('opening','sale','purchase','adjustment','sale_void','purchase_void')")
        batch_op.create_check_constraint("ck_movements_integer", "balance_after >= 0")
        batch_op.create_check_constraint("ck_movements_balance_max", "balance_after <= 1000000000")
        batch_op.create_check_constraint("ck_movements_balance_non_negative", "balance_after >= 0")

    # ----- users, business settings, audit, idempotency, expenses, categories
    with op.batch_alter_table("users", schema=None) as batch_op:
        batch_op.drop_constraint("ck_users_role", type_="check")
        batch_op.drop_index(batch_op.f("ix_users_tenant_id"))
        batch_op.drop_index(batch_op.f("ix_users_branch_id"))
        batch_op.alter_column("username", existing_type=sa.VARCHAR(length=80), type_=sa.VARCHAR(length=40), existing_nullable=False)
        batch_op.drop_column("recovery_codes_hash")
        batch_op.drop_column("mfa_secret_encrypted")
        batch_op.drop_column("mfa_enabled")
        batch_op.drop_column("is_active")
        batch_op.drop_column("role")
        batch_op.drop_column("branch_id")
        batch_op.drop_column("tenant_id")

    with op.batch_alter_table("business_settings", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_business_settings_tenant_id"))
        batch_op.drop_column("invoice_prefix")
        batch_op.drop_column("phone")
        batch_op.drop_column("address")
        batch_op.drop_column("state_code")
        batch_op.drop_column("gstin")
        batch_op.drop_column("tenant_id")

    with op.batch_alter_table("audit_events", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_audit_events_tenant_id"))
        batch_op.drop_index(batch_op.f("ix_audit_events_branch_id"))
        batch_op.alter_column("event_type", existing_type=sa.VARCHAR(length=60), type_=sa.VARCHAR(length=40), existing_nullable=False)
        batch_op.drop_column("ip_address")
        batch_op.drop_column("branch_id")
        batch_op.drop_column("tenant_id")

    with op.batch_alter_table("idempotency_records", schema=None) as batch_op:
        batch_op.drop_constraint("uq_idempotency_tenant_key", type_="unique")
        batch_op.drop_index(batch_op.f("ix_idempotency_records_tenant_id"))
        batch_op.drop_index(batch_op.f("ix_idempotency_records_key"))
        batch_op.create_index(batch_op.f("ix_idempotency_records_key"), ["key"], unique=True)
        batch_op.drop_column("tenant_id")

    with op.batch_alter_table("expenses", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_expenses_tenant_id"))
        batch_op.drop_index(batch_op.f("ix_expenses_branch_id"))
        batch_op.drop_column("branch_id")
        batch_op.drop_column("tenant_id")

    if op.get_bind().dialect.name == "sqlite":
        op.create_table(
            "categories_v1",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("name", sa.String(length=80).with_variant(sa.String(length=80, collation="NOCASE"), "sqlite"), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("name", name="uq_categories_name"),
        )
        op.execute("INSERT INTO categories_v1 (id, name, created_at) SELECT id, name, created_at FROM categories")
        op.drop_table("categories")
        op.rename_table("categories_v1", "categories")
    else:
        with op.batch_alter_table("categories", schema=None) as batch_op:
            batch_op.drop_constraint("uq_categories_tenant_name", type_="unique")
            batch_op.drop_index(batch_op.f("ix_categories_tenant_id"))
            batch_op.create_unique_constraint("uq_categories_name", ["name"])
            batch_op.drop_column("tenant_id")

    op.drop_table("product_variants")
    op.drop_table("branches")
    op.drop_table("tenants")
