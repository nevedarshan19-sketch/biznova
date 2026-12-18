"""Catalog, variants, product images, branches' inventory and stock ledger."""
from sqlalchemy import Index

from app.extensions import db
from app.models.base import TimestampMixin, utcnow

MOVEMENT_OPENING = "opening"
MOVEMENT_SALE = "sale"
MOVEMENT_PURCHASE = "purchase"
MOVEMENT_ADJUSTMENT = "adjustment"
MOVEMENT_SALE_VOID = "sale_void"
MOVEMENT_PURCHASE_VOID = "purchase_void"
MOVEMENT_SALE_RETURN = "sales_return"

MOVEMENT_TYPES = (
    MOVEMENT_OPENING,
    MOVEMENT_SALE,
    MOVEMENT_PURCHASE,
    MOVEMENT_ADJUSTMENT,
    MOVEMENT_SALE_VOID,
    MOVEMENT_PURCHASE_VOID,
    MOVEMENT_SALE_RETURN,
)


class Category(TimestampMixin, db.Model):
    __tablename__ = "categories"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, nullable=False, index=True, default=1, server_default="1")
    name = db.Column(
        db.String(80).with_variant(db.String(80, collation="NOCASE"), "sqlite"),
        nullable=False,
    )

    __table_args__ = (
        db.UniqueConstraint("tenant_id", "name", name="uq_categories_tenant_name"),
    )


class Product(TimestampMixin, db.Model):
    __tablename__ = "products"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, nullable=False, index=True, default=1, server_default="1")
    sku = db.Column(db.String(40), nullable=False, index=True)
    barcode = db.Column(db.String(64), nullable=True, index=True)
    name = db.Column(db.String(160), nullable=False, index=True)
    category_id = db.Column(db.Integer, db.ForeignKey("categories.id"), nullable=True, index=True)
    unit = db.Column(db.String(16), nullable=False, default="pc")
    purchase_price_paise = db.Column(db.Integer, nullable=False, default=0)
    selling_price_paise = db.Column(db.Integer, nullable=False, default=0)
    current_stock = db.Column(db.Integer, nullable=False, default=0)
    low_stock_threshold = db.Column(db.Integer, nullable=False, default=0)
    description = db.Column(db.Text, nullable=True)
    is_archived = db.Column(db.Boolean, nullable=False, default=False, index=True)
    hsn_code = db.Column(db.String(8), nullable=True)
    gst_rate_bps = db.Column(db.Integer, nullable=False, default=0, server_default="0")
    tax_inclusive = db.Column(db.Boolean, nullable=False, default=False, server_default="0")
    updated_at = db.Column(db.DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    category = db.relationship("Category", lazy="joined")
    movements = db.relationship("StockMovement", back_populates="product", lazy="dynamic")
    variants = db.relationship(
        "ProductVariant", back_populates="product", cascade="all, delete-orphan", lazy="selectin",
    )
    images = db.relationship(
        "ProductImage", back_populates="product", cascade="all, delete-orphan",
        lazy="selectin", order_by="ProductImage.sort_order, ProductImage.id",
    )

    @property
    def primary_image(self):
        """Primary catalog image, falling back to the first ordered image."""
        for image in self.images:
            if image.is_primary:
                return image
        return self.images[0] if self.images else None

    __table_args__ = (
        db.UniqueConstraint("tenant_id", "sku", name="uq_products_tenant_sku"),
        db.UniqueConstraint("tenant_id", "barcode", name="uq_products_tenant_barcode"),
        db.CheckConstraint("purchase_price_paise >= 0 AND purchase_price_paise <= 99999999999", name="ck_products_purchase_price"),
        db.CheckConstraint("selling_price_paise >= 0 AND selling_price_paise <= 99999999999", name="ck_products_selling_price"),
        db.CheckConstraint("current_stock >= 0 AND current_stock <= 1000000000", name="ck_products_stock_range"),
        db.CheckConstraint("low_stock_threshold >= 0 AND low_stock_threshold <= 1000000000", name="ck_products_threshold_range"),
        db.CheckConstraint("gst_rate_bps >= 0 AND gst_rate_bps <= 10000", name="ck_products_gst_rate"),
        db.CheckConstraint("hsn_code IS NULL OR (length(hsn_code) BETWEEN 4 AND 8)", name="ck_products_hsn_length"),
        Index("ix_products_tenant_name_stock", "tenant_id", "name", "current_stock"),
    )


class ProductVariant(TimestampMixin, db.Model):
    """Variant-level identity and price overrides.

    Inventory is tracked at product level in this release, so variants share the
    product's branch stock while carrying distinct SKU/barcode/prices.
    """

    __tablename__ = "product_variants"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, nullable=False, index=True, default=1, server_default="1")
    product_id = db.Column(db.Integer, db.ForeignKey("products.id", ondelete="CASCADE"), nullable=False, index=True)
    name = db.Column(db.String(120), nullable=False)
    sku = db.Column(db.String(40), nullable=False)
    barcode = db.Column(db.String(64), nullable=True)
    purchase_price_paise = db.Column(db.Integer, nullable=True)
    selling_price_paise = db.Column(db.Integer, nullable=True)
    gst_rate_bps = db.Column(db.Integer, nullable=True)
    tax_inclusive = db.Column(db.Boolean, nullable=True)
    is_active = db.Column(db.Boolean, nullable=False, default=True)

    product = db.relationship("Product", back_populates="variants")

    __table_args__ = (
        db.UniqueConstraint("tenant_id", "sku", name="uq_variants_tenant_sku"),
        db.UniqueConstraint("tenant_id", "barcode", name="uq_variants_tenant_barcode"),
        db.CheckConstraint("purchase_price_paise IS NULL OR (purchase_price_paise >= 0 AND purchase_price_paise <= 99999999999)", name="ck_variants_purchase_price"),
        db.CheckConstraint("selling_price_paise IS NULL OR (selling_price_paise >= 0 AND selling_price_paise <= 99999999999)", name="ck_variants_selling_price"),
        db.CheckConstraint("gst_rate_bps IS NULL OR (gst_rate_bps >= 0 AND gst_rate_bps <= 10000)", name="ck_variants_gst_rate"),
    )


class ProductImage(TimestampMixin, db.Model):
    __tablename__ = "product_images"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, nullable=False, index=True, default=1, server_default="1")
    product_id = db.Column(db.Integer, db.ForeignKey("products.id", ondelete="CASCADE"), nullable=False, index=True)
    storage_key = db.Column(db.String(300), nullable=False, unique=True)
    thumbnail_key = db.Column(db.String(300), nullable=True)
    original_name = db.Column(db.String(160), nullable=True)
    content_type = db.Column(db.String(32), nullable=False, default="image/jpeg")
    size_bytes = db.Column(db.Integer, nullable=False, default=0)
    width = db.Column(db.Integer, nullable=False, default=0)
    height = db.Column(db.Integer, nullable=False, default=0)
    sha256 = db.Column(db.String(64), nullable=False)
    sort_order = db.Column(db.Integer, nullable=False, default=0)
    is_primary = db.Column(db.Boolean, nullable=False, default=False)
    created_by = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)

    product = db.relationship("Product", back_populates="images")

    __table_args__ = (
        db.CheckConstraint("size_bytes >= 0 AND size_bytes <= 5242880", name="ck_product_images_size"),
        db.CheckConstraint("width >= 0 AND height >= 0", name="ck_product_images_dimensions"),
        Index("ix_product_images_tenant_product", "tenant_id", "product_id"),
    )


class InventoryBalance(db.Model):
    """Per-branch on-hand stock; Product.current_stock remains the tenant total."""

    __tablename__ = "inventory_balances"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, nullable=False, index=True, default=1, server_default="1")
    branch_id = db.Column(db.Integer, nullable=False, index=True, default=1, server_default="1")
    product_id = db.Column(db.Integer, db.ForeignKey("products.id"), nullable=False, index=True)
    current_stock = db.Column(db.Integer, nullable=False, default=0)
    updated_at = db.Column(db.DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    __table_args__ = (
        db.UniqueConstraint("tenant_id", "branch_id", "product_id", name="uq_inventory_balances_scope"),
        db.CheckConstraint("current_stock >= 0 AND current_stock <= 1000000000", name="ck_inventory_balances_stock_range"),
    )


class StockMovement(db.Model):
    """Append-only ledger of every stock change, scoped by branch."""

    __tablename__ = "stock_movements"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, nullable=False, index=True, default=1, server_default="1")
    branch_id = db.Column(db.Integer, nullable=False, index=True, default=1, server_default="1")
    product_id = db.Column(db.Integer, db.ForeignKey("products.id"), nullable=False, index=True)
    quantity_change = db.Column(db.Integer, nullable=False)
    movement_type = db.Column(db.String(24), nullable=False, index=True)
    reference_type = db.Column(db.String(16), nullable=True)
    reference_id = db.Column(db.Integer, nullable=True)
    reason = db.Column(db.String(300), nullable=True)
    balance_after = db.Column(db.Integer, nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow, index=True)

    product = db.relationship("Product", back_populates="movements")

    __table_args__ = (
        db.CheckConstraint("balance_after >= 0 AND balance_after <= 1000000000", name="ck_movements_balance_range"),
        db.CheckConstraint(
            "movement_type IN ('opening','sale','purchase','adjustment','sale_void','purchase_void','sales_return')",
            name="ck_movements_type",
        ),
        db.CheckConstraint(
            "(reference_type IS NULL AND reference_id IS NULL) OR "
            "(reference_type IN ('sale','purchase','sales_return') AND reference_id IS NOT NULL)",
            name="ck_movements_reference",
        ),
        Index("ix_movements_ref", "reference_type", "reference_id"),
        Index("ix_movements_tenant_branch_product", "tenant_id", "branch_id", "product_id"),
    )


class StockSnapshot:
    """Read-only helper used by templates for stock status badges."""

    @staticmethod
    def status_for(product: Product, stock: int | None = None) -> str:
        amount = product.current_stock if stock is None else stock
        if amount <= 0:
            return "out"
        if amount <= product.low_stock_threshold:
            return "low"
        return "in"
