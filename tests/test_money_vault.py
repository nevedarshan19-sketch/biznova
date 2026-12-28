"""Tests for the Live 3D Digital Money Vault service, API, reconciliation, bundle limits and tenant isolation."""
from datetime import datetime, timedelta
from uuid import uuid4

from sqlalchemy import select

from app.extensions import db
from app.models import (
    Branch,
    BusinessSettings,
    Payment,
    Sale,
    STATUS_COMPLETED,
    STATUS_VOIDED,
    User,
    utcnow,
)
from app.services import tenancy, vault

PASSWORD = "Vault-Test-Owner42!"


def _signup(client, username: str, business_name: str):
    res = client.post("/auth/signup", data={
        "business_name": business_name,
        "display_name": f"{username} Owner",
        "username": username,
        "state_code": "27",
        "password": PASSWORD,
        "confirm_password": PASSWORD,
    })
    assert res.status_code == 303


def _add_payment(app, tenant_id: int, amount_paise: int, *, status="captured", refunded_paise=0, sale_status=STATUS_COMPLETED, paid_at=None, invoice_no=None):
    with app.app_context():
        branch = db.session.scalar(select(Branch).where(Branch.tenant_id == tenant_id))
        paid_val = min(amount_paise, max(0, amount_paise - refunded_paise)) if status in ("captured", "partially_refunded") else 0
        pay_status = "paid" if paid_val >= amount_paise and amount_paise > 0 else ("partial" if paid_val > 0 else "unpaid")
        sale = Sale(
            tenant_id=tenant_id,
            branch_id=branch.id,
            reference="REF-" + uuid4().hex[:8],
            invoice_no=invoice_no or ("INV-" + uuid4().hex[:6]),
            business_date=(paid_at or utcnow()).date(),
            status=sale_status,
            voided_at=utcnow() if sale_status == STATUS_VOIDED else None,
            void_reason="Test void" if sale_status == STATUS_VOIDED else None,
            subtotal_paise=amount_paise,
            taxable_paise=amount_paise,
            total_paise=amount_paise,
            amount_paid_paise=paid_val,
            payment_status=pay_status,
        )
        db.session.add(sale)
        db.session.flush()
        payment = Payment(
            tenant_id=tenant_id,
            branch_id=branch.id,
            sale_id=sale.id,
            provider="manual",
            idempotency_key="vault-" + uuid4().hex[:16],
            amount_paise=amount_paise,
            amount_refunded_paise=refunded_paise,
            currency="INR",
            status=status,
            method="UPI",
            utr="UTR" + uuid4().hex[:10].upper(),
            paid_at=paid_at if paid_at is not None else (utcnow() if status != "failed" and status != "pending" else None),
        )
        db.session.add(payment)
        db.session.commit()
        return payment.id


def test_allocation_algorithm_exact_examples():
    # ₹500
    a500 = vault.allocate_denominations(50000)
    assert a500["counts"] == {500: 1, 200: 0, 100: 0, 50: 0, 20: 0, 10: 0}
    assert a500["remainder_paise"] == 0

    # ₹1,000
    a1000 = vault.allocate_denominations(100000)
    assert a1000["counts"] == {500: 2, 200: 0, 100: 0, 50: 0, 20: 0, 10: 0}
    assert a1000["remainder_paise"] == 0

    # ₹750
    a750 = vault.allocate_denominations(75000)
    assert a750["counts"] == {500: 1, 200: 1, 100: 0, 50: 1, 20: 0, 10: 0}
    assert a750["remainder_paise"] == 0

    # ₹1,870
    a1870 = vault.allocate_denominations(187000)
    assert a1870["counts"] == {500: 3, 200: 1, 100: 1, 50: 1, 20: 1, 10: 0}
    assert a1870["allocated_paise"] == 187000
    assert a1870["remainder_paise"] == 0

    # Non-representable remainder (₹1,877.50 -> ₹7.50 remainder preserved)
    a_rem = vault.allocate_denominations(187750)
    assert a_rem["counts"] == {500: 3, 200: 1, 100: 1, 50: 1, 20: 1, 10: 0}
    assert a_rem["remainder_paise"] == 750
    assert a_rem["allocated_paise"] + a_rem["remainder_paise"] == 187750


def test_100_note_bundle_limit_and_automatic_overflow_bundles():
    assert vault.split_into_bundles(0) == []
    assert vault.split_into_bundles(100) == [
        {"bundle_no": 1, "notes": 100, "full": True, "capacity": 100}
    ]
    b225 = vault.split_into_bundles(225)
    assert len(b225) == 3
    assert b225[0] == {"bundle_no": 1, "notes": 100, "full": True, "capacity": 100}
    assert b225[1] == {"bundle_no": 2, "notes": 100, "full": True, "capacity": 100}
    assert b225[2] == {"bundle_no": 3, "notes": 25, "full": False, "capacity": 100}


def test_vault_filters_statuses_refunds_voids_and_bundle_overflow(app, client):
    _signup(client, "vaultowner", "Vault Electronics")
    with app.app_context():
        tid = db.session.scalar(select(User.tenant_id).where(User.username == "vaultowner"))

    now = utcnow()
    # Eligible verified payments
    _add_payment(app, tid, 11250000, paid_at=now, invoice_no="INV-BIG")     # ₹1,12,500 -> 225 x ₹500 (3 bundles)
    _add_payment(app, tid, 187000, paid_at=now, invoice_no="INV-1870")      # ₹1,870 -> 3x500, 1x200, 1x100, 1x50, 1x20
    _add_payment(app, tid, 50750, paid_at=now, invoice_no="INV-REM")        # ₹507.50 -> 1x500 + ₹7.50 remainder
    # Partially refunded: ₹1,000 paid, ₹300 refunded -> net ₹700 (1x500, 1x200)
    _add_payment(app, tid, 100000, status="partially_refunded", refunded_paise=30000, paid_at=now, invoice_no="INV-PART")
    # Excluded payments
    _add_payment(app, tid, 50000, status="failed", paid_at=None, invoice_no="INV-FAIL")
    _add_payment(app, tid, 50000, status="pending", paid_at=None, invoice_no="INV-PEND")
    _add_payment(app, tid, 50000, status="refunded", refunded_paise=50000, paid_at=now, invoice_no="INV-REF")
    _add_payment(app, tid, 50000, status="captured", sale_status=STATUS_VOIDED, paid_at=now, invoice_no="INV-VOID")

    res = client.get("/payments/vault?period=30d")
    assert res.status_code == 200
    data = res.get_json()
    assert data["ok"] is True
    assert data["reconciled"] is True
    assert data["total_transactions"] == 4
    expected_total = 11250000 + 187000 + 50750 + 70000
    assert data["total_received_paise"] == expected_total
    assert data["remainder_paise"] == 750
    assert data["allocated_paise"] + data["remainder_paise"] == expected_total

    by_d = {d["denomination"]: d for d in data["denominations"]}
    # ₹500 notes: 225 + 3 + 1 + 1 = 230 notes -> 3 bundles (100, 100, 30)
    assert by_d[500]["total_notes"] == 230
    assert by_d[500]["bundle_count"] == 3
    assert [b["notes"] for b in by_d[500]["bundles"]] == [100, 100, 30]
    assert by_d[200]["total_notes"] == 2
    assert by_d[100]["total_notes"] == 1
    assert by_d[50]["total_notes"] == 1
    assert by_d[20]["total_notes"] == 1
    assert by_d[10]["total_notes"] == 0

    # Deterministic across repeated requests (page refresh)
    res2 = client.get("/payments/vault?period=30d")
    assert res2.get_json()["signature"] == data["signature"]
    assert res2.get_json()["denominations"] == data["denominations"]


def test_vault_date_filters_and_multitenant_isolation(app):
    client_a = app.test_client()
    client_b = app.test_client()
    _signup(client_a, "vault_a", "Shop A")
    _signup(client_b, "vault_b", "Shop B")
    with app.app_context():
        tid_a = db.session.scalar(select(User.tenant_id).where(User.username == "vault_a"))
        tid_b = db.session.scalar(select(User.tenant_id).where(User.username == "vault_b"))

    now = utcnow()
    yesterday = now - timedelta(days=1)
    old = now - timedelta(days=45)
    _add_payment(app, tid_a, 50000, paid_at=now)         # today ₹500
    _add_payment(app, tid_a, 20000, paid_at=yesterday)   # yesterday ₹200
    _add_payment(app, tid_a, 100000, paid_at=old)        # 45 days ago ₹1,000
    _add_payment(app, tid_b, 500000, paid_at=now)        # Tenant B ₹5,000

    assert client_a.get("/payments/vault?period=today").get_json()["total_received_paise"] == 50000
    assert client_a.get("/payments/vault?period=yesterday").get_json()["total_received_paise"] == 20000
    assert client_a.get("/payments/vault?period=7d").get_json()["total_received_paise"] == 70000
    assert client_a.get("/payments/vault?period=30d").get_json()["total_received_paise"] == 70000
    assert client_a.get("/payments/vault?period=all").get_json()["total_received_paise"] == 170000

    # Custom date range (using workspace IST business date, never raw UTC)
    from app.services.clock import utc_to_local
    y_iso = utc_to_local(yesterday, "Asia/Kolkata").date().isoformat()
    assert client_a.get(f"/payments/vault?period=custom&from={y_iso}&to={y_iso}").get_json()["total_received_paise"] == 20000

    # Invalid custom range returns 422
    assert client_a.get("/payments/vault?period=custom&from=2026-12-20&to=2026-12-10").status_code == 422

    # Tenant B only sees its own ₹5,000
    b_data = client_b.get("/payments/vault?period=all").get_json()
    assert b_data["total_received_paise"] == 500000
    assert b_data["total_transactions"] == 1


def test_dashboard_renders_vault_without_mixing_cash_in_hand(app, client):
    _signup(client, "dashvault", "Dash Vault Store")
    with app.app_context():
        tid = db.session.scalar(select(User.tenant_id).where(User.username == "dashvault"))
        settings = db.session.scalar(select(BusinessSettings).where(BusinessSettings.tenant_id == tid))
        settings.cash_balance_paise = 250000  # ₹2,500 physical cash
        db.session.commit()
    _add_payment(app, tid, 75000, paid_at=utcnow())  # ₹750 online

    html = client.get("/").get_data(as_text=True)
    assert "Live 3D Digital Money Vault" in html
    assert "₹750.00" in html
    assert "₹2,500.00" in html
    assert "/static/js/money-vault.js" in html
    assert "/static/css/vault.css" in html
    # Physical cash stays separate from online vault total
    assert client.get("/payments/vault?period=30d").get_json()["total_received_paise"] == 75000


def test_duplicate_webhook_counted_once_in_vault(app, owner, make_product, transaction_form):
    import hashlib, hmac, json
    from app.services import payments, sales
    with app.app_context():
        tenancy.set_context(1, 1)
        actor = db.session.get(User, owner)
        payments.save_config({
            "provider": "razorpay", "key_id": "rzp_test_vault", "key_secret": "vault-key",
            "webhook_secret": "whsec_vault", "is_enabled": "1",
        }, actor)
        product = make_product(selling_price="500.00", opening_stock="5")
        sale, _ = sales.create_sale(
            transaction_form(product.id, quantity="1", amount_paid="0"), actor.id, uuid4().hex[:24],
        )
        p = Payment(
            tenant_id=actor.tenant_id, branch_id=sale.branch_id, sale_id=sale.id,
            provider="razorpay", idempotency_key=uuid4().hex[:24],
            provider_order_id="order_vault_dup", amount_paise=sale.total_paise,
            currency="INR", status="pending", created_by=actor.id,
        )
        db.session.add(p)
        db.session.commit()
        expected_amount = sale.total_paise

        body = json.dumps({
            "event": "payment.captured",
            "payload": {"payment": {"entity": {
                "id": "pay_vault_dup", "order_id": "order_vault_dup",
                "amount": expected_amount, "currency": "INR", "status": "captured", "method": "upi",
            }}},
        }).encode()
        sig = hmac.new(b"whsec_vault", body, hashlib.sha256).hexdigest()

        assert payments.process_razorpay_webhook(body, sig, "evt_vdup_1") == (200, {"status": "captured"})
        assert payments.process_razorpay_webhook(body, sig, "evt_vdup_1") == (200, {"status": "duplicate"})
        assert payments.process_razorpay_webhook(body, sig, "evt_vdup_2") == (200, {"status": "already_captured"})

        v = vault.vault_summary(period_key="month", tenant_id=actor.tenant_id)
        assert v["total_transactions"] == 1
        assert v["total_received_paise"] == expected_amount
        assert v["reconciled"] is True
        by_d = {d["denomination"]: d for d in v["denominations"]}
        assert by_d[500]["total_notes"] == 1

