"""Cash payment management: recording, history, analytics, idempotency, RBAC and isolation."""
from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.extensions import db
from app.models import (
    AuditEvent,
    Branch,
    BusinessSettings,
    Payment,
    Sale,
    Tenant,
    User,
    utcnow,
)
from app.services import payments, sales, tally, tenancy
from app.services.clock import business_today, local_day_bounds_utc
from app.services.errors import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    ValidationError,
)

PASSWORD = "Test-only-Owner42!"
STAFF_PASSWORD = "Staff-Secret-99!"
TEST_TZ = "Asia/Kolkata"


@pytest.fixture(autouse=True)
def _isolate_workspace_context():
    """Keep the default workspace context even after a test logs in as another tenant."""
    token = tenancy.set_context(1, 1)
    yield
    tenancy.restore_context(token)


def _today():
    return business_today(TEST_TZ)


def _make_sale(make_product, transaction_form, *, price="100.00", gst_rate="0", opening="10", qty="1", **extra):
    product = make_product(
        sku="CASH-" + uuid4().hex[:8],
        opening_stock=opening,
        selling_price=price,
        gst_rate=gst_rate,
    )
    form = transaction_form(product.id, qty, **extra)
    sale, _ = sales.create_sale(form, None, uuid4().hex[:24])
    return product, sale


def _cash_form(amount, payment_date=None, confirm="1", **extra):
    date_value = payment_date or _today()
    return {
        "amount": amount,
        "payment_date": date_value.isoformat() if hasattr(date_value, "isoformat") else date_value,
        "confirm_received": confirm,
        **extra,
    }


def _staff(app, username, role):
    with app.app_context():
        user = User(tenant_id=1, branch_id=1, username=username, display_name=username.title(), role=role)
        user.set_password(STAFF_PASSWORD)
        db.session.add(user)
        db.session.commit()
        return user.id


def _login(client, username, password):
    response = client.post("/auth/login", data={"username": username, "password": password})
    assert response.status_code == 303
    return client


def _payments_for(sale_id):
    return db.session.scalars(
        select(Payment).where(Payment.sale_id == sale_id).order_by(Payment.id.asc())
    ).all()


# --------------------------------------------------------------------------- sale form integration


def test_sale_form_cash_full_payment_creates_captured_payment(app, logged_in, owner, make_product, transaction_form):
    with app.app_context():
        product = make_product(sku="FORM-CASH-" + uuid4().hex[:6], selling_price="100.00", gst_rate="0", opening_stock="10")
        product_id = product.id
    today = _today().isoformat()
    response = logged_in.post("/sales/new", data={
        "items[0][product_id]": str(product_id),
        "items[0][quantity]": "1",
        "business_date": today,
        "customer_name": "Asha Traders",
        "payment_method": "cash",
        "amount_paid": "100.00",
        "idempotency_key": uuid4().hex[:24],
    })
    assert response.status_code == 303
    assert response.headers["Location"].startswith("/sales/")
    with app.app_context():
        sale = db.session.scalar(select(Sale).order_by(Sale.id.desc()))
        assert sale.total_paise == 10000
        assert sale.amount_paid_paise == 10000
        assert sale.payment_status == "paid"
        rows = _payments_for(sale.id)
        assert len(rows) == 1
        payment = rows[0]
        assert payment.provider == "cash"
        assert payment.method == "CASH"
        assert payment.status == "captured"
        assert payment.amount_paise == 10000
        assert payment.created_by == owner
        assert payment.paid_at is not None
        assert payment.provider_order_id == f"CASH-1-{payment.id:06d}"
        assert payment.sale_id == sale.id
        events = db.session.scalars(select(AuditEvent).where(AuditEvent.entity_type == "payment")).all()
        cash_events = [e for e in events if e.event_type == "cash.payment_recorded"]
        assert len(cash_events) == 1
        assert cash_events[0].entity_id == payment.id
        assert cash_events[0].user_id == owner
        details = cash_events[0].details_json or ""
        assert "CASH-" in details and "10000" in details
        sale_event = db.session.scalar(select(AuditEvent).where(AuditEvent.event_type == "sale.created"))
        assert sale_event is not None and "cash" in (sale_event.details_json or "")
    # The cash book shows the new receipt with staff name and invoice link.
    page = logged_in.get("/payments/cash")
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert payment.provider_order_id in html
    assert sale.invoice_no in html
    assert "Asha Traders" in html
    assert "Test Owner" in html


def test_sale_form_cash_partial_payment_leaves_balance_outstanding(app, logged_in, make_product):
    with app.app_context():
        product = make_product(sku="FORM-PART-" + uuid4().hex[:6], selling_price="100.00", gst_rate="0", opening_stock="10")
        product_id = product.id
    response = logged_in.post("/sales/new", data={
        "items[0][product_id]": str(product_id),
        "items[0][quantity]": "1",
        "business_date": _today().isoformat(),
        "customer_name": "Partial Buyer",
        "payment_method": "cash",
        "amount_paid": "40.00",
        "idempotency_key": uuid4().hex[:24],
    })
    assert response.status_code == 303
    with app.app_context():
        sale = db.session.scalar(select(Sale).order_by(Sale.id.desc()))
        assert sale.total_paise == 10000
        assert sale.amount_paid_paise == 4000
        assert sale.payment_status == "partial"
        rows = _payments_for(sale.id)
        assert len(rows) == 1 and rows[0].amount_paise == 4000 and rows[0].provider == "cash"
        assert response.headers["Location"] == f"/sales/{sale.id}"
    detail = logged_in.get(f"/sales/{sale.id}")
    body = detail.get_data(as_text=True)
    assert detail.status_code == 200
    assert "Record cash payment" in body
    assert "CASH-1-" in body


def test_sale_form_digital_methods_stay_unpaid_and_redirect_for_verification(app, logged_in, make_product):
    with app.app_context():
        product = make_product(sku="FORM-DIG-" + uuid4().hex[:6], selling_price="100.00", gst_rate="0", opening_stock="10")
        product_id = product.id
    today = _today().isoformat()

    # UPI: recorded as unpaid, sent to manual reconciliation, never auto-captured.
    response = logged_in.post("/sales/new", data={
        "items[0][product_id]": str(product_id), "items[0][quantity]": "1",
        "business_date": today, "payment_method": "upi", "amount_paid": "100.00",
        "idempotency_key": uuid4().hex[:24],
    })
    assert response.status_code == 303
    with app.app_context():
        upi_sale = db.session.scalar(select(Sale).order_by(Sale.id.desc()))
        upi_sale_id = upi_sale.id
        assert upi_sale.amount_paid_paise == 0 and upi_sale.payment_status == "unpaid"
        assert _payments_for(upi_sale.id) == []
    assert response.headers["Location"] == f"/payments/reconcile/{upi_sale_id}"
    page = logged_in.get(response.headers["Location"])
    assert page.status_code == 200 and b"Reconcile" in page.data

    # Razorpay: recorded as unpaid, sent to the invoice Payments section for verification.
    response = logged_in.post("/sales/new", data={
        "items[0][product_id]": str(product_id), "items[0][quantity]": "1",
        "business_date": today, "payment_method": "razorpay", "amount_paid": "100.00",
        "idempotency_key": uuid4().hex[:24],
    })
    assert response.status_code == 303
    with app.app_context():
        rzp_sale = db.session.scalar(select(Sale).order_by(Sale.id.desc()))
        rzp_sale_id = rzp_sale.id
        assert rzp_sale.amount_paid_paise == 0 and rzp_sale.payment_status == "unpaid"
        assert _payments_for(rzp_sale.id) == []
    assert response.headers["Location"] == f"/sales/{rzp_sale_id}#payments"

    # Other digital/bank methods also stay unpaid and route to reconciliation.
    response = logged_in.post("/sales/new", data={
        "items[0][product_id]": str(product_id), "items[0][quantity]": "1",
        "business_date": today, "payment_method": "other", "amount_paid": "100.00",
        "idempotency_key": uuid4().hex[:24],
    })
    assert response.status_code == 303
    with app.app_context():
        other_sale = db.session.scalar(select(Sale).order_by(Sale.id.desc()))
        assert other_sale.amount_paid_paise == 0 and _payments_for(other_sale.id) == []

    # Backward compatibility: a blank method keeps the legacy settled-sale import
    # behaviour (amount_paid updates the invoice with no Payment row).
    response = logged_in.post("/sales/new", data={
        "items[0][product_id]": str(product_id), "items[0][quantity]": "1",
        "business_date": today, "amount_paid": "100.00",
        "idempotency_key": uuid4().hex[:24],
    })
    assert response.status_code == 303
    with app.app_context():
        legacy = db.session.scalar(select(Sale).order_by(Sale.id.desc()))
        assert legacy.amount_paid_paise == 10000 and legacy.payment_status == "paid"
        assert _payments_for(legacy.id) == []
        # None of the cash totals were inflated by these non-cash or legacy sales.
        dash = payments.cash_dashboard()
        assert dash["ranges"]["today"]["amounts"]["cash"] == 0
        assert dash["ranges"]["today"]["amounts"]["upi"] == 0


# --------------------------------------------------------------------------- recording cash against invoices


def test_record_cash_full_partial_multiple_payments(app, owner, make_product, transaction_form):
    with app.app_context():
        actor = db.session.get(User, owner)
        _, sale = _make_sale(make_product, transaction_form, amount_paid="0")
        sale_id = sale.id

        first, created = payments.record_cash_payment(
            sale_id, _cash_form("30.00", note="Counter receipt 1"), actor, uuid4().hex[:24],
        )
        assert created is True
        assert first.provider == "cash" and first.method == "CASH" and first.status == "captured"
        assert first.amount_paise == 3000 and first.created_by == actor.id
        assert first.provider_order_id == f"CASH-1-{first.id:06d}"
        assert first.paid_at is not None
        sale = db.session.get(Sale, sale_id)
        assert sale.amount_paid_paise == 3000 and sale.payment_status == "partial"
        assert payments.invoice_balance_paise(sale) == 7000

        second, created = payments.record_cash_payment(
            sale_id, _cash_form("70.00", note="Counter receipt 2"), actor, uuid4().hex[:24],
        )
        assert created is True and second.id != first.id
        assert second.provider_order_id != first.provider_order_id
        db.session.refresh(sale)
        assert sale.amount_paid_paise == 10000 and sale.payment_status == "paid"
        assert payments.invoice_balance_paise(sale) == 0

        history = payments.sale_payment_history(sale_id)
        assert len(history) == 2
        assert {item["payment"].id for item in history} == {first.id, second.id}
        assert all(item["payment"].provider == "cash" for item in history)

        # Once fully paid, no further cash can be recorded.
        with pytest.raises(ConflictError):
            payments.record_cash_payment(sale_id, _cash_form("10.00"), actor, uuid4().hex[:24])
        assert len(_payments_for(sale_id)) == 2
        assert db.session.get(Sale, sale_id).amount_paid_paise == 10000


def test_record_cash_is_idempotent_and_rejects_key_reuse_with_different_details(app, owner, make_product, transaction_form):
    with app.app_context():
        actor = db.session.get(User, owner)
        _, sale = _make_sale(make_product, transaction_form, amount_paid="0")
        sale_id = sale.id
        key = "cash-retry-" + uuid4().hex[:12]

        first, created = payments.record_cash_payment(sale_id, _cash_form("40.00"), actor, key)
        assert created is True
        retry, again = payments.record_cash_payment(sale_id, _cash_form("40.00"), actor, key)
        assert again is False
        assert retry.id == first.id
        rows = _payments_for(sale_id)
        assert len(rows) == 1 and rows[0].amount_paise == 4000
        sale = db.session.get(Sale, sale_id)
        assert sale.amount_paid_paise == 4000 and sale.payment_status == "partial"

        # Same key for a different amount must not silently create or alter anything.
        with pytest.raises(ConflictError):
            payments.record_cash_payment(sale_id, _cash_form("45.00"), actor, key)
        assert len(_payments_for(sale_id)) == 1
        assert db.session.get(Sale, sale_id).amount_paid_paise == 4000
        assert db.session.scalar(
            select(func.count(AuditEvent.id)).where(AuditEvent.event_type == "cash.payment_recorded")
        ) == 1


def test_retry_of_full_settling_cash_payment_returns_original_instead_of_error(app, owner, make_product, transaction_form):
    with app.app_context():
        actor = db.session.get(User, owner)
        _, sale = _make_sale(make_product, transaction_form, amount_paid="0")
        sale_id = sale.id
        key = "cash-full-retry-" + uuid4().hex[:12]

        first, created = payments.record_cash_payment(sale_id, _cash_form("100.00"), actor, key)
        assert created is True
        settled = db.session.get(Sale, sale_id)
        assert settled.amount_paid_paise == 10000 and settled.payment_status == "paid"

        # A network retry of the request that settled the invoice must replay the
        # original payment, not fail with "already fully paid".
        retry, again = payments.record_cash_payment(sale_id, _cash_form("100.00"), actor, key)
        assert again is False and retry.id == first.id
        assert len(_payments_for(sale_id)) == 1
        assert db.session.get(Sale, sale_id).amount_paid_paise == 10000

        # A brand-new request still cannot add cash to a fully paid invoice.
        with pytest.raises(ConflictError):
            payments.record_cash_payment(sale_id, _cash_form("10.00"), actor, "cash-new-" + uuid4().hex[:12])
        assert len(_payments_for(sale_id)) == 1


def test_record_cash_route_is_idempotent_on_double_submit(app, logged_in, owner, make_product, transaction_form):
    with app.app_context():
        _, sale = _make_sale(make_product, transaction_form, amount_paid="0")
        sale_id, invoice_no = sale.id, sale.invoice_no
    page = logged_in.get(f"/payments/sales/{sale_id}/cash")
    assert page.status_code == 200
    body = page.get_data(as_text=True)
    assert 'name="idempotency_key"' in body and 'name="confirm_received"' in body
    assert invoice_no in body

    form = _cash_form("50.00", note="Route double click", idempotency_key="route-key-" + uuid4().hex[:12])
    first = logged_in.post(f"/payments/sales/{sale_id}/cash", data=form)
    second = logged_in.post(f"/payments/sales/{sale_id}/cash", data=form)
    assert first.status_code == 303 and first.headers["Location"] == "/payments/cash"
    assert second.status_code == 303 and second.headers["Location"] == "/payments/cash"
    with app.app_context():
        rows = _payments_for(sale_id)
        assert len(rows) == 1 and rows[0].amount_paise == 5000
        sale = db.session.get(Sale, sale_id)
        assert sale.amount_paid_paise == 5000 and sale.payment_status == "partial"


def test_record_cash_validation_rules(app, owner, make_product, transaction_form):
    with app.app_context():
        actor = db.session.get(User, owner)
        _, sale = _make_sale(make_product, transaction_form, amount_paid="0")
        sale_id = sale.id
        tomorrow = _today() + timedelta(days=1)
        yesterday = _today() - timedelta(days=1)

        with pytest.raises(ValidationError) as exc:
            payments.record_cash_payment(sale_id, _cash_form("100.01"), actor, uuid4().hex[:24])
        assert "amount" in exc.value.field_errors
        with pytest.raises(ValidationError) as exc:
            payments.record_cash_payment(sale_id, _cash_form("0"), actor, uuid4().hex[:24])
        assert "amount" in exc.value.field_errors
        with pytest.raises(ValidationError) as exc:
            payments.record_cash_payment(sale_id, _cash_form("-5.00"), actor, uuid4().hex[:24])
        assert "amount" in exc.value.field_errors
        with pytest.raises(ValidationError) as exc:
            payments.record_cash_payment(sale_id, _cash_form("10.00", payment_date=tomorrow), actor, uuid4().hex[:24])
        assert "payment_date" in exc.value.field_errors
        with pytest.raises(ValidationError) as exc:
            payments.record_cash_payment(sale_id, _cash_form("10.00", confirm=""), actor, uuid4().hex[:24])
        assert "confirm_received" in exc.value.field_errors
        with pytest.raises(ValidationError):
            payments.record_cash_payment(sale_id, _cash_form("10.00"), actor, "short")
        assert _payments_for(sale_id) == []
        sale = db.session.get(Sale, sale_id)
        assert sale.amount_paid_paise == 0 and sale.payment_status == "unpaid"

        # A past date is accepted and stored at the current local time on that date.
        past_payment, created = payments.record_cash_payment(
            sale_id, _cash_form("10.00", payment_date=yesterday), actor, uuid4().hex[:24],
        )
        assert created is True and past_payment.paid_at is not None
        start_utc, end_utc = local_day_bounds_utc(yesterday, TEST_TZ)
        assert start_utc <= past_payment.paid_at < end_utc

        # Voided invoices cannot take a cash payment.
        _, void_sale = _make_sale(make_product, transaction_form, amount_paid="0")
        sales.void_sale(void_sale.id, "Recorded by mistake", actor.id)
        before = db.session.scalar(select(func.count(Payment.id)))
        with pytest.raises(ConflictError):
            payments.record_cash_payment(void_sale.id, _cash_form("10.00"), actor, uuid4().hex[:24])
        assert db.session.scalar(select(func.count(Payment.id))) == before

        # A role without payments.manage cannot record cash.
        accountant = User(tenant_id=1, branch_id=1, username="acct-service", display_name="Acct", role="accountant")
        accountant.set_password(STAFF_PASSWORD)
        db.session.add(accountant)
        db.session.commit()
        with pytest.raises(ForbiddenError):
            payments.record_cash_payment(sale_id, _cash_form("10.00"), accountant, uuid4().hex[:24])


# --------------------------------------------------------------------------- analytics from real payments


def test_cash_dashboard_uses_captured_payment_records_only(app, owner, make_product, transaction_form):
    with app.app_context():
        actor = db.session.get(User, owner)
        today = _today()
        week_start = today - timedelta(days=today.weekday())
        month_start = today.replace(day=1)
        yesterday = today - timedelta(days=1)
        old_day = month_start - timedelta(days=5)

        _, s_today = _make_sale(make_product, transaction_form, amount_paid="0", customer_name="Today Buyer")
        _, s_yest = _make_sale(make_product, transaction_form, amount_paid="0", customer_name="Yesterday Buyer")
        _, s_old = _make_sale(make_product, transaction_form, amount_paid="0", customer_name="Old Buyer")
        _, s_upi = _make_sale(make_product, transaction_form, amount_paid="0", customer_name="UPI Buyer")
        _, s_unpaid = _make_sale(make_product, transaction_form, amount_paid="0", customer_name="Unpaid Buyer")

        p_today, _ = payments.record_cash_payment(s_today.id, _cash_form("60.00", payment_date=today), actor, uuid4().hex[:24])
        p_yest, _ = payments.record_cash_payment(s_yest.id, _cash_form("25.00", payment_date=yesterday), actor, uuid4().hex[:24])
        p_old, _ = payments.record_cash_payment(s_old.id, _cash_form("15.00", payment_date=old_day), actor, uuid4().hex[:24])
        # Non-captured/voided noise that must never be counted.
        db.session.add(Payment(
            tenant_id=1, branch_id=1, sale_id=s_unpaid.id, provider="cash", method="CASH",
            idempotency_key="failed-" + uuid4().hex[:10], amount_paise=99900, currency="INR",
            status="failed", created_by=actor.id,
        ))
        db.session.add(Payment(
            tenant_id=1, branch_id=1, sale_id=s_unpaid.id, provider="cash", method="CASH",
            idempotency_key="pending-" + uuid4().hex[:10], amount_paise=88800, currency="INR",
            status="pending", created_by=actor.id,
        ))
        db.session.commit()
        # A real UPI reconciliation (bank credit) must land in UPI, never in cash.
        payments.reconcile_invoice(
            s_upi.id, _cash_form("100.00", payment_date=today, utr="UPICASH0001"), actor
        )
        _, s_void = _make_sale(make_product, transaction_form, amount_paid="0", customer_name="Void Buyer")
        sales.void_sale(s_void.id, "Voided before payment noise", actor.id)
        # Noise: a captured-looking CASH row attached to a voided invoice.
        db.session.add(Payment(
            tenant_id=1, branch_id=1, sale_id=s_void.id, provider="cash", method="CASH",
            idempotency_key="void-cash-" + uuid4().hex[:10], provider_order_id="CASH-VOID-NOISE",
            amount_paise=55500, currency="INR", status="captured", paid_at=utcnow(), created_by=actor.id,
        ))
        db.session.commit()

        dash = payments.cash_dashboard()
        amounts = {key: dash["ranges"][key]["amounts"] for key in ("today", "week", "month")}
        counts = {key: dash["ranges"][key]["counts"] for key in ("today", "week", "month")}

        assert amounts["today"]["cash"] == 6000 and counts["today"]["cash"] == 1
        assert amounts["today"]["upi"] == 10000 and counts["today"]["upi"] == 1
        assert amounts["today"]["other"] == 0
        assert amounts["today"]["total"] == 16000

        expected_week = 6000 + (2500 if yesterday >= week_start else 0)
        expected_month = 6000 + (2500 if yesterday >= month_start else 0)
        assert amounts["week"]["cash"] == expected_week
        assert amounts["month"]["cash"] == expected_month
        # Old payment is outside today/week/month but is still visible in history.
        assert p_old.amount_paise == 1500
        assert dash["cash_today_paise"] == 6000 and dash["cash_today_count"] == 1
        assert dash["cash_pending_paise"] == 0

        references = {row["reference"] for row in dash["rows"]}
        assert p_today.provider_order_id in references
        assert p_yest.provider_order_id in references
        assert p_old.provider_order_id in references
        assert all(row["payment"].provider == "cash" for row in dash["rows"])
        # The voided invoice's cash receipt is excluded from history and totals.
        void_payment = db.session.scalar(select(Payment).where(Payment.sale_id == s_void.id))
        assert void_payment.provider_order_id not in references
        assert all(row["sale"].id != s_void.id for row in dash["rows"])
        # Invoice totals of unpaid/partial sales never inflate any collected bucket;
        # the separate outstanding figure is the sum of remaining invoice balances.
        assert dash["outstanding_paise"] == 30000  # 40 + 75 + 85 + 100 remaining
        assert dash["outstanding_invoices"] == 4
        row_today = next(row for row in dash["rows"] if row["payment"].id == p_today.id)
        assert row_today["invoice_no"] == s_today.invoice_no
        assert row_today["customer_name"] == "Today Buyer"
        assert row_today["recorded_by"] == "Test Owner"
        assert row_today["invoice_payment_status"] == "partial"

        # A partial cash refund reduces the net cash figure and keeps the receipt visible.
        refund, created = payments.initiate_refund(
            p_today.id, {"amount": "20.00", "reason": "Returned one item", "manual_reference": "CASHREF-001"},
            actor, uuid4().hex[:24],
        )
        assert created is True and refund.method == "CASH" and refund.manual_reference == "CASHREF-001"
        db.session.refresh(p_today)
        assert p_today.status == "partially_refunded" and p_today.amount_refunded_paise == 2000
        dash = payments.cash_dashboard()
        assert dash["ranges"]["today"]["amounts"]["cash"] == 4000
        row_today = next(row for row in dash["rows"] if row["payment"].id == p_today.id)
        assert row_today["refunded_paise"] == 2000 and row_today["net_paise"] == 4000
        assert row_today["payment"].status == "partially_refunded"


def test_cash_route_filters_history_and_handles_bad_dates(app, logged_in, owner, make_product, transaction_form):
    with app.app_context():
        actor = db.session.get(User, owner)
        today = _today()
        _, sale_a = _make_sale(make_product, transaction_form, amount_paid="0", customer_name="Alpha Customer")
        _, sale_b = _make_sale(make_product, transaction_form, amount_paid="0", customer_name="Beta Customer")
        pay_a, _ = payments.record_cash_payment(sale_a.id, _cash_form("10.00", payment_date=today), actor, uuid4().hex[:24])
        pay_b, _ = payments.record_cash_payment(sale_b.id, _cash_form("20.00", payment_date=today), actor, uuid4().hex[:24])
        ref_a, ref_b = pay_a.provider_order_id, pay_b.provider_order_id
        invoice_a, invoice_b = sale_a.invoice_no, sale_b.invoice_no

    page = logged_in.get("/payments/cash?q=Alpha")
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert ref_a in html and invoice_a in html
    assert ref_b not in html and invoice_b not in html

    # Search by generated cash reference and invoice number also works.
    assert ref_b in logged_in.get(f"/payments/cash?q={ref_b}").get_data(as_text=True)
    assert invoice_a in logged_in.get(f"/payments/cash?q={invoice_a}").get_data(as_text=True)

    # Invalid dates are reported without breaking the page.
    bad = logged_in.get("/payments/cash?from=not-a-date&to=2026-13-40")
    assert bad.status_code == 200
    assert "not valid" in bad.get_data(as_text=True)
    # Reversed range is rejected with a clear filter message.
    reversed_page = logged_in.get("/payments/cash?from=2026-12-31&to=2026-01-01")
    assert "must be on or before" in reversed_page.get_data(as_text=True)
    # CSP stays strict and the page carries no inline style/script.
    headers = page.headers
    assert "script-src 'self';" in headers["Content-Security-Policy"]
    assert "style-src 'self';" in headers["Content-Security-Policy"]
    assert "style=" not in html


# --------------------------------------------------------------------------- RBAC and tenant isolation


def test_cash_routes_enforce_auth_and_permissions(app, owner, make_product, transaction_form):
    with app.app_context():
        _, sale = _make_sale(make_product, transaction_form, amount_paid="0")
        sale_id = sale.id
    _staff(app, "cashier-cash", "cashier")
    _staff(app, "accountant-cash", "accountant")
    _staff(app, "inventory-cash", "inventory_manager")

    anon = app.test_client()
    for method, path, data in (
        ("get", "/payments/cash", {}),
        ("get", f"/payments/sales/{sale_id}/cash", {}),
        ("post", f"/payments/sales/{sale_id}/cash", _cash_form("10.00")),
    ):
        response = getattr(anon, method)(path, data=data)
        assert response.status_code in (302, 303)
        assert "/auth/login" in response.headers["Location"]

    # Inventory manager has no payments access at all.
    inv = _login(app.test_client(), "inventory-cash", STAFF_PASSWORD)
    assert inv.get("/payments/cash").status_code == 403
    assert inv.get(f"/payments/sales/{sale_id}/cash").status_code == 403

    # Accountant can read the cash book but cannot record cash (no payments.manage).
    acct = _login(app.test_client(), "accountant-cash", STAFF_PASSWORD)
    assert acct.get("/payments/cash").status_code == 200
    assert acct.get(f"/payments/sales/{sale_id}/cash").status_code == 403
    assert acct.post(f"/payments/sales/{sale_id}/cash", data=_cash_form("10.00")).status_code == 403

    # Cashier can view the cash book and record cash.
    cashier = _login(app.test_client(), "cashier-cash", STAFF_PASSWORD)
    assert cashier.get("/payments/cash").status_code == 200
    response = cashier.post(f"/payments/sales/{sale_id}/cash", data=_cash_form(
        "30.00", idempotency_key="cashier-key-" + uuid4().hex[:12],
    ))
    assert response.status_code == 303 and response.headers["Location"] == "/payments/cash"
    with app.app_context():
        rows = _payments_for(sale_id)
        assert len(rows) == 1 and rows[0].amount_paise == 3000
        cashier_user = db.session.scalar(select(User).where(User.username == "cashier-cash"))
        assert rows[0].created_by == cashier_user.id
        assert db.session.get(Sale, sale_id).amount_paid_paise == 3000


def test_cash_payments_are_tenant_isolated(app, owner, make_product, transaction_form):
    with app.app_context():
        actor1 = db.session.get(User, owner)
        _, sale1 = _make_sale(make_product, transaction_form, amount_paid="0", customer_name="Tenant One Buyer")
        payments.record_cash_payment(sale1.id, _cash_form("50.00"), actor1, uuid4().hex[:24])
        sale1_id = sale1.id

        tenant2 = Tenant(id=2, name="Cash Tenant Two", slug="cash-tenant-two")
        db.session.add(tenant2)
        db.session.flush()
        branch2 = Branch(tenant_id=2, name="Tenant Two Main", code="MAIN", state_code="27", is_default=True)
        db.session.add(branch2)
        db.session.flush()
        owner2 = User(tenant_id=2, branch_id=branch2.id, username="cash-owner-2", display_name="Owner Two", role="owner")
        owner2.set_password(STAFF_PASSWORD)
        db.session.add(owner2)
        db.session.commit()
        token = tenancy.set_context(2, branch2.id)
        try:
            product2 = make_product(sku="T2-CASH-" + uuid4().hex[:6], selling_price="100.00", gst_rate="0", opening_stock="5")
            sale2, _ = sales.create_sale(
                transaction_form(product2.id, "1", amount_paid="0", customer_name="Tenant Two Buyer"),
                None, uuid4().hex[:24],
            )
            # Tenant 2 cannot record cash against tenant 1's invoice.
            with pytest.raises(NotFoundError):
                payments.record_cash_payment(sale1_id, _cash_form("10.00"), owner2, uuid4().hex[:24])
            pay2, _ = payments.record_cash_payment(sale2.id, _cash_form("70.00"), owner2, uuid4().hex[:24])
            pay2_ref = pay2.provider_order_id
            dash2 = payments.cash_dashboard()
            assert dash2["ranges"]["today"]["amounts"]["cash"] == 7000
            assert len(dash2["rows"]) == 1 and dash2["rows"][0]["customer_name"] == "Tenant Two Buyer"
            assert dash2["rows"][0]["reference"] == pay2_ref
        finally:
            tenancy.restore_context(token)

    # Tenant 1's cash book never shows tenant 2's payment or invoice.
    client = _login(app.test_client(), "cash-owner-2", STAFF_PASSWORD)
    page = client.get("/payments/cash")
    assert page.status_code == 200
    body = page.get_data(as_text=True)
    assert pay2_ref in body and "Tenant Two Buyer" in body
    assert "CASH-1-" not in body and "Tenant One Buyer" not in body
    # Tenant 2 cannot open tenant 1's invoice cash form.
    assert client.get(f"/payments/sales/{sale1_id}/cash").status_code == 404


# --------------------------------------------------------------------------- Tally accounting integration


def test_tally_routes_cash_receipts_and_refunds_to_cash_ledger(app, owner, make_product, transaction_form):
    with app.app_context():
        actor = db.session.get(User, owner)
        today = _today()
        _, sale_cash = _make_sale(make_product, transaction_form, amount_paid="0", customer_name="Cash Ledger Buyer")
        _, sale_upi = _make_sale(make_product, transaction_form, amount_paid="0", customer_name="Bank Ledger Buyer")
        cash_payment, _ = payments.record_cash_payment(sale_cash.id, _cash_form("100.00"), actor, uuid4().hex[:24])
        upi_payment = payments.reconcile_invoice(
            sale_upi.id, _cash_form("100.00", utr="TALLYUPIREF1"), actor,
        )

        receipts = tally.build_receipt_vouchers(today, today, {})
        by_id = {voucher["number"]: voucher for voucher in receipts}
        cash_voucher = by_id[f"RCT-{cash_payment.id}"]
        upi_voucher = by_id[f"RCT-{upi_payment.id}"]
        cash_ledgers = {entry["ledger"] for entry in cash_voucher["entries"] if entry["debit"]}
        upi_ledgers = {entry["ledger"] for entry in upi_voucher["entries"] if entry["debit"]}
        assert cash_ledgers == {"Cash Account"}
        assert upi_ledgers == {"Bank Account"}

        # Custom ledger mapping is still honoured for the cash ledger.
        from types import SimpleNamespace
        mappings = {("ledger", "cash"): SimpleNamespace(tally_name="Counter Cash")}
        mapped = {v["number"]: v for v in tally.build_receipt_vouchers(today, today, mappings)}
        assert {e["ledger"] for e in mapped[f"RCT-{cash_payment.id}"]["entries"] if e["debit"]} == {"Counter Cash"}

        # A cash refund credits the Cash ledger rather than the Bank ledger.
        payments.initiate_refund(
            cash_payment.id, {"amount": "40.00", "reason": "Cash returned", "manual_reference": "CASHREF-TALLY"},
            actor, uuid4().hex[:24],
        )
        payment_vouchers = tally.build_payment_vouchers(today, today, {})
        assert len(payment_vouchers) == 1
        credit_ledgers = {e["ledger"] for e in payment_vouchers[0]["entries"] if not e["debit"]}
        assert credit_ledgers == {"Cash Account"}

        # Preview and XML export validate and balance.
        preview = tally.preview("receipts", today, today)
        assert not preview["errors"] and preview["totals"]["count"] == 2
        exported = tally.export_tally("receipts", "xml", today, today, actor)
        xml_text = exported["content"].decode()
        assert "Cash Account" in xml_text and "Bank Account" in xml_text
        # Each voucher balances (total debits equal total credits).
        for voucher in receipts:
            debits = sum(e["amount_paise"] for e in voucher["entries"] if e["debit"])
            credits = sum(e["amount_paise"] for e in voucher["entries"] if not e["debit"])
            assert debits == credits == 10000
