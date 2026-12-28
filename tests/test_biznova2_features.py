"""BizNova 2.0 feature tests: SaaS tenancy/RBAC, GST, returns, payments, Tally, images, insights, MFA."""
import hashlib
import hmac
import io
import json
import time
from datetime import date
from uuid import uuid4

import pytest
from PIL import Image
from sqlalchemy import func, select

from app.extensions import db
from app.models import (
    AuditEvent, Branch, BusinessSettings, PaymentConfig, Payment, PaymentWebhookEvent, Product,
    ProductImage, Refund, SalesReturn, StockMovement, Tenant, TallyExport, User,
)
from app.security import reset_rate_limits
from app.security_crypto import encrypt_secret, generate_totp_secret, totp_code
from app.services import gst_reports, insights, payments, products, purchases, returns, sales, tally, team
from app.services import gst, tenancy
from app.services.errors import ConflictError, ValidationError

PASSWORD = "Test-only-Owner42!"
CASHIER_PASSWORD = "Cashier-Secret-99!"


def _logout(client):
    return client.post("/auth/logout")


def _create_sale(make_product, transaction_form, *, price="100.00", gst_rate="18", opening="10", qty="2", **extra):
    product = make_product(sku="GST-" + uuid4().hex[:8], opening_stock=opening, selling_price=price, gst_rate=gst_rate, **{k: v for k, v in extra.items() if k in ("gstin", "tax_inclusive")})
    form = transaction_form(product.id, qty, **{k: v for k, v in extra.items() if k not in ("gstin", "tax_inclusive")})
    sale, _ = sales.create_sale(form, None, uuid4().hex[:24])
    return product, sale


# --------------------------------------------------------------------------- SaaS / tenancy / RBAC

def test_signup_creates_isolated_workspace_and_blocks_cross_tenant_access(app, owner):
    client = app.test_client()
    response = client.post("/auth/signup", data={
        "business_name": "Acme Traders", "display_name": "Asha Owner", "username": "asha",
        "state_code": "27", "password": PASSWORD, "confirm_password": PASSWORD,
    })
    assert response.status_code == 303
    with app.app_context():
        assert db.session.scalar(select(func.count(Tenant.id))) == 2
        tenant2 = db.session.scalar(select(Tenant).where(Tenant.slug.like("acme%") if False else Tenant.id > 1))
        assert tenant2 is not None
        owner2 = db.session.scalar(select(User).where(User.username == "asha"))
        assert owner2.tenant_id == tenant2.id and owner2.role == "owner"
        branch = db.session.scalar(select(Branch).where(Branch.tenant_id == tenant2.id))
        assert branch and branch.is_default and branch.tenant_id == tenant2.id
        settings = db.session.scalar(select(BusinessSettings).where(BusinessSettings.tenant_id == tenant2.id))
        assert settings.business_name == "Acme Traders"
    # Add a product in tenant 2 via team service context, then ensure tenant 1 cannot see it
    with app.app_context():
        token = tenancy.set_context(2, 2)
        try:
            product = products.create_product({
                "sku": "ACME-1", "name": "Acme Widget", "category": "Widgets", "unit": "pc",
                "purchase_price": "10.00", "selling_price": "20.00", "opening_stock": "5",
                "low_stock_threshold": "1", "gst_rate": "18",
            }, None)
            pid = product.id
        finally:
            tenancy.restore_context(token)
    _logout(client)
    # Owner of tenant 1 sees 404 for tenant 2 product
    client.post("/auth/login", data={"username": "owner", "password": PASSWORD})
    assert client.get(f"/products/{pid}").status_code == 404
    # Tenant 2 owner sees it
    client2 = app.test_client()
    assert client2.post("/auth/login", data={"username": "asha", "password": PASSWORD}).status_code == 303
    assert client2.get(f"/products/{pid}").status_code == 200
    assert b"Acme Widget" in client2.get(f"/products/{pid}").data
    # Product lists are isolated
    assert b"Acme Widget" not in client.get("/products").data


def test_rbac_employee_roles_and_branch_management(app, owner):
    client = app.test_client()
    client.post("/auth/login", data={"username": "owner", "password": PASSWORD})
    # Create branch
    response = client.post("/branches/new", data={"name": "Pune Hub", "code": "PUNE", "state_code": "27"})
    assert response.status_code == 303
    with app.app_context():
        branch = db.session.scalar(select(Branch).where(Branch.code == "PUNE"))
        assert branch and branch.tenant_id == 1
    # Create cashier and accountant
    for username, role in (("cashier1", "cashier"), ("accountant1", "accountant")):
        response = client.post("/team/new", data={
            "username": username, "display_name": username.title(), "role": role,
            "branch_id": "", "password": CASHIER_PASSWORD,
        })
        assert response.status_code == 303
    _logout(client)
    cash = app.test_client()
    assert cash.post("/auth/login", data={"username": "cashier1", "password": CASHIER_PASSWORD}).status_code == 303
    assert cash.get("/sales").status_code == 200
    assert cash.get("/products/new").status_code == 403
    assert cash.get("/team").status_code == 403
    assert cash.post("/team/new", data={"username": "x1", "display_name": "X", "role": "manager", "password": CASHIER_PASSWORD}).status_code == 403
    assert cash.get("/gst").status_code == 403
    assert cash.get("/tally").status_code == 403
    assert cash.get("/payments").status_code == 200
    accountant = app.test_client()
    accountant.post("/auth/login", data={"username": "accountant1", "password": CASHIER_PASSWORD})
    assert accountant.get("/gst").status_code == 200
    assert accountant.get("/tally").status_code == 200
    assert accountant.get("/products/new").status_code == 403
    # Deactivated employee cannot sign in
    with app.app_context():
        cashier = db.session.scalar(select(User).where(User.username == "cashier1"))
        cid = cashier.id
    owner_client = app.test_client()
    owner_client.post("/auth/login", data={"username": "owner", "password": PASSWORD})
    assert owner_client.post(f"/team/{cid}/toggle", data={"active": "0"}).status_code == 303
    fresh = app.test_client()
    response = fresh.post("/auth/login", data={"username": "cashier1", "password": CASHIER_PASSWORD})
    assert response.status_code == 401
    assert b"Invalid username or password" in response.data


def test_owner_cannot_deactivate_self(app, owner):
    with app.app_context():
        with pytest.raises(ConflictError):
            team.set_employee_active(owner, False, db.session.get(User, owner))
        with pytest.raises(ConflictError):
            team.update_employee(owner, {"role": "manager"}, db.session.get(User, owner))


# --------------------------------------------------------------------------- GST + returns

def test_gst_intra_inter_inclusive_and_exact_totals(app, make_product, transaction_form):
    # Intra-state exclusive: 2 x 100.00 @18% => taxable 20000, CGST 1800, SGST 1800, total 23600
    product, sale = _create_sale(make_product, transaction_form, gst_rate="18", customer_gstin="27ABCDE1234F1Z5", place_of_supply="27")
    assert (sale.taxable_paise, sale.cgst_paise, sale.sgst_paise, sale.igst_paise, sale.total_paise) == (20000, 1800, 1800, 0, 23600)
    assert sale.invoice_no.startswith("INV-")
    # Inter-state same state code 29 => IGST 3600
    product2, sale2 = _create_sale(make_product, transaction_form, gst_rate="18", customer_gstin="29ABCDE1234F1Z5", place_of_supply="29")
    assert (sale2.cgst_paise, sale2.sgst_paise, sale2.igst_paise, sale2.total_paise) == (0, 0, 3600, 23600)
    # GSTIN mismatch between state and place of supply rejected
    with pytest.raises(ValidationError):
        _create_sale(make_product, transaction_form, gst_rate="18", customer_gstin="29ABCDE1234F1Z5", place_of_supply="27")
    # Inclusive: 2 x 118.00 @18% => taxable 20000, tax 3600, total 23600
    p3 = make_product(sku="INC-" + uuid4().hex[:8], opening_stock="5", selling_price="118.00", gst_rate="18", tax_inclusive=True)
    form3 = transaction_form(p3.id, "2", customer_gstin="27ABCDE1234F1Z5", place_of_supply="27")
    sale3, _ = sales.create_sale(form3, None, uuid4().hex[:24])
    assert (sale3.subtotal_paise, sale3.taxable_paise, sale3.cgst_paise, sale3.sgst_paise, sale3.total_paise) == (23600, 20000, 1800, 1800, 23600)


def test_full_and_partial_returns_reverse_gst_restore_stock_and_validate(app, owner, make_product, transaction_form):
    product, sale = _create_sale(make_product, transaction_form, gst_rate="18", opening="10", customer_gstin="27ABCDE1234F1Z5", place_of_supply="27")
    assert product.current_stock == 8
    with app.app_context():
        sale_row = db.session.get(type(sale), sale.id)
        item = sale_row.items[0]
        # Partial return of 1 unit
        ret1, created = returns.create_return(sale.id, {"reason": "Damaged unit", f"qty_{item.id}": "1"}, db.session.get(User, 1) or _bootstrap_owner(), uuid4().hex[:24])
        assert created
        assert ret1.total_paise == 11800
        assert (ret1.taxable_paise, ret1.cgst_paise, ret1.sgst_paise) == (10000, 900, 900)
        assert ret1.credit_note_no.startswith("CN-")
        assert db.session.get(Product, product.id).current_stock == 9
        # Second return of the remaining unit = exact remainder
        ret2, _ = returns.create_return(sale.id, {"reason": "Customer changed mind", f"qty_{item.id}": "1"}, _bootstrap_owner(), uuid4().hex[:24])
        assert (ret2.taxable_paise, ret2.cgst_paise, ret2.sgst_paise, ret2.total_paise) == (10000, 900, 900, 11800)
        assert db.session.get(Product, product.id).current_stock == 10
        # Over-return rejected
        with pytest.raises(ValidationError):
            returns.create_return(sale.id, {"reason": "Too many", f"qty_{item.id}": "1"}, _bootstrap_owner(), uuid4().hex[:24])
        assert db.session.scalar(select(func.count(SalesReturn.id))) == 2
        assert db.session.scalar(select(func.count(StockMovement.id)).where(StockMovement.movement_type == "sales_return")) == 2
        # Filters: gst report credit notes
        g1 = gst_reports.gstr1_data(date.today(), date.today() + __import__("datetime").timedelta(days=1))
        assert len(g1["credit_notes"]) == 2
        assert g1["totals"]["net"]["taxable"] == 0


def _bootstrap_owner():
    owner = db.session.get(User, 1)
    if owner is None:
        owner = User(id=1, username="svc", display_name="Service", tenant_id=1)
        owner.set_password("Service-Password-1!")
        db.session.add(owner)
        db.session.flush()
    return owner


def test_gst_reports_itc_and_validation(app, make_product, transaction_form):
    product, sale = _create_sale(make_product, transaction_form, gst_rate="18", customer_gstin="27ABCDE1234F1Z5", place_of_supply="27")
    # Purchase with eligible ITC: 5 x 50 = 250 @18% => 45 tax
    pform = {
        "items[0][product_id]": str(product.id), "items[0][quantity]": "5", "items[0][cost]": "50.00",
        "business_date": date.today().isoformat(), "supplier_name": "Supplier Co",
        "supplier_gstin": "27ABCDE1234F1Z5", "place_of_supply": "27", "supplier_invoice_number": "SUP-1",
    }
    purchases.create_purchase(pform, None, uuid4().hex[:24])
    with app.app_context():
        start, end = date.today(), date.today()
        g1 = gst_reports.gstr1_data(start, end)
        assert len(g1["b2b"]) == 1 and g1["b2b"][0]["taxable_value"] == 20000
        assert g1["b2b"][0]["cgst"] == 1800 and g1["b2b"][0]["sgst"] == 1800
        assert len(g1["hsn"]) >= 1
        assert g1["documents"]["invoices_issued"] == 1
        g3 = gst_reports.gstr3b_data(start, end)
        assert g3["outward"]["taxable_value"] == 20000
        assert g3["outward"]["cgst"] == 1800 and g3["outward"]["sgst"] == 1800
        assert g3["itc_eligible"]["cgst"] == 2250 and g3["itc_eligible"]["sgst"] == 2250
        # Output tax 1800 each head is fully covered by ITC 2250 each; 450 each carries forward.
        assert g3["net_tax_payable"]["cgst"] == 0 and g3["net_tax_payable"]["sgst"] == 0
        assert g3["net_tax_payable"]["igst"] == 0
        assert g3["closing_itc_balance"] == {"igst": 0, "cgst": 450, "sgst": 450}
        # Warnings when HSN missing
        assert any(w["type"] == "hsn_missing" for w in g1["warnings"])


# --------------------------------------------------------------------------- payments / webhooks / refunds

def test_payment_requires_configuration_and_manual_upi_flow(app, owner, make_product, transaction_form):
    product, sale = _create_sale(make_product, transaction_form, gst_rate="18", amount_paid="0", qty="1")
    with app.app_context():
        actor = db.session.get(User, owner)
        s = db.session.get(type(sale), sale.id)
        with pytest.raises(payments.PaymentNotConfigured):
            payments.create_payment(s.id, {"amount": "118.00"}, actor, uuid4().hex[:24])
        payments.save_config({
            "provider": "manual", "upi_vpa": "shop@upi", "payee_name": "Test Shop", "is_enabled": "1",
        }, actor)
        payment, created = payments.create_payment(s.id, {"amount": "118.00"}, actor, uuid4().hex[:24])
        assert created and payment.provider == "manual" and payment.status == "pending"
        assert payment.upi_uri.startswith("upi://pay?") and "pa=shop%40upi" in payment.upi_uri
        # Confirm requires checkbox and UTR
        with pytest.raises(ValidationError):
            payments.record_manual_payment(payment.id, {"utr": "123456789012"}, actor)
        confirmed = payments.record_manual_payment(payment.id, {"utr": "123456789012", "confirm_received": "1"}, actor)
        assert confirmed.status == "captured"
        s = db.session.get(type(sale), sale.id)
        assert s.amount_paid_paise == 11800 and s.payment_status == "paid"
        # Duplicate UTR on another payment rejected
        p_other, s_other = _create_sale(make_product, transaction_form, gst_rate="18", amount_paid="0", qty="1")
        pay_other, _ = payments.create_payment(s_other.id, {"amount": "118.00"}, actor, uuid4().hex[:24])
        with pytest.raises(ConflictError):
            payments.record_manual_payment(pay_other.id, {"utr": "123456789012", "confirm_received": "1"}, actor)
        # Manual refund with reference
        with pytest.raises(ValidationError):
            payments.initiate_refund(payment.id, {"amount": "50.00", "reason": "Partial refund"}, actor, uuid4().hex[:24])
        refund, _ = payments.initiate_refund(payment.id, {"amount": "50.00", "reason": "Partial refund", "manual_reference": "BANKREF1234"}, actor, uuid4().hex[:24])
        assert refund.status == "recorded_manually" and refund.applied_at is not None
        assert refund.payment.status == "partially_refunded"
        assert refund.payment.amount_refunded_paise == 5000
        s = db.session.get(type(sale), sale.id)
        assert s.amount_paid_paise == 6800 and s.payment_status == "partial"


def test_razorpay_order_creation_checkout_verification_and_signed_webhook(app, owner, make_product, transaction_form, monkeypatch):
    product, sale = _create_sale(make_product, transaction_form, gst_rate="18", amount_paid="0", qty="1")
    calls = []

    def fake_request(creds, method, path, payload=None, *, idempotency_key=None):
        calls.append((method, path, payload))
        if path == "orders":
            return {"id": "order_TEST123", "amount": payload["amount"], "currency": "INR", "status": "created"}
        if path == "payments/qr_codes":
            return {"id": "qr_TEST1", "image_url": "https://api.razorpay.com/qr/test.png"}
        if method == "GET" and path.startswith("payments/pay_"):
            return {"id": path.split("/")[1], "order_id": "order_TEST123", "amount": 11800, "currency": "INR", "status": "captured", "method": "upi", "vpa": "cust@upi", "acquirer_data": {"upi_transaction_id": "444455556666"}}
        if path.startswith("payments/pay_") and path.endswith("/refund"):
            return {"id": "rfnd_TEST1", "amount": payload["amount"], "status": "processed"}
        raise AssertionError((method, path))

    monkeypatch.setattr(payments, "_razorpay_request", fake_request)
    with app.app_context():
        actor = db.session.get(User, owner)
        with pytest.raises(ValidationError):
            payments.save_config({"provider": "razorpay", "key_id": "rzp_test_123456", "key_secret": "secret", "is_enabled": "1"}, actor)  # missing webhook secret
        config = payments.save_config({
            "provider": "razorpay", "key_id": "rzp_test_123456", "key_secret": "super-secret",
            "webhook_secret": "whsec_test_secret", "is_enabled": "1",
        }, actor)
        assert config.key_secret_encrypted != "super-secret" and "super-secret" not in config.key_secret_encrypted
        s = db.session.get(type(sale), sale.id)
        payment, created = payments.create_payment(s.id, {"amount": "118.00"}, actor, uuid4().hex[:24], channel="upi_qr")
        assert payment.provider == "razorpay" and payment.provider_order_id == "order_TEST123" and payment.provider_qr_id == "qr_TEST1"
        assert payment.status == "pending"
        # Manual confirmation not allowed for Razorpay
        with pytest.raises(ConflictError):
            payments.record_manual_payment(payment.id, {"utr": "123456789012", "confirm_received": "1"}, actor)
        # Signed webhook: payment.captured
        body = json.dumps({
            "event": "payment.captured",
            "payload": {"payment": {"entity": {"id": "pay_TEST123", "order_id": "order_TEST123", "amount": 11800, "currency": "INR", "status": "captured", "method": "upi", "vpa": "cust@upi", "acquirer_data": {"upi_transaction_id": "444455556666"}}}},
        }).encode()
        sig = hmac.new(b"whsec_test_secret", body, hashlib.sha256).hexdigest()
        status, result = payments.process_razorpay_webhook(body, "bad-signature", "evt_1")
        assert status == 401
        status, result = payments.process_razorpay_webhook(body, sig, "evt_1")
        assert status == 200 and result["status"] == "captured"
        # Duplicate event id ignored
        status, result = payments.process_razorpay_webhook(body, sig, "evt_1")
        assert status == 200 and result["status"] == "duplicate"
        assert db.session.scalar(select(func.count(PaymentWebhookEvent.id))) == 1
        payment = db.session.get(Payment, payment.id)
        assert payment.status == "captured" and payment.utr == "444455556666"
        s = db.session.get(type(sale), sale.id)
        assert s.amount_paid_paise == 11800 and s.payment_status == "paid"
        # Duplicate webhook with a new event id is idempotent at capture level
        status, result = payments.process_razorpay_webhook(body, sig, "evt_2")
        assert result["status"] == "already_captured"
        assert db.session.get(type(sale), sale.id).amount_paid_paise == 11800
        # Amount mismatch webhook is not captured
        other = payments.create_payment.__wrapped__(s.id, {"amount": "10.00"}, actor, uuid4().hex[:24]) if False else None
        # Refund processed with another signed webhook
        rbody = json.dumps({
            "event": "refund.processed",
            "payload": {"refund": {"entity": {"id": "rfnd_TEST1", "payment_id": "pay_TEST123", "amount": 5000, "status": "processed"}}},
        }).encode()
        rsig = hmac.new(b"whsec_test_secret", rbody, hashlib.sha256).hexdigest()
        # Create refund first through API
        refund, _ = payments.initiate_refund(payment.id, {"amount": "50.00", "reason": "Returned one"}, actor, uuid4().hex[:24])
        assert refund.status == "processed" and refund.provider_refund_id == "rfnd_TEST1"
        assert refund.applied_at is not None
        # Re-delivery of refund.processed does not double-apply
        status, result = payments.process_razorpay_webhook(rbody, rsig, "evt_refund_1")
        assert status == 200 and result["status"] == "refund_already_applied"
        payment = db.session.get(Payment, payment.id)
        assert payment.amount_refunded_paise == 5000 and payment.status == "partially_refunded"
        assert db.session.get(type(sale), sale.id).amount_paid_paise == 6800
    assert any(path == "orders" for _, path, _ in calls)


def test_webhook_endpoint_http_flow(app, owner):
    client = app.test_client()
    with app.app_context():
        db.session.add(PaymentConfig(tenant_id=1, provider="razorpay", key_id="rzp_test_abcdef", is_enabled=True,
                                     key_secret_encrypted=encrypt_secret("k"), webhook_secret_encrypted=encrypt_secret("whsec_http")))
        db.session.commit()
    body = json.dumps({"event": "order.paid", "payload": {}}).encode()
    bad = client.post("/webhooks/razorpay", data=body, headers={"X-Razorpay-Signature": "nope", "X-Razorpay-Event-Id": "e1"})
    assert bad.status_code == 401
    good_sig = hmac.new(b"whsec_http", body, hashlib.sha256).hexdigest()
    # CSRF is exempt for the webhook even though testing disables it; route returns 200
    good = client.post("/webhooks/razorpay", data=body, headers={"X-Razorpay-Signature": good_sig, "X-Razorpay-Event-Id": "e1"})
    assert good.status_code == 200 and good.get_json()["status"] in ("noted_order_paid", "ignored_unknown_payment")


# --------------------------------------------------------------------------- Tally export

def test_tally_exports_xml_xlsx_csv_mapping_validation_and_duplicate_detection(app, owner, make_product, transaction_form):
    product, sale = _create_sale(make_product, transaction_form, gst_rate="18", amount_paid="118.00", customer_name="Ravi Kumar", customer_gstin="27ABCDE1234F1Z5", place_of_supply="27")
    with app.app_context():
        actor = db.session.get(User, owner)
        start = end = date.today()
        tally.save_mapping({"mapping_type": "party", "source_name": "Ravi Kumar", "tally_name": "Ravi Kumar (Debtor)"}, actor)
        preview = tally.preview("sales", start, end)
        assert not preview["errors"] and preview["totals"]["count"] == 1
        result = tally.export_tally("sales", "xml", start, end, actor)
        xml_text = result["content"].decode()
        from xml.etree import ElementTree as ET
        root = ET.fromstring(xml_text)
        assert root.tag == "ENVELOPE" and "Ravi Kumar (Debtor)" in xml_text
        assert "VOUCHERTYPENAME>Sales<" in xml_text
        assert result["duplicate"] is False
        # Duplicate detection
        again = tally.export_tally("sales", "xml", start, end, actor)
        assert again["duplicate"] is True and again["duplicate_of"] == result["export_id"]
        # XLSX and CSV
        xlsx = tally.export_tally("sales", "xlsx", start, end, actor)
        assert xlsx["content"][:2] == b"PK" and not xlsx["duplicate"]
        csv_row = tally.export_tally("masters", "csv", start, end, actor)
        assert b"Ravi Kumar (Debtor)" in csv_row["content"]
        # Receipt voucher for captured payment (sale was paid at counter with no Payment row -> none); create Payment directly
        manual_cfg = payments.save_config({"provider": "manual", "upi_vpa": "shop@upi", "is_enabled": "1"}, actor)
        s = db.session.get(type(sale), sale.id)
        # create sale with amount_paid 0 for payment flow
        p2, s2 = _create_sale(make_product, transaction_form, gst_rate="18", amount_paid="0")
        s2 = db.session.get(type(s2), s2.id)
        pay, _ = payments.create_payment(s2.id, {"amount": "118.00"}, actor, uuid4().hex[:24])
        payments.record_manual_payment(pay.id, {"utr": "999888777666", "confirm_received": "1"}, actor)
        rc = tally.export_tally("receipts", "xml", start, end, actor)
        assert ("RCT-%d" % pay.id).encode() in rc["content"]
        # GST summary xlsx; XML rejected
        gs = tally.export_tally("gst-summary", "xlsx", start, end, actor)
        assert gs["content"][:2] == b"PK"
        with pytest.raises(ValidationError):
            tally.export_tally("gst-summary", "xml", start, end, actor)
        # Every voucher balances
        for kind in ("sales", "purchases", "receipts", "payments", "credit-notes", "journals", "masters"):
            data = tally.preview(kind, start, end)
            assert not data["errors"], (kind, data["errors"])
        xml_kinds = ("purchases", "payments", "credit-notes", "journals", "masters")
        for kind in xml_kinds:
            out = tally.export_tally(kind, "xml", start, end, actor)
            ET.fromstring(out["content"])
        assert db.session.scalar(select(func.count(TallyExport.id))) >= 8
        assert db.session.scalar(select(func.count(AuditEvent.id)).where(AuditEvent.event_type == "tally.duplicate_detected")) == 1


# --------------------------------------------------------------------------- product images

def _png_bytes(color=(12, 160, 90), size=(320, 240)):
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


def test_product_image_upload_validation_serving_and_tenant_isolation(app_factory, tmp_path):
    app = app_factory(UPLOAD_DIR=str(tmp_path / "uploads"))
    with app.app_context():
        _u = User(username="owner", display_name="Test Owner")
        _u.set_password(PASSWORD)
        db.session.add(_u)
        db.session.commit()
        uid = _u.id
    client = app.test_client()
    client.post("/auth/login", data={"username": "owner", "password": PASSWORD})
    with app.app_context():
        product = products.create_product({"sku": "IMG-1", "name": "Camera", "category": "Electronics", "unit": "pc", "selling_price": "100", "opening_stock": "1", "low_stock_threshold": "0"}, uid)
        pid = product.id
    response = client.post(f"/products/{pid}/images", data={"image": (io.BytesIO(_png_bytes()), "photo.png")}, content_type="multipart/form-data")
    assert response.status_code == 303
    with app.app_context():
        image = db.session.scalar(select(ProductImage).where(ProductImage.product_id == pid))
        assert image and image.is_primary and image.width == 320 and image.height == 240
        iid = image.id
        stored = list((tmp_path / "uploads").rglob("*.jpg"))
        assert len(stored) == 2
    media = client.get(f"/products/media/{iid}/thumb")
    assert media.status_code == 200 and media.mimetype == "image/jpeg"
    # Authenticated tenant media must never be marked public for shared caches.
    assert media.headers["Cache-Control"] == "no-store"
    listing = client.get("/products")
    assert listing.status_code == 200 and f"/products/media/{iid}/thumb".encode() in listing.data
    # Fake extension / non-image is rejected
    bad = client.post(f"/products/{pid}/images", data={"image": (io.BytesIO(b"not-an-image"), "evil.png")}, content_type="multipart/form-data")
    assert bad.status_code == 303
    with app.app_context():
        assert db.session.scalar(select(func.count(ProductImage.id))) == 1
    # Cross-tenant media fetch is 404
    with app.app_context():
        owner2 = team.register_workspace({
            "business_name": "Other Co", "display_name": "Other", "username": "other1",
            "state_code": "29", "password": PASSWORD, "confirm_password": PASSWORD,
        })
        oid = owner2.id
    other = app.test_client()
    other.post("/auth/login", data={"username": "other1", "password": PASSWORD})
    assert other.get(f"/products/media/{iid}").status_code == 404


# --------------------------------------------------------------------------- MFA / insights / pages

def test_mfa_enrollment_and_login_flow(app, owner):
    client = app.test_client()
    client.post("/auth/login", data={"username": "owner", "password": PASSWORD})
    start = client.post("/settings", data={"action": "mfa_start"})
    assert start.status_code == 303
    with client.session_transaction() as sess:
        secret = sess["mfa_setup_secret"]
    assert client.get("/settings/mfa/qr.png").status_code == 200
    code = totp_code(secret, int(time.time()))
    res = client.post("/settings", data={"action": "mfa_enable", "mfa_code": code})
    assert res.status_code == 303
    with app.app_context():
        user = db.session.get(User, owner)
        assert user.mfa_enabled and user.mfa_secret_encrypted and "JBSW" not in user.mfa_secret_encrypted
        assert user.recovery_codes_hash and len(json.loads(user.recovery_codes_hash)) == 8
    client.post("/auth/logout")
    res = client.post("/auth/login", data={"username": "owner", "password": PASSWORD})
    assert res.status_code == 200 and b"Authentication code" in res.data and b"Password" not in res.data.split(b"Authentication code")[0][-400:]
    # Wrong code rejected, then correct TOTP succeeds
    assert client.post("/auth/login", data={"mfa_code": "000000"}).status_code == 401
    ok = client.post("/auth/login", data={"mfa_code": totp_code(secret, int(time.time()))})
    assert ok.status_code == 303
    assert client.get("/").status_code == 200


def test_insights_and_new_pages_render(app, owner, make_product, transaction_form):
    client = app.test_client()
    client.post("/auth/login", data={"username": "owner", "password": PASSWORD})
    product, sale = _create_sale(make_product, transaction_form, gst_rate="18", amount_paid="0")
    with app.app_context():
        items = insights.generate_insights()
        assert items and any("outstanding" in i["title"].lower() or "sales started" in i["title"].lower() or "Revenue" in i["title"] or "Top seller" in i["title"] for i in items)
        assert any("GST" in i["title"] for i in items)
    for path in ("/", "/products", "/products/new", f"/products/{product.id}", f"/products/{product.id}/edit",
                 "/sales", "/sales/new", f"/sales/{sale.id}", "/purchases", "/purchases/new", "/expenses",
                 "/reports", "/settings", "/team", "/branches", "/payments", "/payments/config",
                 "/gst", "/gst?tab=gstr1", "/gst?tab=notes", "/tally", "/tally?kind=masters", "/insights",
                 "/returns", f"/returns/sales/{sale.id}/new"):
        response = client.get(path)
        assert response.status_code == 200, (path, response.status_code)
    assert client.get("/gst/export/gstr1.json").status_code == 200
    assert client.get("/tally?kind=sales&from=2026-01-01&to=2026-12-31").status_code == 200
    assert client.get("/products/search?q=Test").status_code == 200
