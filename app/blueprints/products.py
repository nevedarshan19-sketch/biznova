import io

from flask import Blueprint, flash, g, redirect, render_template, request, send_file
from sqlalchemy import func, or_, select

from app.blueprints.common import attempt, page_number, search_term
from app.blueprints.guards import active_required
from app.extensions import db
from app.models import AuditEvent, Category, InventoryBalance, Product, ProductImage, ProductVariant, StockMovement
from app.security import login_required
from app.services import business_types, product_images, products, tenancy
from app.services.errors import ConflictError, ServiceError, ValidationError
from app.services.money import money_input
from app.services.permissions import permission_required

bp = Blueprint("products", __name__, url_prefix="/products")

SORT_OPTIONS = {
    "name": ("Name (A–Z)", (Product.name.asc(), Product.id.asc())),
    "name_desc": ("Name (Z–A)", (Product.name.desc(), Product.id.desc())),
    "sku": ("SKU", (Product.sku.asc(), Product.id.asc())),
    "price": ("Selling price: low to high", (Product.selling_price_paise.asc(), Product.id.asc())),
    "price_desc": ("Selling price: high to low", (Product.selling_price_paise.desc(), Product.id.asc())),
    "stock": ("Stock: low to high", (Product.current_stock.asc(), Product.id.asc())),
    "stock_desc": ("Stock: high to low", (Product.current_stock.desc(), Product.id.asc())),
    "newest": ("Newest first", (Product.created_at.desc(), Product.id.desc())),
}


def _categories():
    return db.session.scalars(
        select(Category).where(Category.tenant_id == tenancy.current_tenant_id()).order_by(Category.name)
    ).all()


def _catalog_summary(tenant_id: int) -> dict:
    active_filters = (Product.tenant_id == tenant_id, Product.is_archived.is_(False))

    def count_where(*conditions):
        return db.session.scalar(
            select(func.count(Product.id)).where(*active_filters, *conditions)
        ) or 0

    return {
        "active": count_where(),
        "low": count_where(Product.current_stock <= Product.low_stock_threshold),
        "out": count_where(Product.current_stock <= 0),
        "categories": db.session.scalar(
            select(func.count(func.distinct(Product.category_id))).where(
                *active_filters, Product.category_id.is_not(None)
            )
        ) or 0,
    }


@bp.get("")
@permission_required("catalog.view")
def index():
    tenant_id = tenancy.current_tenant_id()
    stmt = select(Product).where(Product.tenant_id == tenant_id)
    status = request.args.get("status", "active")
    if status != "all":
        stmt = stmt.where(Product.is_archived.is_(status == "archived"))
    term = search_term()
    if term:
        stmt = stmt.where(or_(
            Product.name.contains(term, autoescape=True),
            Product.sku.contains(term, autoescape=True),
            Product.barcode.contains(term, autoescape=True),
        ))
    category = request.args.get("category", type=int)
    if category:
        if not 1 <= category <= 2147483647:
            raise ValidationError("Choose a valid category.")
        stmt = stmt.where(Product.category_id == category)
    stock = request.args.get("stock")
    if stock == "low":
        stmt = stmt.where(Product.current_stock <= Product.low_stock_threshold)
    elif stock == "out":
        stmt = stmt.where(Product.current_stock == 0)
    sort_key = request.args.get("sort", "name")
    sort_options = [(key, label) for key, (label, _order) in SORT_OPTIONS.items()]
    order = SORT_OPTIONS.get(sort_key, SORT_OPTIONS["name"])[1]
    pagination = db.paginate(
        stmt.order_by(*order), page=page_number(), per_page=12, error_out=False
    )
    return render_template(
        "products/list.html", pagination=pagination, categories=_categories(), filters=request.args,
        sort_options=sort_options, summary=_catalog_summary(tenant_id),
    )


def _form_payload(product):
    return {
        "sku": product.sku, "name": product.name, "barcode": product.barcode or "",
        "category": product.category.name if product.category else "General",
        "unit": product.unit, "purchase_price": money_input(product.purchase_price_paise),
        "selling_price": money_input(product.selling_price_paise),
        "low_stock_threshold": product.low_stock_threshold, "description": product.description or "",
        "hsn_code": product.hsn_code or "", "gst_rate": f"{product.gst_rate_bps / 100:g}",
        "tax_inclusive": "1" if product.tax_inclusive else "",
    }


def product_form(product=None):
    errors, status = {}, 200
    if request.method == "POST":
        result, errors, status = attempt(
            lambda: products.update_product(product, request.form, g.user.id)
            if product else products.create_product(request.form, g.user.id)
        )
        if not errors:
            flash("Product saved.", "success")
            return redirect(f"/products/{result.id}", code=303)
        form = request.form
    elif product:
        form = _form_payload(product)
    else:
        info = business_types.get(getattr(g, "business_type", None) or "general")
        form = {
            "category": info["category"] or "",
            "unit": info["default_unit"], "opening_stock": 0, "low_stock_threshold": 5,
            "purchase_price": "0.00", "selling_price": "0.00", "gst_rate": info["default_gst_rate"],
        }
    return render_template(
        "products/form.html", product=product, form=form, errors=errors, categories=_categories()
    ), status


@bp.route("/new", methods=["GET", "POST"])
@permission_required("catalog.manage")
@active_required
def create():
    return product_form()


@bp.route("/<int(min=1,max=2147483647):product_id>/edit", methods=["GET", "POST"])
@permission_required("catalog.manage")
@active_required
def edit(product_id):
    return product_form(products.get_product_or_404(product_id))


def show_detail(product, errors=None, status=200):
    tenant_id = tenancy.current_tenant_id()
    movements = db.session.scalars(
        select(StockMovement).where(
            StockMovement.tenant_id == tenant_id, StockMovement.product_id == product.id
        ).order_by(StockMovement.id.desc())
    ).all()
    events = db.session.scalars(
        select(AuditEvent).where(
            AuditEvent.tenant_id == tenant_id, AuditEvent.entity_type == "product",
            AuditEvent.entity_id == product.id,
        ).order_by(AuditEvent.id.desc())
    ).all()
    balances = db.session.scalars(
        select(InventoryBalance).where(
            InventoryBalance.tenant_id == tenant_id, InventoryBalance.product_id == product.id
        )
    ).all()
    return render_template(
        "products/detail.html", product=product, movements=movements, audit_events=events,
        balances=balances, images=product.images, variants=product.variants,
        errors=errors or {}, form=request.form if request.method == "POST" else {},
    ), status


@bp.get("/<int(min=1,max=2147483647):product_id>")
@permission_required("catalog.view")
def detail(product_id):
    return show_detail(products.get_product_or_404(product_id))


@bp.post("/<int(min=1,max=2147483647):product_id>/archive")
@permission_required("catalog.manage")
@active_required
def archive(product_id):
    product = products.get_product_or_404(product_id)
    if request.form.get("archived") not in {"0", "1"}:
        raise ValidationError("Choose a valid archive action.")
    _, errors, status = attempt(
        lambda: products.set_archived(product, request.form.get("archived") == "1", g.user.id)
    )
    if errors:
        return show_detail(product, errors, status)
    flash("Product archive status updated. History is preserved.", "success")
    return redirect(f"/products/{product.id}", code=303)


@bp.post("/<int(min=1,max=2147483647):product_id>/adjust")
@permission_required("catalog.manage")
@active_required
def adjust(product_id):
    product = products.get_product_or_404(product_id)
    _, errors, status = attempt(lambda: products.adjust_stock(product, request.form, g.user.id))
    if errors:
        return show_detail(product, errors, status)
    flash("Stock adjusted and recorded in the ledger.", "success")
    return redirect(f"/products/{product.id}", code=303)


@bp.post("/<int(min=1,max=2147483647):product_id>/variants")
@permission_required("catalog.manage")
@active_required
def add_variant(product_id):
    product = products.get_product_or_404(product_id)
    _, errors, status = attempt(lambda: products.create_variant(product, request.form, g.user.id))
    if errors:
        return show_detail(product, errors, status)
    flash("Variant added.", "success")
    return redirect(f"/products/{product.id}", code=303)


@bp.post("/<int(min=1,max=2147483647):product_id>/variants/<int(min=1,max=2147483647):variant_id>/toggle")
@permission_required("catalog.manage")
@active_required
def toggle_variant(product_id, variant_id):
    product = products.get_product_or_404(product_id)
    variant = products.get_variant_or_404(variant_id)
    if variant.product_id != product.id:
        raise ConflictError("Variant does not belong to this product.")
    _, errors, status = attempt(
        lambda: products.set_variant_active(variant, not variant.is_active, g.user.id)
    )
    if errors:
        return show_detail(product, errors, status)
    flash("Variant status updated.", "success")
    return redirect(f"/products/{product.id}", code=303)


@bp.post("/<int(min=1,max=2147483647):product_id>/images")
@permission_required("catalog.manage")
@active_required
def upload_image(product_id):
    product = products.get_product_or_404(product_id)
    file_storage = request.files.get("image")
    try:
        product_images.upload_image(product, file_storage, g.user.id)
    except ServiceError as exc:
        db.session.rollback()
        flash(exc.message, "error")
        return redirect(f"/products/{product.id}#images", code=303)
    flash("Product image uploaded.", "success")
    return redirect(f"/products/{product.id}#images", code=303)


@bp.post("/<int(min=1,max=2147483647):product_id>/images/<int(min=1,max=2147483647):image_id>/replace")
@permission_required("catalog.manage")
@active_required
def replace_image(product_id, image_id):
    product = products.get_product_or_404(product_id)
    image = product_images.get_image_or_404(image_id)
    if image.product_id != product.id:
        raise ConflictError("Image does not belong to this product.")
    try:
        product_images.replace_image(image, request.files.get("image"), g.user.id)
    except ServiceError as exc:
        db.session.rollback()
        flash(exc.message, "error")
        return redirect(f"/products/{product.id}#images", code=303)
    flash("Product image replaced.", "success")
    return redirect(f"/products/{product.id}#images", code=303)


def _private_image_response(path):
    """Authenticated tenant media: support ETag revalidation; the app's
    after_request hook forces ``Cache-Control: no-store`` so shared caches
    never store another workspace's files."""
    return send_file(path, mimetype="image/jpeg", conditional=True, etag=True)


@bp.get("/media/<int(min=1,max=2147483647):image_id>")
@permission_required("catalog.view")
def media(image_id):
    image = product_images.get_image_or_404(image_id)
    return _private_image_response(product_images.image_file(image))


@bp.get("/media/<int(min=1,max=2147483647):image_id>/thumb")
@permission_required("catalog.view")
def media_thumb(image_id):
    image = product_images.get_image_or_404(image_id)
    return _private_image_response(product_images.image_file(image, thumb=True))


@bp.post("/<int(min=1,max=2147483647):product_id>/images/<int(min=1,max=2147483647):image_id>/delete")
@permission_required("catalog.manage")
@active_required
def delete_image(product_id, image_id):
    product = products.get_product_or_404(product_id)
    image = product_images.get_image_or_404(image_id)
    if image.product_id != product.id:
        raise ConflictError("Image does not belong to this product.")
    product_images.delete_image(image, g.user.id)
    flash("Product image removed.", "success")
    return redirect(f"/products/{product.id}#images", code=303)


@bp.post("/<int(min=1,max=2147483647):product_id>/images/<int(min=1,max=2147483647):image_id>/primary")
@permission_required("catalog.manage")
@active_required
def primary_image(product_id, image_id):
    product = products.get_product_or_404(product_id)
    image = product_images.get_image_or_404(image_id)
    if image.product_id != product.id:
        raise ConflictError("Image does not belong to this product.")
    product_images.set_primary(image, g.user.id)
    flash("Primary image updated.", "success")
    return redirect(f"/products/{product.id}#images", code=303)


@bp.get("/search")
@permission_required("catalog.view")
def search():
    from flask import jsonify
    return jsonify({"products": products.search_products(request.args.get("q", ""), limit=20)})
