"""Product, variant and category operations (tenant scoped, GST ready)."""
import re

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.extensions import db
from app.models import Category, Product, ProductVariant
from app.services import audit, gst, inventory, tenancy
from app.services.errors import (
    ConflictError, FormValidator, NotFoundError, StockConflictError, ValidationError,
)
from app.services.money import MAX_STOCK, MAX_UNIT_PRICE_PAISE, parse_product_id
from app.services.transactions import atomic_write, fresh_entity

_SKU_RE = re.compile(r"^[A-Z0-9][A-Z0-9._/-]{0,39}$")
_BARCODE_RE = re.compile(r"^[A-Za-z0-9._/-]{4,64}$")


def normalize_sku(raw: str) -> str:
    return " ".join((raw or "").split()).upper()


def normalize_barcode(raw: str | None) -> str | None:
    text = "".join((raw or "").split()).upper()
    if not text:
        return None
    if not _BARCODE_RE.fullmatch(text):
        raise ValueError("Barcode must be 4 to 64 letters, digits, dots, dashes, slashes or underscores.")
    return text


def get_or_create_category(name: str) -> Category:
    name = (name or "").strip()
    if not name or len(name) > 80:
        raise ValidationError("Category must contain 1 to 80 characters.")
    tenant_id = tenancy.current_tenant_id()
    category = db.session.execute(
        select(Category).where(
            Category.tenant_id == tenant_id,
            db.func.lower(Category.name) == name.lower(),
        )
    ).scalars().first()
    if category is None:
        category = Category(tenant_id=tenant_id, name=name)
        db.session.add(category)
        db.session.flush()
    return category


def _validate_base(validator: FormValidator, *, include_opening: bool) -> dict:
    sku_raw = validator.text("sku", "SKU", required=True, max_len=40)
    sku = normalize_sku(sku_raw)
    if sku and not _SKU_RE.match(sku):
        validator.errors.setdefault(
            "sku", "Use letters, numbers, dots, dashes, slashes or underscores (max 40)."
        )
    name = validator.text("name", "Product name", required=True, max_len=160)
    category = validator.text("category", "Category", required=False, max_len=80, default="General") or "General"
    unit = validator.text("unit", "Unit", required=False, max_len=16, default="pc") or "pc"
    purchase_price = validator.money("purchase_price", "Default purchase price", required=False, allow_blank=True, default=0)
    selling_price = validator.money("selling_price", "Selling price", required=False, allow_blank=True, default=0)
    threshold = validator.integer(
        "low_stock_threshold", "Low-stock threshold", required=False, minimum=0,
        maximum=MAX_STOCK, default=0,
    )
    description = validator.text("description", "Description", required=False, max_len=1000)
    barcode_raw = validator.text("barcode", "Barcode", required=False, max_len=64)
    barcode = None
    if barcode_raw:
        try:
            barcode = normalize_barcode(barcode_raw)
        except ValueError as exc:
            validator.errors.setdefault("barcode", str(exc))
    hsn_raw = validator.text("hsn_code", "HSN/SAC", required=False, max_len=8)
    hsn = None
    if hsn_raw:
        try:
            hsn = gst.normalize_hsn(hsn_raw)
        except ValueError as exc:
            validator.errors.setdefault("hsn_code", str(exc))
    gst_raw = validator.text("gst_rate", "GST rate", required=False, max_len=6, default="0") or "0"
    gst_bps = 0
    try:
        gst_bps = gst.parse_gst_rate_bps(gst_raw)
    except ValueError as exc:
        validator.errors.setdefault("gst_rate", str(exc))
    tax_inclusive = str(validator.form.get("tax_inclusive", "")).lower() in ("1", "true", "on", "yes")
    opening = 0
    if include_opening:
        opening = validator.integer(
            "opening_stock", "Opening stock", required=False, minimum=0, maximum=MAX_STOCK, default=0,
        )
    validator.raise_if_errors()
    return {
        "sku": sku,
        "barcode": barcode,
        "name": name,
        "category": category,
        "unit": unit,
        "purchase_price_paise": purchase_price or 0,
        "selling_price_paise": selling_price or 0,
        "low_stock_threshold": threshold or 0,
        "description": description or None,
        "hsn_code": hsn,
        "gst_rate_bps": gst_bps,
        "tax_inclusive": tax_inclusive,
        "opening_stock": opening or 0,
    }


def _check_unique(sku: str, barcode: str | None, exclude_id: int | None = None) -> None:
    tenant_id = tenancy.current_tenant_id()
    stmt = select(Product.id).where(Product.tenant_id == tenant_id, Product.sku == sku)
    if exclude_id:
        stmt = stmt.where(Product.id != exclude_id)
    if db.session.execute(stmt).scalar_one_or_none():
        raise ValidationError("That SKU already exists.", {"sku": "That SKU already exists."})
    if barcode:
        stmt = select(Product.id).where(Product.tenant_id == tenant_id, Product.barcode == barcode)
        if exclude_id:
            stmt = stmt.where(Product.id != exclude_id)
        if db.session.execute(stmt).scalar_one_or_none():
            raise ValidationError("That barcode is already assigned.", {"barcode": "That barcode is already assigned to another product."})
        variant = db.session.scalar(select(ProductVariant.id).where(
            ProductVariant.tenant_id == tenant_id, ProductVariant.barcode == barcode
        ))
        if variant:
            raise ValidationError("That barcode is already assigned.", {"barcode": "That barcode is already assigned to a variant."})


@atomic_write
def create_product(form, user_id: int | None) -> Product:
    validator = FormValidator(form)
    data = _validate_base(validator, include_opening=True)
    _check_unique(data["sku"], data["barcode"])
    category = get_or_create_category(data["category"])
    product = Product(
        tenant_id=tenancy.current_tenant_id(),
        sku=data["sku"], barcode=data["barcode"], name=data["name"], category_id=category.id,
        unit=data["unit"], purchase_price_paise=data["purchase_price_paise"],
        selling_price_paise=data["selling_price_paise"], current_stock=data["opening_stock"],
        low_stock_threshold=data["low_stock_threshold"], description=data["description"],
        hsn_code=data["hsn_code"], gst_rate_bps=data["gst_rate_bps"],
        tax_inclusive=data["tax_inclusive"],
    )
    db.session.add(product)
    try:
        db.session.flush()
    except IntegrityError:
        db.session.rollback()
        raise ValidationError("That SKU or barcode already exists.", {"sku": "Check the SKU and barcode are unique."})
    inventory.opening_movement(product, data["opening_stock"])
    audit.log_event(
        "product.created", "product", product.id,
        f"Created product {product.sku} with opening stock {data['opening_stock']}",
        details={"sku": product.sku, "opening_stock": data["opening_stock"]},
        user_id=user_id,
    )
    try:
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
    return product


@atomic_write
def update_product(product: Product, form, user_id: int | None) -> Product:
    product = fresh_entity(product, Product)
    if product.tenant_id != tenancy.current_tenant_id():
        raise NotFoundError("Product not found.")
    if product.is_archived:
        raise ConflictError("Restore this product before editing it.")
    validator = FormValidator(form)
    data = _validate_base(validator, include_opening=False)
    _check_unique(data["sku"], data["barcode"], exclude_id=product.id)
    category = get_or_create_category(data["category"])
    before = {"sku": product.sku, "name": product.name, "selling_price_paise": product.selling_price_paise}
    product.sku = data["sku"]
    product.barcode = data["barcode"]
    product.name = data["name"]
    product.category_id = category.id
    product.unit = data["unit"]
    product.purchase_price_paise = data["purchase_price_paise"]
    product.selling_price_paise = data["selling_price_paise"]
    product.low_stock_threshold = data["low_stock_threshold"]
    product.description = data["description"]
    product.hsn_code = data["hsn_code"]
    product.gst_rate_bps = data["gst_rate_bps"]
    product.tax_inclusive = data["tax_inclusive"]
    audit.log_event(
        "product.updated", "product", product.id, f"Updated product {product.sku}",
        details={"before": before, "after": {**data, "opening_stock": None}}, user_id=user_id,
    )
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        raise ValidationError("That SKU or barcode already exists.", {"sku": "Check the SKU and barcode are unique."})
    return product


@atomic_write
def set_archived(product: Product, archived: bool, user_id: int | None) -> Product:
    product = fresh_entity(product, Product)
    if product.tenant_id != tenancy.current_tenant_id():
        raise NotFoundError("Product not found.")
    if product.is_archived == archived:
        raise ConflictError("Product is already in that state.")
    product.is_archived = archived
    audit.log_event(
        "product.archived" if archived else "product.restored", "product", product.id,
        f"{'Archived' if archived else 'Restored'} product {product.sku}", user_id=user_id,
    )
    db.session.commit()
    return product


@atomic_write
def adjust_stock(product: Product, form, user_id: int | None) -> Product:
    product = fresh_entity(product, Product)
    if product.tenant_id != tenancy.current_tenant_id():
        raise NotFoundError("Product not found.")
    if product.is_archived:
        raise ConflictError("Restore this product before adjusting stock.")
    validator = FormValidator(form)
    new_stock = validator.integer("new_stock", "New stock quantity", required=True, minimum=0, maximum=MAX_STOCK)
    expected_stock = validator.integer("expected_stock", "Original stock quantity", required=True, minimum=0, maximum=MAX_STOCK)
    reason = validator.text("reason", "Reason", required=True, max_len=300)
    if reason and len(reason) < 3:
        validator.errors.setdefault("reason", "Please give a short reason (3+ characters).")
    validator.raise_if_errors()
    before = product.current_stock
    if expected_stock != before:
        raise StockConflictError(
            "Stock changed since this form was loaded. Reload the product and try again.",
            {"expected_stock": f"Stock is now {before}. Reload before adjusting it."},
        )
    inventory.set_absolute_stock(product, new_stock, reason)
    audit.log_event(
        "stock.adjusted", "product", product.id,
        f"Adjusted stock for {product.sku}: {before} -> {new_stock}",
        details={"before": before, "after": new_stock, "reason": reason}, user_id=user_id,
    )
    try:
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
    return product


def get_product_or_404(product_id: int) -> Product:
    try:
        product_id = parse_product_id(product_id)
    except ValueError:
        raise NotFoundError("Product not found.") from None
    product = db.session.get(Product, product_id)
    if product is None or product.tenant_id != tenancy.current_tenant_id():
        raise NotFoundError("Product not found.")
    return product


@atomic_write
def create_variant(product: Product, form, user_id: int | None) -> ProductVariant:
    product = fresh_entity(product, Product)
    if product.tenant_id != tenancy.current_tenant_id():
        raise NotFoundError("Product not found.")
    validator = FormValidator(form)
    name = validator.text("name", "Variant name", required=True, max_len=120)
    sku = normalize_sku(validator.text("sku", "Variant SKU", required=True, max_len=40))
    if sku and not _SKU_RE.match(sku):
        validator.errors.setdefault("sku", "Use letters, numbers, dots, dashes, slashes or underscores.")
    barcode_raw = validator.text("barcode", "Barcode", required=False, max_len=64)
    barcode = None
    if barcode_raw:
        try:
            barcode = normalize_barcode(barcode_raw)
        except ValueError as exc:
            validator.errors.setdefault("barcode", str(exc))
    selling = validator.money("selling_price", "Variant selling price", required=False, allow_blank=True, default=None)
    purchase = validator.money("purchase_price", "Variant purchase price", required=False, allow_blank=True, default=None)
    gst_raw = validator.text("gst_rate", "GST rate", required=False, max_len=6, default="")
    gst_bps = None
    if gst_raw:
        try:
            gst_bps = gst.parse_gst_rate_bps(gst_raw)
        except ValueError as exc:
            validator.errors.setdefault("gst_rate", str(exc))
    validator.raise_if_errors()
    tenant_id = tenancy.current_tenant_id()
    duplicate = db.session.scalar(select(ProductVariant.id).where(
        ProductVariant.tenant_id == tenant_id, ProductVariant.sku == sku
    ))
    if duplicate:
        raise ValidationError("That variant SKU already exists.", {"sku": "That SKU already exists."})
    if barcode and (
        db.session.scalar(select(ProductVariant.id).where(ProductVariant.tenant_id == tenant_id, ProductVariant.barcode == barcode))
        or db.session.scalar(select(Product.id).where(Product.tenant_id == tenant_id, Product.barcode == barcode))
    ):
        raise ValidationError("That barcode is already assigned.", {"barcode": "That barcode is already assigned."})
    variant = ProductVariant(
        tenant_id=tenant_id, product_id=product.id, name=name, sku=sku, barcode=barcode,
        selling_price_paise=selling, purchase_price_paise=purchase, gst_rate_bps=gst_bps,
    )
    db.session.add(variant)
    db.session.flush()
    audit.log_event("variant.created", "product", product.id, f"Added variant {name} to {product.sku}", user_id=user_id)
    db.session.commit()
    return variant


@atomic_write
def set_variant_active(variant: ProductVariant, active: bool, user_id: int | None) -> ProductVariant:
    variant = fresh_entity(variant, ProductVariant)
    if variant.tenant_id != tenancy.current_tenant_id():
        raise NotFoundError("Variant not found.")
    variant.is_active = active
    audit.log_event(
        "variant.updated", "product", variant.product_id,
        f"{'Activated' if active else 'Deactivated'} variant {variant.name}", user_id=user_id,
    )
    db.session.commit()
    return variant


def get_variant_or_404(variant_id: int) -> ProductVariant:
    variant = db.session.get(ProductVariant, variant_id)
    if variant is None or variant.tenant_id != tenancy.current_tenant_id():
        raise NotFoundError("Variant not found.")
    return variant


def search_products(term: str, limit: int = 20) -> list[dict]:
    """Tenant-scoped catalogue search by name, SKU or barcode."""
    tenant_id = tenancy.current_tenant_id()
    term = (term or "").strip()[:80]
    stmt = select(Product).where(Product.tenant_id == tenant_id, Product.is_archived.is_(False))
    if term:
        like = f"%{term}%"
        stmt = stmt.where(
            Product.name.ilike(like) | Product.sku.ilike(like) | Product.barcode.ilike(like)
        )
    products = db.session.scalars(stmt.order_by(Product.name).limit(limit)).all()
    return [
        {
            "id": p.id, "name": p.name, "sku": p.sku, "barcode": p.barcode,
            "price_paise": p.selling_price_paise, "gst_rate_bps": p.gst_rate_bps,
            "current_stock": p.current_stock, "unit": p.unit,
            "image_url": f"/products/media/{next((i.id for i in p.images if i.is_primary), p.images[0].id)}/thumb" if p.images else None,
            "variants": [
                {"id": v.id, "name": v.name, "sku": v.sku, "barcode": v.barcode,
                 "price_paise": v.selling_price_paise if v.selling_price_paise is not None else p.selling_price_paise}
                for v in p.variants if v.is_active
            ],
        }
        for p in products
    ]
