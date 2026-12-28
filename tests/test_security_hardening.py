"""Regression tests for security hardening found during the production audit."""
import hashlib
import hmac
import json
import time
from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.extensions import db
from app.models import Payment, PaymentConfig, PaymentWebhookEvent, Sale, User, utcnow
from app.security_crypto import encrypt_secret, generate_totp_secret, totp_code
from app.services import payments, sales, team, tenancy
from app.services.errors import ConflictError, ForbiddenError

PASSWORD = "Test-only-Owner42!"
NEW_PASSWORD = "New-Strong-Pass-42!"


def _create_sale(make_product, transaction_form, **extra):
    product = make_product(sku="HARD-" + uuid4().hex[:8], opening_stock="10", selling_price="100.00", gst_rate="18")
    form = transaction_form(product.id, "1", **extra)
    sale, _ = sales.create_sale(form, None, uuid4().hex[:24])
    return product, sale


def _sign(secret, body):
    return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def _capture_body(order_id, provider_payment_id, amount=11800):
    return json.dumps({
        "event": "payment.captured",
        "payload": {"payment": {"entity": {
            "id": provider_payment_id, "order_id": order_id, "amount": amount, "currency": "INR",
            "status": "captured", "method": "upi", "vpa": "cust@upi",
            "acquirer_data": {"upi_transaction_id": "444455556666"},
        }}},
    }).encode()


def _razorpay_payment(sale_id, order_id, *, tenant_id=1, branch_id=1, status="pending"):
    sale = db.session.get(Sale, sale_id)
    payment = Payment(
        tenant_id=tenant_id, branch_id=sale.branch_id if branch_id == 1 else branch_id,
        sale_id=sale.id, provider="razorpay", idempotency_key=uuid4().hex[:24],
        provider_order_id=order_id, amount_paise=11800, status=status,
    )
    db.session.add(payment)
    db.session.commit()
    return payment


# --------------------------------------------------------------------------- MFA

def _enable_mfa(app, owner):
    client = app.test_client()
    client.post("/auth/login", data={"username": "owner", "password": PASSWORD})
    assert client.post("/settings", data={"action": "mfa_start"}).status_code == 303
    with client.session_transaction() as sess:
        secret = sess["mfa_setup_secret"]
    code = totp_code(secret, int(time.time()))
    assert client.post("/settings", data={"action": "mfa_enable", "mfa_code": code}).status_code == 303
    assert client.post("/auth/logout").status_code == 303
    assert client.post("/auth/login", data={"username": "owner", "password": PASSWORD}).status_code == 200
    return client, secret


def test_expired_mfa_pending_session_requires_password_again(app, owner):
    client, secret = _enable_mfa(app, owner)
    stale = (utcnow() - timedelta(seconds=app.config["MFA_PENDING_SECONDS"] + 60)).isoformat()
    with client.session_transaction() as sess:
        sess["mfa_started"] = stale
    # Even a valid TOTP is rejected once the pending challenge has expired.
    response = client.post("/auth/login", data={"mfa_code": totp_code(secret, int(time.time()))})
    assert response.status_code == 401
    assert b"sign-in session expired" in response.data.lower()
    assert client.get("/products").status_code == 302
    with client.session_transaction() as sess:
        assert "mfa_pending_user_id" not in sess and "user_id" not in sess


def test_mfa_code_attempts_are_rate_limited_and_clear_pending_state(app, owner):
    client, secret = _enable_mfa(app, owner)
    app.config["MFA_MAX_ATTEMPTS"] = 3
    app.config["MFA_WINDOW_SECONDS"] = 300
    for _ in range(3):
        response = client.post("/auth/login", data={"mfa_code": "000000"})
        assert response.status_code == 401
    denied = client.post("/auth/login", data={"mfa_code": totp_code(secret, int(time.time()))})
    assert denied.status_code == 429
    assert int(denied.headers["Retry-After"]) >= 1
    with client.session_transaction() as sess:
        assert "mfa_pending_user_id" not in sess and "user_id" not in sess
    assert client.get("/products").status_code == 302


# --------------------------------------------------------------------------- throttling

def test_successful_signup_does_not_reset_login_throttle(app_factory):
    app = app_factory(LOGIN_MAX_ATTEMPTS=2, SIGNUP_MAX_ATTEMPTS=5, LOGIN_ACCOUNT_MAX_ATTEMPTS=5)
    client = app.test_client()
    for _ in range(2):
        assert client.post("/auth/login", data={"username": "nobody", "password": "Wrong-pass-123!"}).status_code == 401
    signup = client.post("/auth/signup", data={
        "business_name": "Signup Co", "display_name": "Signup Owner", "username": "signupowner",
        "state_code": "27", "password": PASSWORD, "confirm_password": PASSWORD,
    })
    assert signup.status_code == 303
    assert client.post("/auth/logout").status_code == 303
    # The IP login bucket was already exhausted; registering must not wipe it.
    blocked = client.post("/auth/login", data={"username": "signupowner", "password": PASSWORD})
    assert blocked.status_code == 429
    with client.session_transaction() as sess:
        assert "user_id" not in sess


def test_login_account_bucket_limits_distributed_guessing(app_factory):
    app = app_factory(LOGIN_MAX_ATTEMPTS=10, LOGIN_ACCOUNT_MAX_ATTEMPTS=2)
    for _ in range(2):
        client = app.test_client()
        response = client.post(
            "/auth/login", data={"username": "owner", "password": "Wrong-pass-123!"},
            environ_base={"REMOTE_ADDR": f"203.0.113.{uuid4().int % 200 + 1}"},
        )
        assert response.status_code == 401
    # A fresh client IP is still stopped by the per-account bucket.
    other = app.test_client()
    blocked = other.post(
        "/auth/login", data={"username": "owner", "password": "Wrong-pass-123!"},
        environ_base={"REMOTE_ADDR": "203.0.113.222"},
    )
    assert blocked.status_code == 429
    assert int(blocked.headers["Retry-After"]) >= 1


# --------------------------------------------------------------------------- webhooks / payments

def test_webhook_signed_by_other_tenant_secret_is_rejected(app, owner, make_product, transaction_form):
    _, sale = _create_sale(make_product, transaction_form, amount_paid="0")
    with app.app_context():
        actor = db.session.get(User, owner)
        payments.save_config({
            "provider": "razorpay", "key_id": "rzp_test_victim", "key_secret": "victim-key",
            "webhook_secret": "whsec_victim", "is_enabled": "1",
        }, actor)
        victim = _razorpay_payment(sale.id, "order_victim")
        pid = victim.id
        attacker_owner = team.register_workspace({
            "business_name": "Attacker Co", "display_name": "Attacker", "username": "attacker1",
            "state_code": "29", "password": PASSWORD, "confirm_password": PASSWORD,
        })
        db.session.add(PaymentConfig(
            tenant_id=attacker_owner.tenant_id, provider="razorpay", key_id="rzp_test_attacker",
            key_secret_encrypted=encrypt_secret("attacker-key"),
            webhook_secret_encrypted=encrypt_secret("whsec_attacker"), is_enabled=True,
        ))
        db.session.commit()

        body = _capture_body("order_victim", "pay_victim")
        forged = _sign("whsec_attacker", body)
        status, result = payments.process_razorpay_webhook(body, forged, "evt_forged")
        assert status == 401 and result["status"] == "invalid_signature"
        assert db.session.get(Payment, pid).status == "pending"
        assert db.session.get(Sale, sale.id).amount_paid_paise == 0
        assert db.session.scalar(select(func.count(PaymentWebhookEvent.id))) == 0

        # The victim's own secret still authenticates the genuine event.
        genuine = _sign("whsec_victim", body)
        status, result = payments.process_razorpay_webhook(body, genuine, "evt_genuine")
        assert status == 200 and result["status"] == "captured"
        assert db.session.get(Payment, pid).status == "captured"


def test_capture_replay_cannot_revive_a_refunded_payment(app, owner, make_product, transaction_form):
    _, sale = _create_sale(make_product, transaction_form, amount_paid="0")
    with app.app_context():
        actor = db.session.get(User, owner)
        payments.save_config({
            "provider": "razorpay", "key_id": "rzp_test_refund", "key_secret": "refund-key",
            "webhook_secret": "whsec_refund", "is_enabled": "1",
        }, actor)
        payment = _razorpay_payment(sale.id, "order_refund")
        pid = payment.id

        capture = _capture_body("order_refund", "pay_refund")
        capture_sig = _sign("whsec_refund", capture)
        assert payments.process_razorpay_webhook(capture, capture_sig, "evt_cap") == (200, {"status": "captured"})
        assert db.session.get(Sale, sale.id).amount_paid_paise == 11800

        refund_body = json.dumps({
            "event": "refund.processed",
            "payload": {"refund": {"entity": {
                "id": "rfnd_full", "payment_id": "pay_refund", "amount": 11800, "status": "processed",
            }}},
        }).encode()
        refund_sig = _sign("whsec_refund", refund_body)
        assert payments.process_razorpay_webhook(refund_body, refund_sig, "evt_refund") == (200, {"status": "refund_processed"})
        assert db.session.get(Payment, pid).status == "refunded"
        assert db.session.get(Sale, sale.id).amount_paid_paise == 0

        # Replayed capture with a brand-new event id must not re-credit the invoice.
        status, result = payments.process_razorpay_webhook(capture, capture_sig, "evt_cap_replay")
        assert status == 200 and result["status"] == "already_captured"
        assert db.session.get(Payment, pid).status == "refunded"
        assert db.session.get(Sale, sale.id).amount_paid_paise == 0

        # Checkout verification also refuses to capture a refunded payment again.
        with pytest.raises(ConflictError):
            payments.verify_checkout_payment(pid, {}, actor)


# --------------------------------------------------------------------------- service-level RBAC

def test_services_enforce_rbac_without_the_route_decorator(app, owner):
    with app.app_context():
        accountant = SimpleNamespace(role="accountant", is_active=True, tenant_id=1, id=901)
        cashier = SimpleNamespace(role="cashier", is_active=True, tenant_id=1, id=902)
        with pytest.raises(ForbiddenError):
            team.create_employee({}, accountant)
        with pytest.raises(ForbiddenError):
            team.update_employee(owner, {"role": "manager"}, accountant)
        with pytest.raises(ForbiddenError):
            team.set_employee_active(owner, False, accountant)
        with pytest.raises(ForbiddenError):
            team.create_branch({}, accountant)
        with pytest.raises(ForbiddenError):
            team.set_default_branch(1, accountant)
        with pytest.raises(ForbiddenError):
            team.set_branch_active(1, False, accountant)
        with pytest.raises(ForbiddenError):
            payments.create_payment(1, {}, accountant, uuid4().hex[:24])
        with pytest.raises(ForbiddenError):
            payments.verify_checkout_payment(1, {}, accountant)
        with pytest.raises(ForbiddenError):
            payments.initiate_refund(1, {}, cashier, uuid4().hex[:24])


# --------------------------------------------------------------------------- redirects / policy

def test_branch_select_ignores_external_referrer(logged_in):
    evil = logged_in.post(
        "/branch/select", data={"branch_id": "1"}, headers={"Referer": "https://evil.example/phish"},
    )
    assert evil.status_code == 303 and evil.headers["Location"] == "/"
    local = logged_in.post(
        "/branch/select", data={"branch_id": "1"}, headers={"Referer": "http://localhost/products?stock=low"},
    )
    assert local.status_code == 303 and local.headers["Location"] == "/products?stock=low"


def test_password_change_requires_same_strength_as_signup(logged_in):
    weak = logged_in.post("/settings", data={
        "action": "password", "old_password": PASSWORD,
        "password": "weakpassword123", "confirm_password": "weakpassword123",
    })
    assert weak.status_code == 422
    strong = logged_in.post("/settings", data={
        "action": "password", "old_password": PASSWORD,
        "password": NEW_PASSWORD, "confirm_password": NEW_PASSWORD,
    })
    assert strong.status_code == 303


def test_auth_pages_do_not_load_experience_or_3d_scripts(client):
    for path in ("/auth/login", "/auth/signup"):
        res = client.get(path)
        assert res.status_code == 200
        body = res.get_data(as_text=True)
        assert "experience.js" not in body
        assert "scene.js" not in body
        assert "three.module" not in body


def test_static_assets_cached_and_gzipped_only_for_static(client):
    res = client.get("/static/js/vendor/three.module.min.js", headers={"Accept-Encoding": "gzip"})
    assert res.status_code == 200
    assert res.headers.get("Cache-Control") == "public, max-age=3600"
    assert res.headers.get("Content-Encoding") == "gzip"
    assert "Accept-Encoding" in (res.headers.get("Vary") or "")
    assert int(res.headers["Content-Length"]) < 250_000

    # Dynamic HTML must stay no-store and uncompressed (BREACH protection).
    login = client.get("/auth/login", headers={"Accept-Encoding": "gzip"})
    assert login.status_code == 200
    assert login.headers.get("Cache-Control") == "no-store"
    assert "Content-Encoding" not in login.headers


def test_mfa_disable_accepts_recovery_code(app, logged_in, owner):
    from app.security_crypto import encrypt_secret, generate_recovery_codes, generate_totp_secret
    plain_codes, hashed_codes = generate_recovery_codes(count=2)
    with app.app_context():
        user = db.session.get(User, owner)
        user.mfa_enabled = True
        user.mfa_secret_encrypted = encrypt_secret(generate_totp_secret())
        user.recovery_codes_hash = json.dumps(hashed_codes)
        db.session.commit()

    bad = logged_in.post("/settings", data={
        "action": "mfa_disable", "old_password": PASSWORD, "mfa_code": "000000",
    })
    assert bad.status_code == 422

    ok = logged_in.post("/settings", data={
        "action": "mfa_disable", "old_password": PASSWORD, "mfa_code": plain_codes[0],
    })
    assert ok.status_code == 303
    with app.app_context():
        assert db.session.get(User, owner).mfa_enabled is False


def test_gst_hsn_csv_neutralizes_formula_injection(logged_in, monkeypatch):
    from app.services import gst_reports
    monkeypatch.setattr(gst_reports, "gstr1_data", lambda _s, _e: {
        "hsn": [{
            "hsn": "=1+1", "gst_rate": 18, "uqc": "@SUM(A1)", "quantity": 1,
            "taxable_value": 10000, "cgst": 900, "sgst": 900, "igst": 0, "total_value": 11800,
        }]
    })
    res = logged_in.get("/gst/export/hsn.csv?period=today")
    assert res.status_code == 200
    text = res.get_data(as_text=True)
    assert "'=1+1" in text
    assert "'@SUM(A1)" in text
