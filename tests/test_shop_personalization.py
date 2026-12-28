"""Tests for personalized digital shop onboarding, multi-tenant media, 360° validation and INR dashboard."""
import io
import json

import pytest
from PIL import Image
from sqlalchemy import select

from app.extensions import db
from app.models import BusinessSettings, Product, ShopMedia, Tenant, User
from app.services import money, shop_media, tenancy

PASSWORD = "Shop-Test-Owner42!"


def _make_image_bytes(width: int, height: int, fmt: str = "PNG", color=(16, 185, 129)) -> io.BytesIO:
    buf = io.BytesIO()
    img = Image.new("RGB", (width, height), color)
    img.save(buf, format=fmt)
    buf.seek(0)
    return buf


def _register_and_login(client, username: str, business_name: str):
    res = client.post("/auth/signup", data={
        "business_name": business_name,
        "display_name": f"{username} Owner",
        "username": username,
        "state_code": "27",
        "password": PASSWORD,
        "confirm_password": PASSWORD,
    })
    assert res.status_code == 303
    return res


def test_signup_redirects_to_onboarding_and_skip_works(app, client):
    res = _register_and_login(client, "sharmaowner", "Sharma General Stores")
    assert res.headers["Location"].endswith("/shop/onboarding")

    page = client.get("/shop/onboarding")
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert "Sharma General Stores" in html
    assert "Skip for now" in html

    # Before completing/skipping, dashboard shows gentle prompt & never uses generic stock store images
    dash = client.get("/")
    assert dash.status_code == 200
    dash_html = dash.get_data(as_text=True)
    assert "Welcome back to Sharma General Stores" in dash_html
    assert "Set up my shop" in dash_html
    assert "3D Indian Rupee Money Counter" in dash_html

    # Skip onboarding hides the prompt
    skip = client.post("/shop/onboarding/skip", follow_redirects=True)
    assert skip.status_code == 200
    assert "Set up my shop" not in skip.get_data(as_text=True)


def test_shop_media_upload_replace_delete_and_panorama_validation(app, client, tmp_path):
    app.config["UPLOAD_DIR"] = str(tmp_path / "uploads")
    _register_and_login(client, "kirana01", "Patel Kirana Mart")

    # 1. Upload logo (PNG preserved)
    r_logo = client.post(
        "/shop/media/upload",
        data={"kind": "logo", "image": (_make_image_bytes(400, 400, "PNG"), "logo.png")},
        content_type="multipart/form-data",
        headers={"Accept": "application/json"},
    )
    assert r_logo.status_code == 201
    logo_id = r_logo.get_json()["media"]["id"]

    # 2. Upload hero photo + framing metadata
    r_hero = client.post(
        "/shop/media/upload",
        data={
            "kind": "hero", "title": "Front Counter", "caption": "Open 8 AM to 10 PM",
            "crop_x": "35", "crop_y": "60", "zoom_pct": "115",
            "image": (_make_image_bytes(1200, 800, "JPEG"), "storefront.jpg"),
        },
        content_type="multipart/form-data",
        headers={"Accept": "application/json"},
    )
    assert r_hero.status_code == 201
    hero_data = r_hero.get_json()["media"]
    assert hero_data["crop_x"] == 35 and hero_data["crop_y"] == 60 and hero_data["zoom_pct"] == 115
    assert hero_data["is_genuine_panorama"] is False

    # 3. Replacing hero removes the old record
    r_hero2 = client.post(
        "/shop/media/upload",
        data={"kind": "hero", "title": "Updated Storefront", "image": (_make_image_bytes(1280, 720, "JPEG"), "storefront2.jpg")},
        content_type="multipart/form-data",
        headers={"Accept": "application/json"},
    )
    assert r_hero2.status_code == 201
    hero2_id = r_hero2.get_json()["media"]["id"]
    assert hero2_id != hero_data["id"]
    assert client.get(f"/shop/media/{hero_data['id']}/full").status_code == 404

    # 4. Ordinary photo MUST be rejected when uploaded as 360° panorama
    bad_pano = client.post(
        "/shop/media/upload",
        data={"kind": "panorama", "image": (_make_image_bytes(800, 600, "JPEG"), "normal.jpg")},
        content_type="multipart/form-data",
        headers={"Accept": "application/json"},
    )
    assert bad_pano.status_code == 422
    assert "not a genuine panoramic image" in bad_pano.get_json()["message"]

    # 5. Genuine 2:1 equirectangular panorama is accepted
    good_pano = client.post(
        "/shop/media/upload",
        data={"kind": "panorama", "title": "Full 360 View", "image": (_make_image_bytes(2000, 1000, "JPEG"), "shop360.jpg")},
        content_type="multipart/form-data",
        headers={"Accept": "application/json"},
    )
    assert good_pano.status_code == 201
    pano_data = good_pano.get_json()["media"]
    assert pano_data["is_genuine_panorama"] is True

    # 6. Dashboard reflects uploaded logo, hero & genuine 360° panorama
    dash = client.get("/")
    assert dash.status_code == 200
    html = dash.get_data(as_text=True)
    assert f"/shop/media/{logo_id}/thumb" in html
    assert f"/shop/media/{hero2_id}/medium" in html
    assert "360°" in html
    assert "Updated Storefront" in html

    # 7. Authenticated media endpoint enforces Cache-Control: no-store
    img_res = client.get(f"/shop/media/{hero2_id}/medium")
    assert img_res.status_code == 200
    assert img_res.headers["Cache-Control"] == "no-store"

    # 8. Delete panorama cleans up record
    del_res = client.post(f"/shop/media/{pano_data['id']}/delete", headers={"Accept": "application/json"})
    assert del_res.status_code == 200
    assert client.get(f"/shop/media/{pano_data['id']}/full").status_code == 404


def test_multitenant_shop_media_isolation(app, tmp_path):
    app.config["UPLOAD_DIR"] = str(tmp_path / "uploads")
    client_a = app.test_client()
    client_b = app.test_client()

    _register_and_login(client_a, "tenant_alpha", "Alpha Electronics")
    _register_and_login(client_b, "tenant_beta", "Beta Clothing")

    up_a = client_a.post(
        "/shop/media/upload",
        data={"kind": "hero", "title": "Alpha Secret Storefront", "image": (_make_image_bytes(1000, 600, "JPEG"), "alpha.jpg")},
        content_type="multipart/form-data",
        headers={"Accept": "application/json"},
    )
    assert up_a.status_code == 201
    alpha_id = up_a.get_json()["media"]["id"]

    # Tenant B cannot fetch, update, or delete Tenant A's media
    assert client_b.get(f"/shop/media/{alpha_id}/full").status_code == 404
    assert client_b.get(f"/shop/media/{alpha_id}/medium").status_code == 404
    assert client_b.get(f"/shop/media/{alpha_id}/thumb").status_code == 404
    assert client_b.post(f"/shop/media/{alpha_id}/update", data={"title": "Hacked"}, headers={"Accept": "application/json"}).status_code == 404
    assert client_b.post(f"/shop/media/{alpha_id}/delete", headers={"Accept": "application/json"}).status_code == 404

    # Tenant B's dashboard must NEVER show Tenant A's title or media URL
    dash_b = client_b.get("/").get_data(as_text=True)
    assert "Beta Clothing" in dash_b
    assert "Alpha Secret Storefront" not in dash_b
    assert f"/shop/media/{alpha_id}/" not in dash_b


def test_non_owner_cannot_manage_shop_media(app, tmp_path):
    app.config["UPLOAD_DIR"] = str(tmp_path / "uploads")
    owner_client = app.test_client()
    _register_and_login(owner_client, "ownertest", "Owner Store")
    with app.app_context():
        owner_user = db.session.scalar(select(User).where(User.username == "ownertest"))
        staff = User(tenant_id=owner_user.tenant_id, branch_id=owner_user.branch_id, username="cashier1", display_name="Cashier", role="cashier")
        staff.set_password(PASSWORD)
        db.session.add(staff)
        db.session.commit()

    staff_client = app.test_client()
    res = staff_client.post("/auth/login", data={"username": "cashier1", "password": PASSWORD})
    assert res.status_code == 303
    assert staff_client.get("/shop/studio").status_code == 403
    assert staff_client.post(
        "/shop/media/upload",
        data={"kind": "hero", "image": (_make_image_bytes(600, 400, "JPEG"), "x.jpg")},
        content_type="multipart/form-data",
    ).status_code == 403


def test_indian_currency_formatting_and_financial_position(app, client):
    _register_and_login(client, "inr_store", "Desai Jewellers")
    # Save profile with category, cash & bank balances in INR
    save = client.post("/shop/profile", data={
        "business_name": "Desai Jewellers",
        "category": "Jewellery & Gifts",
        "currency": "INR",
        "dashboard_layout": "balanced",
        "cash_balance": "125000.50",
        "bank_balance": "1250000",
    }, headers={"Accept": "application/json"})
    assert save.status_code == 200
    assert save.get_json()["cash_balance_paise"] == 12500050
    assert save.get_json()["bank_balance_paise"] == 125000000

    # Verify exact Indian lakh/crore grouping
    assert money.format_money(12500000, "INR") == "₹1,25,000.00"
    assert money.format_money(125000000, "INR") == "₹12,50,000.00"
    assert money.format_money(125050, "INR") == "₹1,250.50"
    assert money.format_money(1000000000, "INR") == "₹1,00,00,000.00"

    # Add a product to verify real inventory valuation
    with app.app_context():
        user = db.session.scalar(select(User).where(User.username == "inr_store"))
        db.session.add(Product(
            tenant_id=user.tenant_id, sku="JW-001", name="Silver Coin", unit="pc",
            purchase_price_paise=75000, selling_price_paise=95000, current_stock=10,
        ))
        db.session.commit()

    dash = client.get("/").get_data(as_text=True)
    assert "₹1,25,000.50" in dash
    assert "₹12,50,000.00" in dash
    assert "₹7,500.00" in dash  # 10 * 750.00 inventory valuation
    assert "Jewellery &amp; Gifts" in dash
    assert "/static/js/currency.js" in dash
    assert "/static/js/money-counter.js" in dash


def test_fake_image_rejected_and_hotspot_links_sanitized(app, client, tmp_path):
    app.config["UPLOAD_DIR"] = str(tmp_path / "uploads")
    _register_and_login(client, "secshop", "Secure Mart")

    fake = client.post(
        "/shop/media/upload",
        data={"kind": "hero", "image": (io.BytesIO(b"not an image at all"), "fake.jpg")},
        content_type="multipart/form-data",
        headers={"Accept": "application/json"},
    )
    assert fake.status_code == 422

    # External / javascript hotspot links must be neutralized
    with app.app_context():
        cleaned = shop_media.validate_hotspots([
            {"x": 20, "y": 30, "label": "Evil", "link": "https://evil.example/steal"},
            {"x": 50, "y": 50, "label": "JS", "link": "javascript:alert(1)"},
            {"x": 80, "y": 40, "label": "Sales", "link": "/sales"},
        ])
        assert cleaned[0]["link"] == "/products"
        assert cleaned[1]["link"] == "/products"
        assert cleaned[2]["link"] == "/sales"
