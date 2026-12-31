"""Product catalogue cards, detail gallery, and persistent image replace flows."""
import io

from PIL import Image
from sqlalchemy import func, select

from app.extensions import db
from app.models import AuditEvent, Product, ProductImage, User
from app.services import products, team

PASSWORD = "Test-only-Owner42!"
CASHIER_PASSWORD = "Cashier-Secret-99!"


def _png_bytes(color=(12, 160, 90), size=(320, 240)):
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


def _category_id(name):
    from app.models import Category
    return db.session.scalar(select(Category.id).where(Category.name == name))


def test_catalogue_cards_filters_sorting_and_placeholders(logged_in, app, make_product):
    notebook = make_product(sku="NB-001", name="Studio Notebook", category="Stationery",
                            opening_stock="10", low_stock_threshold="2",
                            purchase_price="4.25", selling_price="10.10", gst_rate="12")
    camera = make_product(sku="CAM-001", name="Trail Camera", category="Electronics",
                          opening_stock="0", low_stock_threshold="1",
                          purchase_price="100.00", selling_price="250.50", gst_rate="18")
    pen = make_product(sku="PEN-001", name="Precision Pen", category="Stationery",
                       opening_stock="1", low_stock_threshold="2",
                       purchase_price="2.00", selling_price="5.00")
    archived = make_product(sku="OLD-001", name="Archived Lamp", category="Home",
                            opening_stock="4", low_stock_threshold="0")
    with app.app_context():
        products.set_archived(db.session.get(Product, archived.id), True, None)
        stationery_id = _category_id("Stationery")
        electronics_id = _category_id("Electronics")

    response = logged_in.get("/products")
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert 'class="catalog-card"' in html
    assert "Studio Notebook" in html and "Trail Camera" in html and "Precision Pen" in html
    assert "Archived Lamp" not in html
    # Card exposes the requested catalogue fields and a graceful missing-image placeholder.
    for text in ("NB-001", "CAM-001", "Stationery", "Electronics", "₹10.10", "₹4.25",
                 "₹250.50", "₹100.00", "Selling price", "Purchase price", "Available stock",
                 "In stock", "Low stock", "Out of stock", "catalog-card-fallback"):
        assert text in html, text
    assert "Active products" in html and "Low stock" in html and "Out of stock" in html
    assert "/products/" + str(camera.id) in html
    assert f"/products/{camera.id}/edit" in html

    # Search matches name, SKU and barcode-like text without breaking the card layout.
    searched = logged_in.get("/products?q=NB-001").get_data(as_text=True)
    assert "Studio Notebook" in searched and "Trail Camera" not in searched and "Precision Pen" not in searched
    assert "catalog-card-category" in searched

    # Category, stock, and catalog-status filters keep using the existing query parameters.
    by_category = logged_in.get(f"/products?category={stationery_id}").get_data(as_text=True)
    assert "Studio Notebook" in by_category and "Precision Pen" in by_category
    assert "Trail Camera" not in by_category
    out = logged_in.get("/products?stock=out").get_data(as_text=True)
    assert "Trail Camera" in out and "Studio Notebook" not in out
    low = logged_in.get("/products?stock=low").get_data(as_text=True)
    assert "Precision Pen" in low and "Studio Notebook" not in low
    archived_only = logged_in.get("/products?status=archived").get_data(as_text=True)
    assert "Archived Lamp" in archived_only and "Studio Notebook" not in archived_only
    all_statuses = logged_in.get("/products?status=all").get_data(as_text=True)
    assert "Archived Lamp" in all_statuses and "Studio Notebook" in all_statuses

    # Sorting changes the card order while keeping the selected option.
    high_to_low = logged_in.get("/products?sort=price_desc").get_data(as_text=True)
    assert high_to_low.index("Trail Camera") < high_to_low.index("Studio Notebook") < high_to_low.index("Precision Pen")
    assert 'value="price_desc" selected' in high_to_low
    low_to_high = logged_in.get("/products?sort=price").get_data(as_text=True)
    assert low_to_high.index("Precision Pen") < low_to_high.index("Studio Notebook") < low_to_high.index("Trail Camera")
    stock_low = logged_in.get("/products?sort=stock").get_data(as_text=True)
    assert stock_low.index("Trail Camera") < stock_low.index("Precision Pen") < stock_low.index("Studio Notebook")
    by_name_desc = logged_in.get("/products?sort=name_desc").get_data(as_text=True)
    assert by_name_desc.index("Trail Camera") < by_name_desc.index("Studio Notebook") < by_name_desc.index("Precision Pen")
    # Existing defaults still work and unknown sorts fall back safely.
    assert logged_in.get("/products?sort=unknown").status_code == 200
    assert notebook.id != camera.id


def test_catalogue_detail_gallery_and_permission_controls(logged_in, app, make_product):
    product = make_product(sku="GAL-001", name="Gallery Speaker", category="Audio",
                           opening_stock="7", low_stock_threshold="2",
                           purchase_price="120.00", selling_price="199.00", gst_rate="18",
                           description="Warm sound, compact body.\nSecond line.")
    with app.app_context():
        pid = product.id
    empty_detail = logged_in.get(f"/products/{pid}")
    assert empty_detail.status_code == 200
    empty_html = empty_detail.get_data(as_text=True)
    assert "No product image yet" in empty_html
    assert "data-gallery-main" not in empty_html
    assert "No images uploaded yet." in empty_html
    assert "Upload product image" in empty_html
    for color, size in (((20, 120, 200), (480, 320)), ((200, 80, 30), (640, 480))):
        uploaded = logged_in.post(
            f"/products/{pid}/images",
            data={"image": (io.BytesIO(_png_bytes(color, size)), "gallery.png")},
            content_type="multipart/form-data",
        )
        assert uploaded.status_code == 303
    with app.app_context():
        images = db.session.scalars(
            select(ProductImage).where(ProductImage.product_id == pid).order_by(ProductImage.sort_order)
        ).all()
        iids = [image.id for image in images]
        assert len(iids) == 2 and images[0].is_primary

    response = logged_in.get(f"/products/{pid}")
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    csp = response.headers["Content-Security-Policy"]
    assert "script-src 'self';" in csp and "style-src 'self';" in csp and "unsafe-inline" not in csp
    assert 'src="/static/js/catalogue.js"' in html and 'href="/static/css/catalogue.css"' in html
    for text in ("Gallery Speaker", "GAL-001", "Audio", "₹199.00", "₹120.00", "Selling price",
                 "Purchase price", "Available stock", "Low-stock alert", "18%", "Warm sound",
                 "data-gallery", "data-gallery-main", "data-gallery-thumb", "Full size"):
        assert text in html, text
    assert f"/products/media/{iids[0]}/thumb" in html
    assert f"/products/media/{iids[1]}/thumb" in html
    assert f"/products/media/{iids[1]}" in html
    assert f'action="/products/{pid}/images/{iids[0]}/replace"' in html
    assert f'action="/products/{pid}/images/{iids[1]}/replace"' in html
    assert f'action="/products/{pid}/images/{iids[0]}/delete"' in html
    assert f'action="/products/{pid}/images/{iids[1]}/primary"' in html
    assert f'action="/products/{pid}/images"' in html
    assert 'id="product-image"' in html
    assert "Upload product image" in html

    # A cashier can view the catalogue and gallery, but gets no manage controls and receives 403 on writes.
    created = logged_in.post("/team/new", data={
        "username": "cashier-catalogue", "display_name": "Catalogue Cashier", "role": "cashier",
        "branch_id": "", "password": CASHIER_PASSWORD,
    })
    assert created.status_code == 303
    cashier = app.test_client()
    assert cashier.post("/auth/login", data={"username": "cashier-catalogue", "password": CASHIER_PASSWORD}).status_code == 303
    viewer = cashier.get(f"/products/{pid}")
    assert viewer.status_code == 200
    viewer_html = viewer.get_data(as_text=True)
    assert "Gallery Speaker" in viewer_html and "data-gallery-thumb" in viewer_html
    assert "Read-only view" in viewer_html
    assert "Upload product image" not in viewer_html
    assert f"/products/{pid}/images/{iids[0]}/replace" not in viewer_html
    assert cashier.post(
        f"/products/{pid}/images/{iids[0]}/replace",
        data={"image": (io.BytesIO(_png_bytes()), "replacement.png")},
        content_type="multipart/form-data",
    ).status_code == 403
    assert cashier.post(
        f"/products/{pid}/images",
        data={"image": (io.BytesIO(_png_bytes()), "upload.png")},
        content_type="multipart/form-data",
    ).status_code == 403


def test_product_image_replace_persists_cleans_old_files_and_keeps_tenant_isolation(app_factory, tmp_path):
    uploads = tmp_path / "uploads"
    app = app_factory(UPLOAD_DIR=str(uploads))
    with app.app_context():
        owner = User(username="owner", display_name="Test Owner")
        owner.set_password(PASSWORD)
        db.session.add(owner)
        db.session.commit()
        uid = owner.id
        product = products.create_product({
            "sku": "REPL-1", "name": "Replaceable Kettle", "category": "Kitchen", "unit": "pc",
            "purchase_price": "80.00", "selling_price": "125.00", "opening_stock": "2",
            "low_stock_threshold": "1",
        }, uid)
        pid = product.id
        other_product = products.create_product({
            "sku": "REPL-2", "name": "Other Kettle", "category": "Kitchen", "unit": "pc",
            "purchase_price": "80.00", "selling_price": "125.00", "opening_stock": "1",
            "low_stock_threshold": "1",
        }, uid)
        other_pid = other_product.id
    client = app.test_client()
    assert client.post("/auth/login", data={"username": "owner", "password": PASSWORD}).status_code == 303
    uploaded = client.post(
        f"/products/{pid}/images",
        data={"image": (io.BytesIO(_png_bytes((200, 30, 40), (320, 240))), "original.png")},
        content_type="multipart/form-data",
    )
    assert uploaded.status_code == 303
    with app.app_context():
        image = db.session.scalar(select(ProductImage).where(ProductImage.product_id == pid))
        iid = image.id
        old_storage, old_thumb = image.storage_key, image.thumbnail_key
        old_sha = image.sha256
        assert image.width == 320 and image.height == 240
    assert len(list(uploads.rglob("*.jpg"))) == 2

    # Cross-product misuse inside the same tenant is rejected before reading the upload.
    mismatch = client.post(
        f"/products/{other_pid}/images/{iid}/replace",
        data={"image": (io.BytesIO(_png_bytes()), "wrong.png")},
        content_type="multipart/form-data",
    )
    assert mismatch.status_code == 409
    assert len(list(uploads.rglob("*.jpg"))) == 2

    # Replace keeps the image row (and primary status / ordering) but swaps metadata and stored files.
    replaced = client.post(
        f"/products/{pid}/images/{iid}/replace",
        data={"image": (io.BytesIO(_png_bytes((20, 60, 210), (640, 480))), "replacement.png")},
        content_type="multipart/form-data",
    )
    assert replaced.status_code == 303
    assert replaced.headers["Location"].endswith(f"/products/{pid}#images")
    with app.app_context():
        image = db.session.get(ProductImage, iid)
        assert image is not None and image.product_id == pid and image.is_primary
        assert image.id == iid and image.original_name == "replacement.png"
        assert (image.width, image.height) == (640, 480)
        assert image.sha256 != old_sha
        assert image.storage_key != old_storage and image.thumbnail_key != old_thumb
        new_storage, new_thumb = image.storage_key, image.thumbnail_key
        assert db.session.scalar(select(func.count(ProductImage.id)).where(ProductImage.product_id == pid)) == 1
        assert not (uploads / old_storage).exists() and not (uploads / old_thumb).exists()
        assert (uploads / new_storage).is_file() and (uploads / new_thumb).is_file()
        events = db.session.scalars(
            select(AuditEvent).where(
                AuditEvent.entity_type == "product", AuditEvent.entity_id == pid,
                AuditEvent.event_type == "product.image_replaced",
            )
        ).all()
        assert len(events) == 1
    files_after_replace = sorted(uploads.rglob("*.jpg"))
    assert len(files_after_replace) == 2

    # Served original and thumbnail now reflect the replacement bytes.
    media = client.get(f"/products/media/{iid}")
    assert media.status_code == 200 and media.mimetype == "image/jpeg"
    served = Image.open(io.BytesIO(media.data))
    assert served.size == (640, 480)
    thumb = client.get(f"/products/media/{iid}/thumb")
    assert thumb.status_code == 200
    assert Image.open(io.BytesIO(thumb.data)).size == (480, 360)
    detail_html = client.get(f"/products/{pid}").get_data(as_text=True)
    assert f"/products/media/{iid}/thumb" in detail_html and "Replace image" in detail_html
    assert f"/products/media/{iid}/thumb" in client.get("/products").get_data(as_text=True)

    # Invalid replacements are rejected, keep the stored image and leave no orphan files.
    bad = client.post(
        f"/products/{pid}/images/{iid}/replace",
        data={"image": (io.BytesIO(b"still-not-an-image"), "evil.png")},
        content_type="multipart/form-data",
        follow_redirects=True,
    )
    assert bad.status_code == 200
    assert b"not a readable image" in bad.data
    with app.app_context():
        image = db.session.get(ProductImage, iid)
        assert image.sha256 != old_sha and image.storage_key == new_storage
        assert db.session.scalar(select(func.count(ProductImage.id)).where(ProductImage.product_id == pid)) == 1
    assert sorted(uploads.rglob("*.jpg")) == files_after_replace

    # Another tenant cannot replace or inspect the image.
    with app.app_context():
        team.register_workspace({
            "business_name": "Other Co", "display_name": "Other", "username": "other-replace",
            "state_code": "29", "password": PASSWORD, "confirm_password": PASSWORD,
        })
    other = app.test_client()
    assert other.post("/auth/login", data={"username": "other-replace", "password": PASSWORD}).status_code == 303
    cross = other.post(
        f"/products/{pid}/images/{iid}/replace",
        data={"image": (io.BytesIO(_png_bytes()), "cross.png")},
        content_type="multipart/form-data",
    )
    assert cross.status_code == 404
    with app.app_context():
        assert db.session.get(ProductImage, iid).storage_key == new_storage

    # Removing the replaced image deletes the new file pair as well.
    deleted = client.post(f"/products/{pid}/images/{iid}/delete")
    assert deleted.status_code == 303
    with app.app_context():
        assert db.session.get(ProductImage, iid) is None
    assert list(uploads.rglob("*.jpg")) == []
