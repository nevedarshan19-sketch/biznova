"""Sales (GST invoices), purchases (ITC), expenses, returns and refunds."""
from sqlalchemy import CheckConstraint, Index

from app.extensions import db
from app.models.base import TimestampMixin, utcnow

STATUS_COMPLETED = "completed"
STATUS_VOIDED = "voided"
STATUS_ACTIVE = "active"

PAYMENT_UNPAID = "unpaid"
PAYMENT_PARTIAL = "partial"
PAYMENT_PAID = "paid"
PAYMENT_STATUSES = (PAYMENT_UNPAID, PAYMENT_PARTIAL, PAYMENT_PAID)

REFUND_PENDING = "pending"
REFUND_PARTIAL = "partial"
REFUND_REFUNDED = "refunded"


class Sale(TimestampMixin, db.Model):
    __tablename__ = "sales"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, nullable=False, index=True, default=1, server_default="1")
    branch_id = db.Column(db.Integer, nullable=False, index=True, default=1, server_default="1")
    reference = db.Column(db.String(32), nullable=False, unique=True, index=True)
    invoice_no = db.Column(db.String(40), nullable=True, index=True)
    customer_name = db.Column(db.String(120), nullable=True)
    customer_gstin = db.Column(db.String(15), nullable=True)
    customer_state_code = db.Column(db.String(2), nullable=True)
    place_of_supply = db.Column(db.String(2), nullable=True)
    business_date = db.Column(db.Date, nullable=False, index=True)
    notes = db.Column(db.Text, nullable=True)
    subtotal_paise = db.Column(db.Integer, nullable=False)
    discount_paise = db.Column(db.Integer, nullable=False, default=0)
    taxable_paise = db.Column(db.Integer, nullable=False, default=0, server_default="0")
    cgst_paise = db.Column(db.Integer, nullable=False, default=0, server_default="0")
    sgst_paise = db.Column(db.Integer, nullable=False, default=0, server_default="0")
    igst_paise = db.Column(db.Integer, nullable=False, default=0, server_default="0")
    total_paise = db.Column(db.Integer, nullable=False)
    amount_paid_paise = db.Column(db.Integer, nullable=False, default=0, server_default="0")
    payment_status = db.Column(db.String(12), nullable=False, default=PAYMENT_UNPAID, server_default=PAYMENT_UNPAID)
    status = db.Column(db.String(12), nullable=False, default=STATUS_COMPLETED, index=True)
    voided_at = db.Column(db.DateTime, nullable=True)
    void_reason = db.Column(db.String(300), nullable=True)
    created_by = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)

    items = db.relationship("SaleItem", back_populates="sale", lazy="selectin")
    returns = db.relationship("SalesReturn", back_populates="sale", lazy="selectin")
    payments = db.relationship("Payment", back_populates="sale", lazy="selectin")

    __table_args__ = (
        db.UniqueConstraint("tenant_id", "invoice_no", name="uq_sales_tenant_invoice_no"),
        CheckConstraint("subtotal_paise >= 0 AND subtotal_paise <= 1000000000000000", name="ck_sales_subtotal_range"),
        CheckConstraint("discount_paise >= 0 AND discount_paise <= subtotal_paise", name="ck_sales_discount_within_subtotal"),
        CheckConstraint("taxable_paise >= 0 AND taxable_paise <= subtotal_paise - discount_paise", name="ck_sales_taxable_math"),
        CheckConstraint("cgst_paise >= 0 AND sgst_paise >= 0 AND igst_paise >= 0", name="ck_sales_tax_nonnegative"),
        CheckConstraint("total_paise = taxable_paise + cgst_paise + sgst_paise + igst_paise", name="ck_sales_total_math"),
        CheckConstraint("total_paise >= 0 AND total_paise <= 1000000000000000", name="ck_sales_total_range"),
        CheckConstraint("amount_paid_paise >= 0 AND amount_paid_paise <= total_paise", name="ck_sales_paid_range"),
        CheckConstraint("payment_status IN ('unpaid','partial','paid')", name="ck_sales_payment_status"),
        CheckConstraint("status IN ('completed', 'voided')", name="ck_sales_status"),
        CheckConstraint(
            "(status = 'completed' AND voided_at IS NULL) OR "
            "(status = 'voided' AND voided_at IS NOT NULL)",
            name="ck_sales_void_state",
        ),
        Index("ix_sales_status_date", "status", "business_date"),
        Index("ix_sales_tenant_branch_date", "tenant_id", "branch_id", "business_date"),
    )

    @property
    def is_voided(self) -> bool:
        return self.status == STATUS_VOIDED

    @property
    def balance_due_paise(self) -> int:
        return max(0, int(self.total_paise or 0) - int(self.amount_paid_paise or 0))


class SaleItem(db.Model):
    """Immutable snapshot of what was sold, including historical prices and GST."""

    __tablename__ = "sale_items"

    id = db.Column(db.Integer, primary_key=True)
    sale_id = db.Column(db.Integer, db.ForeignKey("sales.id", ondelete="RESTRICT"), nullable=False, index=True)
    product_id = db.Column(db.Integer, db.ForeignKey("products.id", ondelete="RESTRICT"), nullable=False, index=True)
    variant_id = db.Column(
        db.Integer,
        db.ForeignKey("product_variants.id", name="fk_sale_items_variant", ondelete="SET NULL"),
        nullable=True,
    )
    product_name = db.Column(db.String(160), nullable=False)
    variant_name = db.Column(db.String(120), nullable=True)
    sku = db.Column(db.String(40), nullable=False)
    hsn_code = db.Column(db.String(8), nullable=True)
    unit = db.Column(db.String(16), nullable=False)
    quantity = db.Column(db.Integer, nullable=False)
    unit_price_paise = db.Column(db.Integer, nullable=False)
    line_total_paise = db.Column(db.Integer, nullable=False)
    discount_share_paise = db.Column(db.Integer, nullable=False, default=0, server_default="0")
    gst_rate_bps = db.Column(db.Integer, nullable=False, default=0, server_default="0")
    tax_inclusive = db.Column(db.Boolean, nullable=False, default=False, server_default="0")
    taxable_paise = db.Column(db.Integer, nullable=False, default=0, server_default="0")
    cgst_paise = db.Column(db.Integer, nullable=False, default=0, server_default="0")
    sgst_paise = db.Column(db.Integer, nullable=False, default=0, server_default="0")
    igst_paise = db.Column(db.Integer, nullable=False, default=0, server_default="0")

    sale = db.relationship("Sale", back_populates="items")

    __table_args__ = (
        CheckConstraint("quantity > 0 AND quantity <= 1000000", name="ck_sale_items_qty"),
        CheckConstraint("unit_price_paise >= 0 AND unit_price_paise <= 99999999999", name="ck_sale_items_price"),
        CheckConstraint("line_total_paise = quantity * unit_price_paise", name="ck_sale_items_line_math"),
        CheckConstraint("line_total_paise >= 0 AND line_total_paise <= 1000000000000000", name="ck_sale_items_money_max"),
        CheckConstraint("discount_share_paise >= 0 AND discount_share_paise <= line_total_paise", name="ck_sale_items_discount"),
        CheckConstraint("gst_rate_bps >= 0 AND gst_rate_bps <= 10000", name="ck_sale_items_gst_rate"),
        CheckConstraint("taxable_paise >= 0 AND cgst_paise >= 0 AND sgst_paise >= 0 AND igst_paise >= 0", name="ck_sale_items_tax_nonnegative"),
    )


class Purchase(TimestampMixin, db.Model):
    __tablename__ = "purchases"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, nullable=False, index=True, default=1, server_default="1")
    branch_id = db.Column(db.Integer, nullable=False, index=True, default=1, server_default="1")
    reference = db.Column(db.String(32), nullable=False, unique=True, index=True)
    supplier_name = db.Column(db.String(120), nullable=True)
    supplier_gstin = db.Column(db.String(15), nullable=True)
    supplier_invoice_number = db.Column(db.String(40), nullable=True)
    supplier_state_code = db.Column(db.String(2), nullable=True)
    place_of_supply = db.Column(db.String(2), nullable=True)
    business_date = db.Column(db.Date, nullable=False, index=True)
    notes = db.Column(db.Text, nullable=True)
    taxable_paise = db.Column(db.Integer, nullable=False, default=0, server_default="0")
    cgst_paise = db.Column(db.Integer, nullable=False, default=0, server_default="0")
    sgst_paise = db.Column(db.Integer, nullable=False, default=0, server_default="0")
    igst_paise = db.Column(db.Integer, nullable=False, default=0, server_default="0")
    total_paise = db.Column(db.Integer, nullable=False)
    itc_eligible = db.Column(db.Boolean, nullable=False, default=True, server_default="1")
    status = db.Column(db.String(12), nullable=False, default=STATUS_COMPLETED, index=True)
    voided_at = db.Column(db.DateTime, nullable=True)
    void_reason = db.Column(db.String(300), nullable=True)
    created_by = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)

    items = db.relationship("PurchaseItem", back_populates="purchase", lazy="selectin")

    __table_args__ = (
        CheckConstraint("taxable_paise >= 0 AND taxable_paise <= 1000000000000000", name="ck_purchases_taxable_range"),
        CheckConstraint("cgst_paise >= 0 AND sgst_paise >= 0 AND igst_paise >= 0", name="ck_purchases_tax_nonnegative"),
        CheckConstraint("total_paise = taxable_paise + cgst_paise + sgst_paise + igst_paise", name="ck_purchases_total_math"),
        CheckConstraint("total_paise >= 0 AND total_paise <= 1000000000000000", name="ck_purchases_total_range"),
        CheckConstraint("status IN ('completed', 'voided')", name="ck_purchases_status"),
        CheckConstraint(
            "(status = 'completed' AND voided_at IS NULL) OR "
            "(status = 'voided' AND voided_at IS NOT NULL)",
            name="ck_purchases_void_state",
        ),
        Index("ix_purchases_status_date", "status", "business_date"),
        Index("ix_purchases_tenant_branch_date", "tenant_id", "branch_id", "business_date"),
    )

    @property
    def is_voided(self) -> bool:
        return self.status == STATUS_VOIDED


class PurchaseItem(db.Model):
    __tablename__ = "purchase_items"

    id = db.Column(db.Integer, primary_key=True)
    purchase_id = db.Column(
        db.Integer, db.ForeignKey("purchases.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    product_id = db.Column(db.Integer, db.ForeignKey("products.id", ondelete="RESTRICT"), nullable=False, index=True)
    variant_id = db.Column(
        db.Integer,
        db.ForeignKey("product_variants.id", name="fk_purchase_items_variant", ondelete="SET NULL"),
        nullable=True,
    )
    product_name = db.Column(db.String(160), nullable=False)
    variant_name = db.Column(db.String(120), nullable=True)
    sku = db.Column(db.String(40), nullable=False)
    hsn_code = db.Column(db.String(8), nullable=True)
    unit = db.Column(db.String(16), nullable=False)
    quantity = db.Column(db.Integer, nullable=False)
    unit_cost_paise = db.Column(db.Integer, nullable=False)
    line_total_paise = db.Column(db.Integer, nullable=False)
    gst_rate_bps = db.Column(db.Integer, nullable=False, default=0, server_default="0")
    tax_inclusive = db.Column(db.Boolean, nullable=False, default=False, server_default="0")
    taxable_paise = db.Column(db.Integer, nullable=False, default=0, server_default="0")
    cgst_paise = db.Column(db.Integer, nullable=False, default=0, server_default="0")
    sgst_paise = db.Column(db.Integer, nullable=False, default=0, server_default="0")
    igst_paise = db.Column(db.Integer, nullable=False, default=0, server_default="0")

    purchase = db.relationship("Purchase", back_populates="items")

    __table_args__ = (
        CheckConstraint("quantity > 0 AND quantity <= 1000000", name="ck_purchase_items_qty"),
        CheckConstraint("unit_cost_paise >= 0 AND unit_cost_paise <= 99999999999", name="ck_purchase_items_cost"),
        CheckConstraint("line_total_paise = quantity * unit_cost_paise", name="ck_purchase_items_line_math"),
        CheckConstraint("line_total_paise >= 0 AND line_total_paise <= 1000000000000000", name="ck_purchase_items_money_max"),
        CheckConstraint("gst_rate_bps >= 0 AND gst_rate_bps <= 10000", name="ck_purchase_items_gst_rate"),
        CheckConstraint("taxable_paise >= 0 AND cgst_paise >= 0 AND sgst_paise >= 0 AND igst_paise >= 0", name="ck_purchase_items_tax_nonnegative"),
    )


class Expense(TimestampMixin, db.Model):
    __tablename__ = "expenses"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, nullable=False, index=True, default=1, server_default="1")
    branch_id = db.Column(db.Integer, nullable=False, index=True, default=1, server_default="1")
    category = db.Column(db.String(60), nullable=False, index=True)
    amount_paise = db.Column(db.Integer, nullable=False)
    business_date = db.Column(db.Date, nullable=False, index=True)
    payment_method = db.Column(db.String(40), nullable=True)
    description = db.Column(db.String(300), nullable=True)
    status = db.Column(db.String(12), nullable=False, default=STATUS_ACTIVE, index=True)
    updated_at = db.Column(db.DateTime, nullable=False, default=utcnow, onupdate=utcnow)
    voided_at = db.Column(db.DateTime, nullable=True)
    void_reason = db.Column(db.String(300), nullable=True)
    created_by = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)

    __table_args__ = (
        CheckConstraint("amount_paise > 0 AND amount_paise <= 1000000000000000", name="ck_expenses_amount"),
        CheckConstraint("status IN ('active', 'voided')", name="ck_expenses_status"),
        CheckConstraint(
            "(status = 'active' AND voided_at IS NULL) OR "
            "(status = 'voided' AND voided_at IS NOT NULL)",
            name="ck_expenses_void_state",
        ),
        Index("ix_expenses_status_date", "status", "business_date"),
    )

    @property
    def is_voided(self) -> bool:
        return self.status == STATUS_VOIDED


class SalesReturn(TimestampMixin, db.Model):
    """Credit note for a full or partial return against one original sale."""

    __tablename__ = "sales_returns"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, nullable=False, index=True, default=1, server_default="1")
    branch_id = db.Column(db.Integer, nullable=False, index=True, default=1, server_default="1")
    sale_id = db.Column(db.Integer, db.ForeignKey("sales.id", ondelete="RESTRICT"), nullable=False, index=True)
    credit_note_no = db.Column(db.String(40), nullable=False)
    business_date = db.Column(db.Date, nullable=False, index=True)
    reason = db.Column(db.String(300), nullable=False)
    taxable_paise = db.Column(db.Integer, nullable=False, default=0)
    cgst_paise = db.Column(db.Integer, nullable=False, default=0)
    sgst_paise = db.Column(db.Integer, nullable=False, default=0)
    igst_paise = db.Column(db.Integer, nullable=False, default=0)
    total_paise = db.Column(db.Integer, nullable=False, default=0)
    refund_status = db.Column(db.String(12), nullable=False, default=REFUND_PENDING, server_default=REFUND_PENDING)
    amount_refunded_paise = db.Column(db.Integer, nullable=False, default=0, server_default="0")
    created_by = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)

    sale = db.relationship("Sale", back_populates="returns")
    items = db.relationship("SalesReturnItem", back_populates="sales_return", lazy="selectin", cascade="all, delete-orphan")
    refunds = db.relationship("Refund", back_populates="sales_return", lazy="selectin")

    __table_args__ = (
        db.UniqueConstraint("tenant_id", "credit_note_no", name="uq_sales_returns_tenant_credit_note"),
        CheckConstraint("taxable_paise >= 0 AND cgst_paise >= 0 AND sgst_paise >= 0 AND igst_paise >= 0", name="ck_sales_returns_tax"),
        CheckConstraint("total_paise = taxable_paise + cgst_paise + sgst_paise + igst_paise", name="ck_sales_returns_total_math"),
        CheckConstraint("refund_status IN ('pending','partial','refunded')", name="ck_sales_returns_refund_status"),
        CheckConstraint("amount_refunded_paise >= 0 AND amount_refunded_paise <= total_paise", name="ck_sales_returns_refund_range"),
    )


class SalesReturnItem(db.Model):
    __tablename__ = "sales_return_items"

    id = db.Column(db.Integer, primary_key=True)
    return_id = db.Column(db.Integer, db.ForeignKey("sales_returns.id", ondelete="CASCADE"), nullable=False, index=True)
    sale_item_id = db.Column(db.Integer, db.ForeignKey("sale_items.id", ondelete="RESTRICT"), nullable=False, index=True)
    product_id = db.Column(db.Integer, db.ForeignKey("products.id", ondelete="RESTRICT"), nullable=False, index=True)
    product_name = db.Column(db.String(160), nullable=False)
    sku = db.Column(db.String(40), nullable=False)
    hsn_code = db.Column(db.String(8), nullable=True)
    unit = db.Column(db.String(16), nullable=False)
    quantity = db.Column(db.Integer, nullable=False)
    gst_rate_bps = db.Column(db.Integer, nullable=False, default=0)
    taxable_paise = db.Column(db.Integer, nullable=False, default=0)
    cgst_paise = db.Column(db.Integer, nullable=False, default=0)
    sgst_paise = db.Column(db.Integer, nullable=False, default=0)
    igst_paise = db.Column(db.Integer, nullable=False, default=0)

    sales_return = db.relationship("SalesReturn", back_populates="items")

    __table_args__ = (
        CheckConstraint("quantity > 0 AND quantity <= 1000000", name="ck_sales_return_items_qty"),
        CheckConstraint("taxable_paise >= 0 AND cgst_paise >= 0 AND sgst_paise >= 0 AND igst_paise >= 0", name="ck_sales_return_items_tax"),
    )
