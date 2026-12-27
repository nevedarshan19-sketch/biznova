"""Manual UPI reconciliation: dynamic QR, dashboard, reconciliation and isolation."""
import json
import urllib.parse
from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.extensions import db
from app.models import AuditEvent, Branch, Payment, Sale, Tenant, User
from app.services import payments, reports, sales, tally, tenancy
from app.services.clock import business_today
from app.services.errors import (
    ConflictError, ForbiddenError, NotFoundError, ValidationError,
)

PASSWORD = "Test-only-Owner42!"
STAFF_PASSWORD = "Staff-Secret-99!"
TODAY = business_today("Asia/Kolkata")


def _create_sale(make_product, transaction_form, *, price="100.00", gst_rate="18", qty="1", opening="10", **extra):
    product = make_product(
        sku="UPI-" + uuid4().hex[:8], opening_stock=opening, selling_price=price, gst_rate=gst_rate,
    )
    form = transaction_form(product.id, qty, **extra)
    sale, _ = sales.create_sale(form, None, uuid4().hex[:24])
    return product, sale


def _configure_manual(app, owner_id, vpa="shop@okaxis", payee="Test Shop", enabled="1"):
    with app.app_context():
        actor = db.session.get(User, owner_id)
        payments.save_config({
            "provider": "manual", "upi_vpa": vpa, "payee_name": payee, "is_enabled": enabled,
        }, actor)


def _form(utr, amount, payment_date=None, confirm="1"):
    return {
        "utr": utr,
        "amount": amount,
        "payment_date": (payment_date or TODAY).isoformat() if hasattr(payment_date or TODAY, "isoformat") else payment_date,
        "confirm_received": confirm,
    }


def _staff_user(app, username, role):
    with app.app_context():
        user = User(
            tenant_id=1, branch_id=1, username=username, display_name=username.title(), role=role,
        )
        user.set_password(STAFF_PASSWORD)
        db.session.add(user)
        db.session.commit()
        return user.id


def _login(client, username, password):
    response = client.post("/auth/login", data={"username": username, "password": password})
    assert response.status_code == 303
    return client


def _count_payments(**filters):
    stmt = select(func.count(Payment.id))
    for key, value in filters.items():
        stmt = stmt.where(getattr(Payment, key) == value)
    return int(db.session.scalar(stmt) or 0)


# --------------------------------------------------------------------------- dynamic UPI QR

def test_dynamic_upi_qr_contains_invoice_details_and_never_marks_paid(app, owner, make_product, transaction_form):
    with app.app_context():
        actor = db.session.get(User, owner)
        _, sale = _create_sale(make_product, transaction_form, amount_paid="0")
        sale_id, invoice_no = sale.id, sale.invoice_no
        assert db.session.get(Sale, sale_id).total_paise == 11800

        with pytest.raises(payments.PaymentNotConfigured):
            payments.upi_payment_details(sale_id)
        payments.save_config({
            "provider": "manual", "upi_vpa": "shop@okaxis", "payee_name": "Test Shop", "is_enabled": "1",
        }, actor)

        details = payments.upi_payment_details(sale_id)
        parsed = urllib.parse.urlparse(details["upi_uri"])
        params = urllib.parse.parse_qs(parsed.query)
        assert parsed.scheme == "upi" and parsed.netloc == "pay"
        assert params["pa"] == ["shop@okaxis"]
        assert params["pn"] == ["Test Shop"]
        assert params["am"] == ["118.00"]
        assert params["cu"] == ["INR"]
        assert invoice_no in params["tn"][0]
        assert details["invoice_no"] == invoice_no
        assert details["upi_vpa"] == "shop@okaxis" and details["payee_name"] == "Test Shop"
        assert details["amount_paise"] == 11800 and details["outstanding_paise"] == 11800

        png = payments.upi_qr_png(sale_id)
        assert png.startswith(b"\x89PNG\r\n\x1a\n")

        # Partial-amount QR is allowed and carries the exact partial amount.
        partial = payments.upi_payment_details(sale_id, amount_paise=5000)
        assert urllib.parse.parse_qs(urllib.parse.urlparse(partial["upi_uri"]).query)["am"] == ["50.00"]
        assert partial["amount_paise"] == 5000 and partial["outstanding_paise"] == 11800

        for bad in (0, -100, 11801):
            with pytest.raises(ValidationError):
                payments.upi_payment_details(sale_id, amount_paise=bad)

        # Generating QR data must never change invoice payment state.
        db.session.expire_all()
        fresh = db.session.get(Sale, sale_id)
        assert fresh.amount_paid_paise == 0 and fresh.payment_status == "unpaid"
        assert _count_payments(sale_id=sale_id) == 0

        # A fully paid invoice no longer gets a QR.
        payments.reconcile_invoice(sale_id, _form("QRPAID0001", "118.00"), actor)
        with pytest.raises(ConflictError):
            payments.upi_payment_details(sale_id)


# --------------------------------------------------------------------------- reconciliation service

def test_full_partial_multiple_reconciliation_dashboard_metrics_and_history(app, owner, make_product, transaction_form):
    with app.app_context():
        actor = db.session.get(User, owner)
        payments.save_config({
            "provider": "manual", "upi_vpa": "shop@okaxis", "payee_name": "Test Shop", "is_enabled": "1",
        }, actor)
        _, unpaid_a = _create_sale(make_product, transaction_form, amount_paid="0", customer_name="Ravi Kumar")
        _, unpaid_b = _create_sale(make_product, transaction_form, amount_paid="0", customer_name="Meera Stores")
        _, partial_c = _create_sale(make_product, transaction_form, amount_paid="40.00", customer_name="Partial Buyer")
        _, paid_d = _create_sale(make_product, transaction_form, amount_paid="118.00", customer_name="Paid Buyer")
        ids = {"a": unpaid_a.id, "b": unpaid_b.id, "c": partial_c.id, "d": paid_d.id}
        invoices = {k: db.session.get(Sale, v).invoice_no for k, v in ids.items()}

        data = payments.reconciliation_dashboard()
        assert data["total_outstanding_paise"] == 11800 + 11800 + 7800
        assert data["total_reconciled_paise"] == 0
        assert data["pending_invoices"] == 2
        assert data["partially_paid_invoices"] == 1
        assert data["reconciled_invoices"] == 1
        assert data["history"] == []
        open_ids = {row["sale"].id for row in data["invoices"]}
        assert open_ids == {ids["a"], ids["b"], ids["c"]}
        row_c = next(row for row in data["invoices"] if row["sale"].id == ids["c"])
        assert row_c["payment_status"] == "partial"
        assert row_c["reconciliation_status"] == "partially_reconciled"
        assert row_c["balance_paise"] == 7800 and row_c["paid_paise"] == 4000

        # Partial payment: still not marked paid.
        first = payments.reconcile_invoice(ids["a"], _form("UTR000001", "50.00"), actor)
        assert first.provider == "manual" and first.status == "captured" and first.method == "UPI"
        assert first.utr == "UTR000001" and first.amount_paise == 5000 and first.vpa == "shop@okaxis"
        assert first.created_by == actor.id and first.paid_at.date() == TODAY
        a = db.session.get(Sale, ids["a"])
        assert a.amount_paid_paise == 5000 and a.payment_status == "partial"
        assert a.balance_due_paise == 6800

        data = payments.reconciliation_dashboard()
        assert data["total_outstanding_paise"] == 26400
        assert data["total_reconciled_paise"] == 5000
        assert data["pending_invoices"] == 1
        assert data["partially_paid_invoices"] == 2
        row_a = next(row for row in data["invoices"] if row["sale"].id == ids["a"])
        assert row_a["balance_paise"] == 6800 and row_a["reconciliation_status"] == "partially_reconciled"
        assert row_a["utr_text"] == "UTR000001"
        assert len(data["history"]) == 1
        history = data["history"][0]
        assert history["payment"].id == first.id and history["sale"].id == ids["a"]
        assert history["staff_name"] == "Test Owner"

        # Second payment on the same invoice settles the remaining balance.
        second = payments.reconcile_invoice(ids["a"], _form("UTR000002", "68.00"), actor)
        assert second.id != first.id and second.amount_paise == 6800
        a = db.session.get(Sale, ids["a"])
        assert a.amount_paid_paise == 11800 and a.payment_status == "paid" and a.balance_due_paise == 0
        assert _count_payments(sale_id=ids["a"], status="captured") == 2

        data = payments.reconciliation_dashboard()
        assert data["total_outstanding_paise"] == 19600
        assert data["total_reconciled_paise"] == 11800
        assert data["pending_invoices"] == 1
        assert data["partially_paid_invoices"] == 1
        assert data["reconciled_invoices"] == 2
        assert {row["sale"].id for row in data["invoices"]} == {ids["b"], ids["c"]}
        paid_rows = payments.reconciliation_dashboard(status="paid")["invoices"]
        assert {row["sale"].id for row in paid_rows} == {ids["a"], ids["d"]}
        paid_a = next(row for row in paid_rows if row["sale"].id == ids["a"])
        assert paid_a["payment_status"] == "paid" and paid_a["reconciliation_label"] == "Reconciled"
        assert "UTR000001" in paid_a["utr_text"] and "UTR000002" in paid_a["utr_text"]

        # Excess payment is rejected and never partially applied.
        before_count = _count_payments()
        with pytest.raises(ValidationError) as exc:
            payments.reconcile_invoice(ids["b"], _form("UTREXCESS1", "118.01"), actor)
        assert "Excess" in exc.value.field_errors.get("amount", "")
        assert _count_payments() == before_count
        b = db.session.get(Sale, ids["b"])
        assert b.amount_paid_paise == 0 and b.payment_status == "unpaid"

        # Duplicate UTR is rejected case-insensitively, even on another invoice.
        with pytest.raises(ConflictError):
            payments.reconcile_invoice(ids["b"], _form("utr000001", "10.00"), actor)
        assert _count_payments() == before_count
        assert db.session.get(Sale, ids["b"]).amount_paid_paise == 0

        # Multiple partial payments on B, then excess above remaining is rejected.
        payments.reconcile_invoice(ids["b"], _form("UTR000010", "100.00"), actor)
        assert db.session.get(Sale, ids["b"]).payment_status == "partial"
        with pytest.raises(ValidationError):
            payments.reconcile_invoice(ids["b"], _form("UTR000011", "18.01"), actor)
        payments.reconcile_invoice(ids["b"], _form("UTR000011", "18.00"), actor)
        b = db.session.get(Sale, ids["b"])
        assert b.amount_paid_paise == 11800 and b.payment_status == "paid"
        assert _count_payments(sale_id=ids["b"], status="captured") == 2


def test_reconciled_payment_updates_reports_dashboard_and_tally_receipts(app, owner, make_product, transaction_form):
    with app.app_context():
        actor = db.session.get(User, owner)
        payments.save_config({
            "provider": "manual", "upi_vpa": "shop@okaxis", "payee_name": "Test Shop", "is_enabled": "1",
        }, actor)
        sale_day = TODAY - timedelta(days=2)
        payment_day = TODAY - timedelta(days=1)
        _, sale = _create_sale(
            make_product, transaction_form, amount_paid="0", customer_name="Report Buyer",
            business_date=sale_day.isoformat(),
        )
        sale_id = sale.id
        payments.reconcile_invoice(sale_id, _form("REPORTUTR1", "50.00", payment_day), actor)

        period = reports.Period(sale_day, TODAY, "custom", "Reconciliation test")
        dashboard = reports.dashboard_data(period)
        assert dashboard["collections"]["collected_paise"] == 5000
        assert dashboard["collections"]["outstanding_paise"] == 6800
        assert dashboard["collections"]["pending_invoices"] == 0
        assert dashboard["collections"]["partially_paid_invoices"] == 1
        assert dashboard["revenue_paise"] == 11800  # Sales revenue stays the invoice value.

        pack = reports.report_pack(period)
        assert pack["collections"] == dashboard["collections"]
        summary_rows = dict(reports.summary_csv_rows(period, pack))
        assert summary_rows["Payments collected (net of refunds)"] == "50.00"
        assert summary_rows["Outstanding invoice balance"] == "68.00"
        assert summary_rows["Partially paid invoices"] == 1

        receipts = tally.build_receipt_vouchers(payment_day, payment_day, {})
        assert len(receipts) == 1
        assert receipts[0]["date"] == payment_day
        assert "REPORTUTR1" in receipts[0]["narration"]
        assert receipts[0]["entries"][0]["amount_paise"] == 5000

        # Reconciling the remaining balance clears the outstanding balance everywhere.
        payments.reconcile_invoice(sale_id, _form("REPORTUTR2", "68.00"), actor)
        dashboard = reports.dashboard_data(period)
        assert dashboard["collections"]["collected_paise"] == 11800
        assert dashboard["collections"]["outstanding_paise"] == 0
        assert dashboard["collections"]["partially_paid_invoices"] == 0


def test_reconciliation_dashboard_search_status_and_date_filters(app, owner, make_product, transaction_form):
    with app.app_context():
        actor = db.session.get(User, owner)
        payments.save_config({
            "provider": "manual", "upi_vpa": "shop@okaxis", "payee_name": "Test Shop", "is_enabled": "1",
        }, actor)
        d1, d2, d3 = TODAY - timedelta(days=40), TODAY - timedelta(days=20), TODAY - timedelta(days=5)
        _, s1 = _create_sale(make_product, transaction_form, amount_paid="0", customer_name="Alpha Traders", business_date=d1.isoformat())
        _, s2 = _create_sale(make_product, transaction_form, amount_paid="0", customer_name="Beta Stores", business_date=d2.isoformat())
        _, s3 = _create_sale(make_product, transaction_form, amount_paid="118.00", customer_name="Gamma Buyer", business_date=d3.isoformat())
        payments.reconcile_invoice(s1.id, _form("ALPHA123456", "10.00", d1), actor)
        data = {
            "s1": (s1.id, s1.invoice_no), "s2": (s2.id, s2.invoice_no), "s3": (s3.id, s3.invoice_no),
        }
        ids = lambda result: {row["sale"].id for row in result["invoices"]}

        assert ids(payments.reconciliation_dashboard()) == {data["s1"][0], data["s2"][0]}
        assert ids(payments.reconciliation_dashboard(status="unpaid")) == {data["s2"][0]}
        assert ids(payments.reconciliation_dashboard(status="partial")) == {data["s1"][0]}
        assert ids(payments.reconciliation_dashboard(status="paid")) == {data["s3"][0]}
        assert ids(payments.reconciliation_dashboard(status="all")) == {data["s1"][0], data["s2"][0], data["s3"][0]}
        assert ids(payments.reconciliation_dashboard(status="bogus")) == {data["s1"][0], data["s2"][0]}

        assert ids(payments.reconciliation_dashboard(status="all", q=data["s2"][1])) == {data["s2"][0]}
        assert ids(payments.reconciliation_dashboard(status="all", q="Beta")) == {data["s2"][0]}
        assert ids(payments.reconciliation_dashboard(status="all", q="ALPHA123456")) == {data["s1"][0]}
        assert payments.reconciliation_dashboard(status="all", q="no-such-invoice")["invoices"] == []

        # Date range filters apply to the invoice date.
        assert ids(payments.reconciliation_dashboard(status="all", date_from=(d1 + timedelta(days=10)).isoformat(), date_to=(d2 + timedelta(days=1)).isoformat())) == {data["s2"][0]}
        assert ids(payments.reconciliation_dashboard(status="all", date_from=d2.isoformat())) == {data["s2"][0], data["s3"][0]}
        assert ids(payments.reconciliation_dashboard(status="all", date_to=d1.isoformat())) == {data["s1"][0]}

        # Invalid filter dates are reported and ignored rather than raising.
        invalid = payments.reconciliation_dashboard(date_from="not-a-date", date_to="")
        assert invalid["filter_errors"]
        assert ids(invalid) == {data["s1"][0], data["s2"][0]}


def test_reconciliation_validation_permissions_audit_void_pending_and_tenant(app, owner, make_product, transaction_form):
    accountant_id = _staff_user(app, "acct-recon", "accountant")
    with app.app_context():
        actor = db.session.get(User, owner)
        accountant = db.session.get(User, accountant_id)
        payments.save_config({
            "provider": "manual", "upi_vpa": "shop@okaxis", "payee_name": "Test Shop", "is_enabled": "1",
        }, actor)
        _, sale = _create_sale(make_product, transaction_form, amount_paid="0", customer_name="Validation Buyer")
        sale_id, invoice_no = sale.id, sale.invoice_no

        # Accountants can view payments but cannot reconcile.
        with pytest.raises(ForbiddenError):
            payments.reconcile_invoice(sale_id, _form("UTRVALID001", "118.00"), accountant)
        assert _count_payments(sale_id=sale_id) == 0

        bad_forms = [
            (_form("UTRVALID001", "118.00", confirm="0"), "confirm_received"),
            (_form("abc", "118.00"), "utr"),
            (_form("ABC 12345", "118.00"), "utr"),
            (_form("UTRVALID001", "118.00", TODAY + timedelta(days=1)), "payment_date"),
            (_form("UTRVALID001", "118.00", "not-a-date"), "payment_date"),
            (_form("UTRVALID001", "0.00"), "amount"),
            (_form("UTRVALID001", "-10.00"), "amount"),
            (_form("UTRVALID001", ""), "amount"),
            (_form("UTRVALID001", "118.001"), "amount"),
        ]
        for form, field in bad_forms:
            with pytest.raises(ValidationError) as exc:
                payments.reconcile_invoice(sale_id, form, actor)
            assert field in exc.value.field_errors, (form, exc.value.field_errors)
        assert _count_payments(sale_id=sale_id) == 0
        assert db.session.get(Sale, sale_id).amount_paid_paise == 0

        payment = payments.reconcile_invoice(sale_id, _form("UTRVALID001", "118.00"), actor)
        assert payment.status == "captured" and payment.method == "UPI" and payment.utr == "UTRVALID001"
        event = db.session.scalar(select(AuditEvent).where(
            AuditEvent.event_type == "payment.reconciled", AuditEvent.entity_id == payment.id,
        ))
        assert event is not None and event.user_id == actor.id and event.tenant_id == 1
        assert event.entity_type == "payment" and "UTRVALID001" in event.summary
        assert invoice_no in event.summary
        details = json.loads(event.details_json)
        assert details["utr"] == "UTRVALID001" and details["method"] == "UPI"
        assert details["payment_date"] == TODAY.isoformat()
        assert details["reconciled_by_user_id"] == actor.id and details["reconciled_by"] == "Test Owner"
        assert details["outstanding_before_paise"] == 11800 and details["outstanding_after_paise"] == 0
        assert details["sale_id"] == sale_id and details["amount_paise"] == 11800

        # Already reconciled invoice refuses another credit.
        with pytest.raises(ConflictError):
            payments.reconcile_invoice(sale_id, _form("UTRALREADY2", "10.00"), actor)
        assert _count_payments(sale_id=sale_id) == 1

        # Voided invoices cannot be reconciled.
        _, voidable = _create_sale(make_product, transaction_form, amount_paid="0")
        sales.void_sale(voidable.id, "Entered twice", owner)
        with pytest.raises(ConflictError):
            payments.reconcile_invoice(voidable.id, _form("UTRVOID0001", "118.00"), actor)
        assert _count_payments(sale_id=voidable.id) == 0

        # A stale open manual payment request is closed once the bank credit is reconciled.
        _, pending_sale = _create_sale(make_product, transaction_form, amount_paid="0")
        pending, created = payments.create_payment(pending_sale.id, {"amount": "118.00"}, actor, uuid4().hex[:24])
        assert created and pending.status == "pending" and pending.provider == "manual"
        settled = payments.reconcile_invoice(pending_sale.id, _form("UTRPENDING1", "118.00"), actor)
        assert settled.status == "captured" and settled.id != pending.id
        db.session.refresh(pending)
        assert pending.status == "failed" and "reconciliation" in (pending.failure_reason or "").lower()
        assert db.session.get(Sale, pending_sale.id).payment_status == "paid"
        closed_event = db.session.scalar(select(AuditEvent).where(
            AuditEvent.event_type == "payment.request_closed", AuditEvent.entity_id == pending.id,
        ))
        assert closed_event is not None and closed_event.user_id == actor.id

        # Cross-workspace isolation: tenant 2 cannot reconcile or generate QR for tenant 1's invoice.
        _, tenant1_sale = _create_sale(make_product, transaction_form, amount_paid="0")
        tenant1_sale_id = tenant1_sale.id
        tenant2 = Tenant(id=2, name="Other Workspace", slug="other-workspace")
        db.session.add(tenant2)
        db.session.flush()
        branch2 = Branch(tenant_id=2, name="Other Main", code="MAIN", state_code="27", is_default=True)
        db.session.add(branch2)
        db.session.flush()
        owner2 = User(
            tenant_id=2, branch_id=branch2.id, username="other-owner",
            display_name="Other Owner", role="owner",
        )
        owner2.set_password(STAFF_PASSWORD)
        db.session.add(owner2)
        db.session.commit()
        before = _count_payments()
        token = tenancy.set_context(2, branch2.id)
        try:
            with pytest.raises(NotFoundError):
                payments.reconcile_invoice(tenant1_sale_id, _form("UTRXTENANT1", "118.00"), owner2)
            with pytest.raises(NotFoundError):
                payments.upi_payment_details(tenant1_sale_id)
            tenant2_dash = payments.reconciliation_dashboard()
            assert tenant2_dash["invoices"] == [] and tenant2_dash["history"] == []
            assert tenant2_dash["total_outstanding_paise"] == 0 and tenant2_dash["total_reconciled_paise"] == 0
        finally:
            tenancy.restore_context(token)
        assert _count_payments() == before
        assert db.session.get(Sale, tenant1_sale_id).payment_status == "unpaid"


# --------------------------------------------------------------------------- HTTP routes

def test_reconciliation_http_dashboard_qr_download_and_reconcile_flow(app, logged_in, owner, make_product, transaction_form):
    client = logged_in
    _configure_manual(app, owner)
    with app.app_context():
        _, sale = _create_sale(make_product, transaction_form, amount_paid="0", customer_name="Web Buyer")
        sale_id, invoice_no = sale.id, sale.invoice_no

    def csp_ok(response):
        csp = response.headers["Content-Security-Policy"]
        assert "script-src 'self';" in csp and "style-src 'self';" in csp
        assert "unsafe-inline" not in csp and "unsafe-eval" not in csp

    dashboard = client.get("/payments")
    assert dashboard.status_code == 200
    csp_ok(dashboard)
    body = dashboard.get_data(as_text=True)
    for text in ("Reconciliation dashboard", "Total outstanding", "Total reconciled", "Pending invoices",
                 "Partially paid invoices", "Invoices for reconciliation", "Reconciliation history"):
        assert text in body
    assert invoice_no in body and "Web Buyer" in body and "shop@okaxis" in body
    assert 'name="q"' in body and 'name="status"' in body and 'name="from"' in body and 'name="to"' in body
    assert client.get("/payments/reconciliation").status_code == 200

    # Dashboard filters via query string.
    assert invoice_no in client.get(f"/payments?q={invoice_no}").get_data(as_text=True)
    assert "No invoices match" in client.get("/payments?q=nomatch-xyz").get_data(as_text=True)
    assert "No invoices match" in client.get("/payments?status=paid").get_data(as_text=True)
    unpaid_body = client.get("/payments?status=unpaid&q=Web").get_data(as_text=True)
    assert "No invoices match" not in unpaid_body and "Web Buyer" in unpaid_body
    assert client.get("/payments?from=bad-date").status_code == 200

    # QR page and PNG.
    qr = client.get(f"/payments/sales/{sale_id}/qr")
    assert qr.status_code == 200
    csp_ok(qr)
    qr_body = qr.get_data(as_text=True)
    for text in ("shop@okaxis", "Test Shop", invoice_no, "118.00", "Copy UPI ID", "Download QR",
                 f"/payments/sales/{sale_id}/qr.png", "upi://pay?", "Google Pay"):
        assert text in qr_body
    assert 'type="file"' not in qr_body and "screenshot" not in qr_body.lower()

    png = client.get(f"/payments/sales/{sale_id}/qr.png")
    assert png.status_code == 200 and png.headers["Content-Type"] == "image/png"
    assert png.data.startswith(b"\x89PNG\r\n\x1a\n")
    download = client.get(f"/payments/sales/{sale_id}/qr.png?download=1")
    assert download.status_code == 200
    disposition = download.headers["Content-Disposition"]
    assert disposition.startswith("attachment;") and invoice_no in disposition and disposition.endswith('.png"')
    partial_png = client.get(f"/payments/sales/{sale_id}/qr.png?amount=50.00")
    assert partial_png.status_code == 200 and partial_png.data.startswith(b"\x89PNG\r\n\x1a\n")
    partial_page = client.get(f"/payments/sales/{sale_id}/qr?amount=50.00")
    assert partial_page.status_code == 200
    partial_body = partial_page.get_data(as_text=True)
    assert "50.00" in partial_body and f"/payments/sales/{sale_id}/qr.png?amount=50.00" in partial_body
    excess_page = client.get(f"/payments/sales/{sale_id}/qr?amount=999.99")
    assert excess_page.status_code == 200 and "Excess payment" in excess_page.get_data(as_text=True)
    assert client.get(f"/payments/sales/{sale_id}/qr.png?amount=999.99").status_code == 422

    # QR generation left the invoice unpaid.
    with app.app_context():
        assert db.session.get(Sale, sale_id).amount_paid_paise == 0 and _count_payments(sale_id=sale_id) == 0

    # Reconcile form page.
    page = client.get(f"/payments/reconcile/{sale_id}")
    assert page.status_code == 200
    csp_ok(page)
    page_body = page.get_data(as_text=True)
    assert f'action="/payments/reconcile/{sale_id}"' in page_body
    for name in ('name="utr"', 'name="amount"', 'name="payment_date"', 'name="confirm_received"'):
        assert name in page_body
    assert "Reconcile Payment" in page_body

    # Missing confirmation is rejected and keeps the entered form values.
    rejected = client.post(f"/payments/reconcile/{sale_id}", data={
        "utr": "WEBUTR00001", "amount": "50.00", "payment_date": TODAY.isoformat(), "confirm_received": "",
    })
    assert rejected.status_code == 422
    rejected_body = rejected.get_data(as_text=True)
    assert "Confirm that you checked" in rejected_body and 'value="WEBUTR00001"' in rejected_body
    with app.app_context():
        assert db.session.get(Sale, sale_id).amount_paid_paise == 0 and _count_payments(sale_id=sale_id) == 0

    # Partial reconcile succeeds and redirects to the dashboard.
    partial = client.post(f"/payments/reconcile/{sale_id}", data=_form("WEBUTR00001", "50.00"))
    assert partial.status_code == 303 and partial.headers["Location"] == "/payments"
    with app.app_context():
        fresh = db.session.get(Sale, sale_id)
        assert fresh.amount_paid_paise == 5000 and fresh.payment_status == "partial"
        payment = db.session.scalar(select(Payment).where(Payment.sale_id == sale_id))
        assert payment.status == "captured" and payment.method == "UPI" and payment.utr == "WEBUTR00001"
        assert payment.created_by == owner
    after_partial = client.get("/payments")
    after_body = after_partial.get_data(as_text=True)
    assert "Outstanding balance" in after_body and "WEBUTR00001" in after_body
    assert "Partially reconciled" in after_body

    # Duplicate UTR over HTTP is a conflict and does not change the invoice.
    duplicate = client.post(f"/payments/reconcile/{sale_id}", data=_form("webUTR00001", "68.00"))
    assert duplicate.status_code == 409
    assert "already reconciled" in duplicate.get_data(as_text=True)
    with app.app_context():
        assert db.session.get(Sale, sale_id).amount_paid_paise == 5000 and _count_payments(sale_id=sale_id) == 1

    # Reconcile the remaining balance with a fresh UTR.
    settle = client.post(f"/payments/reconcile/{sale_id}", data=_form("WEBUTR00002", "68.00"))
    assert settle.status_code == 303 and settle.headers["Location"] == "/payments"
    with app.app_context():
        fresh = db.session.get(Sale, sale_id)
        assert fresh.amount_paid_paise == 11800 and fresh.payment_status == "paid"
        assert _count_payments(sale_id=sale_id, status="captured") == 2
    assert "fully paid" in client.get("/payments").get_data(as_text=True)
    assert "No invoices match" in client.get(f"/payments?status=open&q={invoice_no}").get_data(as_text=True)
    assert "already fully paid" in client.get(f"/payments/reconcile/{sale_id}").get_data(as_text=True).lower()
    already = client.post(f"/payments/reconcile/{sale_id}", data=_form("WEBUTR00003", "1.00"))
    assert already.status_code == 409
    assert "already fully paid and reconciled" in already.get_data(as_text=True).lower()
    with app.app_context():
        assert _count_payments(sale_id=sale_id, status="captured") == 2
    # Fully paid invoice no longer offers a QR.
    assert "not available" in client.get(f"/payments/sales/{sale_id}/qr").get_data(as_text=True).lower()
    # Sale detail now offers the reconciliation actions and no legacy manual request form.
    detail = client.get(f"/sales/{sale_id}").get_data(as_text=True)
    assert "Payments, refunds &amp; UPI reconciliation" in detail

    # Search by UTR now finds the paid invoice when paid status is selected.
    assert invoice_no in client.get("/payments?status=paid&q=WEBUTR00002").get_data(as_text=True)


def test_reconciliation_route_permissions_and_workspace_isolation(app, owner, make_product, transaction_form):
    _configure_manual(app, owner)
    cashier_id = _staff_user(app, "cashier-recon", "cashier")
    accountant_id = _staff_user(app, "accountant-recon", "accountant")
    inventory_id = _staff_user(app, "inventory-recon", "inventory_manager")
    with app.app_context():
        _, sale = _create_sale(make_product, transaction_form, amount_paid="0", customer_name="RBAC Buyer")
        sale_id, invoice_no = sale.id, sale.invoice_no
        tenant2 = Tenant(id=2, name="Tenant Two", slug="tenant-two")
        db.session.add(tenant2)
        db.session.flush()
        branch2 = Branch(tenant_id=2, name="Tenant Two Main", code="MAIN", state_code="27", is_default=True)
        db.session.add(branch2)
        db.session.flush()
        owner2 = User(tenant_id=2, branch_id=branch2.id, username="tenant2-owner", display_name="Tenant Two Owner", role="owner")
        owner2.set_password(STAFF_PASSWORD)
        db.session.add(owner2)
        db.session.commit()
        token = tenancy.set_context(2, branch2.id)
        try:
            product2 = make_product(sku="T2-" + uuid4().hex[:8], opening_stock="5", selling_price="100.00", gst_rate="18")
            sale2, _ = sales.create_sale(transaction_form(product2.id, "1", amount_paid="0", customer_name="Tenant Two Buyer"), None, uuid4().hex[:24])
            sale2_id, sale2_invoice = sale2.id, sale2.invoice_no
        finally:
            tenancy.restore_context(token)

    # Anonymous users are redirected to login.
    anon = app.test_client()
    for method, path in [("get", "/payments"), ("get", f"/payments/sales/{sale_id}/qr"),
                         ("get", f"/payments/sales/{sale_id}/qr.png"), ("get", f"/payments/reconcile/{sale_id}"),
                         ("post", f"/payments/reconcile/{sale_id}")]:
        response = getattr(anon, method)(path, data={})
        assert response.status_code in (302, 303)
        assert "/auth/login" in response.headers["Location"]

    # Inventory manager has no payments permissions.
    inv = _login(app.test_client(), "inventory-recon", STAFF_PASSWORD)
    assert inv.get("/payments").status_code == 403
    assert inv.get(f"/payments/sales/{sale_id}/qr").status_code == 403
    assert inv.get(f"/payments/reconcile/{sale_id}").status_code == 403

    # Accountant can view the dashboard and QR, but cannot open or submit reconciliation.
    acct = _login(app.test_client(), "accountant-recon", STAFF_PASSWORD)
    assert acct.get("/payments").status_code == 200
    assert acct.get(f"/payments/sales/{sale_id}/qr").status_code == 200
    assert acct.get(f"/payments/sales/{sale_id}/qr.png").status_code == 200
    assert acct.get(f"/payments/reconcile/{sale_id}").status_code == 403
    assert acct.post(f"/payments/reconcile/{sale_id}", data=_form("ACCTUTR001", "118.00")).status_code == 403
    with app.app_context():
        assert db.session.get(Sale, sale_id).payment_status == "unpaid"
        assert _count_payments(sale_id=sale_id) == 0

    # Tenant 2 owner sees only their own workspace and gets 404 for tenant 1's invoice.
    other = _login(app.test_client(), "tenant2-owner", STAFF_PASSWORD)
    other_dash = other.get("/payments")
    assert other_dash.status_code == 200
    other_body = other_dash.get_data(as_text=True)
    assert sale2_invoice in other_body and invoice_no not in other_body
    assert other.get(f"/payments/sales/{sale_id}/qr").status_code == 404
    assert other.get(f"/payments/sales/{sale_id}/qr.png").status_code == 404
    assert other.get(f"/payments/reconcile/{sale_id}").status_code == 404
    assert other.post(f"/payments/reconcile/{sale_id}", data=_form("XTENANT0001", "118.00")).status_code == 404
    with app.app_context():
        assert db.session.get(Sale, sale_id).payment_status == "unpaid"
        assert _count_payments(sale_id=sale_id) == 0
    # Tenant 2 can reconcile its own invoice.
    assert other.post(f"/payments/reconcile/{sale2_id}", data=_form("TENANT2UTR1", "118.00")).status_code == 303
    with app.app_context():
        assert db.session.get(Sale, sale2_id).payment_status == "paid"

    # Cashier is authorized to reconcile; the reconciling staff member is recorded.
    cash = _login(app.test_client(), "cashier-recon", STAFF_PASSWORD)
    assert cash.get(f"/payments/reconcile/{sale_id}").status_code == 200
    response = cash.post(f"/payments/reconcile/{sale_id}", data=_form("CASHUTR0001", "118.00"))
    assert response.status_code == 303 and response.headers["Location"] == "/payments"
    with app.app_context():
        payment = db.session.scalar(select(Payment).where(Payment.sale_id == sale_id))
        assert payment is not None and payment.created_by == cashier_id and payment.utr == "CASHUTR0001"
        assert payment.status == "captured" and payment.method == "UPI"
        assert db.session.get(Sale, sale_id).payment_status == "paid"
        event = db.session.scalar(select(AuditEvent).where(
            AuditEvent.event_type == "payment.reconciled", AuditEvent.entity_id == payment.id,
        ))
        assert event is not None and event.user_id == cashier_id
        assert json.loads(event.details_json)["reconciled_by"] == "Cashier-Recon".title()


def test_no_screenshot_or_proof_upload_in_payment_workflow():
    from pathlib import Path
    templates = Path(__file__).resolve().parents[1] / "app" / "templates"
    files = [
        templates / "payments" / "list.html",
        templates / "payments" / "config.html",
        templates / "payments" / "qr.html",
        templates / "payments" / "reconcile.html",
        templates / "transactions" / "detail.html",
    ]
    for template in files:
        text = template.read_text(encoding="utf-8").lower()
        assert 'type="file"' not in text, template.name
        assert "screenshot" not in text, template.name
        assert "upload proof" not in text and "payment proof" not in text, template.name
    # Product image upload (separate from payments) remains available.
    assert (templates / "products").exists()
    assert (Path(__file__).resolve().parents[1] / "app" / "services" / "product_images.py").exists()
