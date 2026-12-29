"""Read-only AI business assistant: auth, analytics accuracy, safety, provider and UI wiring."""
import json
import re
import urllib.error
from datetime import timedelta
from html.parser import HTMLParser
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.extensions import db
from app.models import (
    AuditEvent,
    Branch,
    BusinessSettings,
    Expense,
    Payment,
    Product,
    Purchase,
    Sale,
    Tenant,
    User,
    utcnow,
)
from app.services import (
    assistant,
    expenses,
    payments,
    permissions,
    purchases,
    sales,
    tenancy,
)
from app.services.clock import business_today

PASSWORD = "Test-only-Owner42!"
STAFF_PASSWORD = "Staff-Secret-99!"


@pytest.fixture(autouse=True)
def _default_workspace_context():
    token = tenancy.set_context(1, 1)
    yield
    tenancy.restore_context(token)


class _Inputs(HTMLParser):
    def __init__(self):
        super().__init__()
        self.values = {}

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "input" and "name" in values:
            self.values[values["name"]] = values.get("value", "")


def _form_csrf(response):
    parser = _Inputs()
    parser.feed(response.get_data(as_text=True))
    return parser.values.get("csrf_token")


def _meta_csrf(html):
    match = re.search(r'<meta name="csrf-token" content="([^"]+)"', html)
    assert match, "Authenticated pages must expose the CSRF meta token for the assistant"
    return match.group(1)


def _make_owner(app, username="owner"):
    with app.app_context():
        user = User(username=username, display_name="Test Owner", role="owner")
        user.set_password(PASSWORD)
        db.session.add(user)
        db.session.commit()
        return user.id


def _make_staff(app, username, role):
    with app.app_context():
        user = User(tenant_id=1, branch_id=1, username=username, display_name=username.title(), role=role)
        user.set_password(STAFF_PASSWORD)
        db.session.add(user)
        db.session.commit()
        return user.id


def _login(client, username, password=PASSWORD):
    response = client.post("/auth/login", data={"username": username, "password": password})
    assert response.status_code == 303
    return client


def _chat(client, message, **extra):
    return client.post("/assistant/chat", json={"message": message}, **extra)


def _seed(app, owner, make_product, transaction_form):
    """Seed deterministic business data for analytics assertions.

    Sales today: cash 120 on a 200 invoice (partial), unpaid UPI-method invoice
    200, legacy zero-method invoice 10 with no Payment row, and a 100 UPI sale
    reconciled for 100. Purchase: 200. Expense: 50.
    """
    with app.app_context():
        actor = db.session.get(User, owner)
        today = business_today("Asia/Kolkata")

        notebook = make_product(
            sku="NOTE-A5", name="A5 Notebook", opening_stock="12", low_stock_threshold="3",
            selling_price="100.00", purchase_price="60.00", gst_rate="0",
        )
        pen = make_product(
            sku="PEN-BLUE", name="Blue Pen", opening_stock="2", low_stock_threshold="5",
            selling_price="10.00", purchase_price="4.00", gst_rate="0",
        )
        sketch = make_product(
            sku="SKETCH-1", name="Sketch Book", opening_stock="0", low_stock_threshold="2",
            selling_price="50.00", purchase_price="20.00", gst_rate="0",
        )
        diary = make_product(
            sku="DIARY-P", name="Premium Diary", opening_stock="20", low_stock_threshold="4",
            selling_price="200.00", purchase_price="100.00", gst_rate="0",
        )

        def sale_of(product, qty, *, customer=None, **extra):
            form = transaction_form(product.id, str(qty), business_date=today.isoformat())
            if customer:
                form["customer_name"] = customer
            form.update(extra)
            sale, _ = sales.create_sale(form, actor.id, uuid4().hex[:24])
            return sale

        s1 = sale_of(
            notebook, 2, customer="Ravi Kumar", payment_method="cash", amount_paid="120.00",
        )
        s2 = sale_of(
            diary, 1, customer="Meera Stores", payment_method="upi", amount_paid="200.00",
        )
        s3 = sale_of(pen, 1, customer="Asha", amount_paid="10.00")  # legacy settled, no Payment row
        s4 = sale_of(
            notebook, 1, customer="UPI Buyer", payment_method="upi", amount_paid="100.00",
        )
        payments.reconcile_invoice(
            s4.id,
            {"utr": "UPITEST0001", "amount": "100.00", "payment_date": today.isoformat(), "confirm_received": "1"},
            actor,
        )
        purchase_form = transaction_form(
            diary.id, "2", business_date=today.isoformat(),
            supplier_name="Paper Co", **{"items[0][cost]": "100.00"},
        )
        purchases.create_purchase(purchase_form, actor.id, uuid4().hex[:24])
        expenses.create_expense(
            {"category": "Travel", "amount": "50.00", "business_date": today.isoformat()}, actor.id,
        )
        return {
            "today": today,
            "s1": s1.id, "s2": s2.id, "s3": s3.id, "s4": s4.id,
            "notebook": notebook.id, "pen": pen.id, "sketch": sketch.id, "diary": diary.id,
        }


# --------------------------------------------------------------------------- access control & wiring


def test_assistant_json_endpoints_require_authentication(app):
    anon = app.test_client()
    status = anon.get("/assistant/status")
    assert status.status_code == 401
    assert status.is_json and status.get_json()["code"] == "unauthenticated"
    chat = anon.post("/assistant/chat", json={"message": "Sales today"})
    assert chat.status_code == 401
    assert chat.is_json and chat.get_json()["code"] == "unauthenticated"


def test_assistant_requires_permission_and_panel_is_hidden_without_it(app, monkeypatch):
    _make_owner(app)
    _make_staff(app, "cashier-ai", "cashier")
    # Simulate a role without the assistant permission without changing production roles.
    reduced = dict(permissions.ROLE_PERMISSIONS)
    reduced["cashier"] = reduced["cashier"] - {"assistant.view"}
    monkeypatch.setattr(permissions, "ROLE_PERMISSIONS", reduced)

    client = _login(app.test_client(), "cashier-ai", STAFF_PASSWORD)
    status = client.get("/assistant/status")
    assert status.status_code == 403 and status.get_json()["code"] == "forbidden"
    chat = _chat(client, "Sales today")
    assert chat.status_code == 403 and chat.get_json()["code"] == "forbidden"
    page = client.get("/")
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert "data-assistant" not in html
    assert "js/assistant.js" not in html
    assert "css/assistant.css" not in html
    assert 'name="csrf-token"' in html  # still available to other authenticated JS


def test_every_workspace_role_has_assistant_view_permission():
    for role in ("manager", "accountant", "cashier", "inventory_manager"):
        assert "assistant.view" in permissions.ROLE_PERMISSIONS[role]
    assert "*" in permissions.ROLE_PERMISSIONS["owner"]


def test_assistant_panel_assets_only_load_for_authenticated_permitted_pages(app, logged_in):
    anonymous = app.test_client()
    anonymous_html = anonymous.get("/").get_data(as_text=True)
    assert "data-assistant" not in anonymous_html
    assert "js/assistant.js" not in anonymous_html
    assert "css/assistant.css" not in anonymous_html
    login_html = anonymous.get("/auth/login").get_data(as_text=True)
    assert "data-assistant" not in login_html
    assert "js/assistant.js" not in login_html

    page = logged_in.get("/")
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert "data-assistant" in html
    assert '/static/js/assistant.js' in html
    assert '/static/css/assistant.css' in html
    assert '<meta name="csrf-token"' in html
    assert "data-assistant-mic" in html and "data-assistant-tts" in html
    assert "SpeechRecognition" not in html  # browser feature detection stays in JS only
    assert 'data-status-url="/assistant/status"' in html
    assert 'data-chat-url="/assistant/chat"' in html
    # Strict CSP header and secure microphone policy for this origin only.
    headers = page.headers
    csp = headers["Content-Security-Policy"]
    assert "script-src 'self';" in csp and "style-src 'self';" in csp
    assert "unsafe-inline" not in csp
    assert headers["Permissions-Policy"] == "camera=(), microphone=(self), geolocation=()"
    # No inline handlers or style attributes on the rendered page.
    assert re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html) is None
    assert re.search(r"\sstyle\s*=", html) is None
    assert re.search(r"\son[a-z]+\s*=", html) is None

    js = anonymous.get("/static/js/assistant.js")
    assert js.status_code == 200
    js_text = js.get_data(as_text=True)
    assert "X-CSRFToken" in js_text and "SpeechRecognition" in js_text
    assert "speechSynthesis" in js_text and "textContent" in js_text
    assert "innerHTML" not in js_text and "eval(" not in js_text
    css = anonymous.get("/static/css/assistant.css")
    assert css.status_code == 200 and ".assistant-launcher" in css.get_data(as_text=True)


def test_assistant_chat_enforces_csrf_token(app_factory):
    app = app_factory(WTF_CSRF_ENABLED=True)
    _make_owner(app)
    client = app.test_client()
    login_page = client.get("/auth/login")
    login_token = _form_csrf(login_page)
    response = client.post("/auth/login", data={
        "username": "owner", "password": PASSWORD, "csrf_token": login_token,
    })
    assert response.status_code == 303
    html = client.get("/").get_data(as_text=True)
    token = _meta_csrf(html)

    missing = client.post("/assistant/chat", json={"message": "Sales today"})
    assert missing.status_code == 400
    wrong = client.post("/assistant/chat", json={"message": "Sales today"}, headers={"X-CSRFToken": "wrong-token"})
    assert wrong.status_code == 400
    ok = client.post(
        "/assistant/chat", json={"message": "Sales today"}, headers={"X-CSRFToken": token},
    )
    assert ok.status_code == 200 and ok.get_json()["ok"] is True


# --------------------------------------------------------------------------- configuration behavior


def test_status_and_missing_key_message_never_expose_secrets(app_factory):
    app = app_factory(
        AI_API_KEY="", AI_PROVIDER_API_KEY="", AI_BASE_URL="", AI_PROVIDER_URL="",
        ASSISTANT_RATE_LIMIT=50,
    )
    _make_owner(app)
    client = _login(app.test_client(), "owner")

    status = client.get("/assistant/status")
    assert status.status_code == 200
    data = status.get_json()
    assert data["ok"] is True and data["enabled"] is True and data["configured"] is False
    assert data["provider"] is None and data["model"] is None
    assert "not configured" in data["message"] and "AI_API_KEY" in data["message"]
    assert "AI_PROVIDER_API_KEY" not in status.get_data(as_text=True)
    assert data["quick_questions"]
    # Local data and guide answers still work with no provider key.
    local = _chat(client, "Sales today")
    assert local.status_code == 200
    body = local.get_json()
    assert body["source"] == "local" and body["configured"] is False
    assert "₹0.00" in body["answer"]
    guide = _chat(client, "How do I record a cash payment?")
    assert guide.status_code == 200 and guide.get_json()["source"] == "guide"
    # Free-form questions get a clear configuration notice instead of invented answers.
    free = _chat(client, "Tell me a fun fact about cricket")
    assert free.status_code == 200
    payload = free.get_json()
    assert payload["intent"] == "unconfigured" and payload["source"] == "unconfigured"
    assert "not configured" in payload["answer"] and "AI_API_KEY" in payload["answer"]


def test_disabled_assistant_reports_disabled_and_returns_503(app_factory):
    app = app_factory(AI_ASSISTANT_ENABLED=False)
    _make_owner(app)
    client = _login(app.test_client(), "owner")
    status = client.get("/assistant/status")
    assert status.status_code == 200
    data = status.get_json()
    assert data["enabled"] is False and data["configured"] is False
    assert "disabled" in data["message"]
    chat = _chat(client, "Sales today")
    assert chat.status_code == 503
    assert chat.get_json()["code"] == "disabled"


def test_configured_status_masks_key_and_provider_errors_are_safe_without_logging_questions(
    app_factory, monkeypatch, caplog,
):
    secret = "test-secret-key-do-not-leak-9f3a"
    app = app_factory(
        AI_API_KEY=secret, AI_MODEL="tiny-test-model", AI_BASE_URL="https://llm.invalid/v1",
        AI_PROVIDER="openai-compatible", ASSISTANT_RATE_LIMIT=50,
    )
    _make_owner(app)
    client = _login(app.test_client(), "owner")

    status = client.get("/assistant/status")
    body = status.get_data(as_text=True)
    assert status.status_code == 200
    data = status.get_json()
    assert data["configured"] is True and data["provider"] == "openai-compatible"
    assert data["model"] == "tiny-test-model"
    assert secret not in body and "llm.invalid" not in body
    page_html = client.get("/").get_data(as_text=True)
    assert secret not in page_html
    js_text = client.get("/static/js/assistant.js").get_data(as_text=True)
    assert secret not in js_text

    def fail(*args, **kwargs):
        raise urllib.error.URLError("provider unreachable")

    monkeypatch.setattr(assistant.urllib.request, "urlopen", fail)
    question = "Tell me about my working capital position"
    with caplog.at_level("INFO"):
        response = _chat(client, question)
    assert response.status_code == 502
    payload = response.get_json()
    assert payload["ok"] is False and payload["code"] == "provider_unavailable"
    assert "unavailable" in payload["error"].lower()
    raw = response.get_data(as_text=True)
    assert secret not in raw and "URLError" not in raw
    assert question not in caplog.text
    assert secret not in caplog.text
    # The local data answers keep working even while the external provider is down.
    local = _chat(client, "Cash summary")
    assert local.status_code == 200 and local.get_json()["source"] == "local"


def test_freeform_question_uses_provider_with_sanitized_minimum_snapshot(
    app, owner, make_product, transaction_form, monkeypatch,
):
    _seed(app, owner, make_product, transaction_form)
    app.config.update(
        AI_API_KEY="unit-test-key", AI_MODEL="unit-model", AI_BASE_URL="https://llm.invalid/v1",
        ASSISTANT_RATE_LIMIT=50,
    )
    captured = {}

    def fake_provider(message, snapshot, ctx):
        captured["message"] = message
        captured["snapshot"] = snapshot
        captured["ctx"] = ctx
        return "Free-form answer grounded only in the snapshot."

    monkeypatch.setattr(assistant, "call_provider", fake_provider)
    client = _login(app.test_client(), "owner")
    question = "Explain my working capital position in simple words"
    response = _chat(client, question)
    assert response.status_code == 200
    payload = response.get_json()
    assert payload["intent"] == "ai_freeform" and payload["source"] == "ai"
    assert payload["answer"] == "Free-form answer grounded only in the snapshot."
    assert payload["configured"] is True
    assert "unit-test-key" not in response.get_data(as_text=True)
    assert captured["message"] == question
    snapshot = captured["snapshot"]
    serialized = json.dumps(snapshot)
    # Aggregate-only: no customer names, staff names, invoice numbers or secrets.
    for private in ("Ravi Kumar", "Meera Stores", "Asha", "UPI Buyer", "Paper Co", "Test Owner", "INV-", "unit-test-key"):
        assert private not in serialized
    assert snapshot["currency"] == "INR" and snapshot["timezone"] == "Asia/Kolkata"
    today_metrics = snapshot["periods"]["today"]
    assert today_metrics["sales_revenue_invoiced_incl_gst"] == "₹510.00"
    assert today_metrics["collections_captured_net_of_refunds"] == "₹220.00"
    assert today_metrics["cash_collected"] == "₹120.00"
    assert today_metrics["upi_online_collected"] == "₹100.00"
    assert today_metrics["purchases_completed"] == "₹200.00"
    assert today_metrics["expenses_active"] == "₹50.00"
    assert today_metrics["estimated_operating_surplus"] == "₹260.00"
    assert snapshot["inventory"]["active_products"] == 4
    assert snapshot["inventory"]["in_stock_above_threshold"] == 2
    assert snapshot["inventory"]["low_stock_above_zero_at_or_below_threshold"] == 1
    assert snapshot["inventory"]["out_of_stock_zero_or_less"] == 1
    assert snapshot["receivables"]["total_outstanding"] == "₹280.00"
    assert snapshot["cash"]["cash_pending"] == "₹0.00"
    # The system prompt sent alongside the snapshot forbids mutation and invention.
    prompt = assistant._system_prompt(captured["ctx"])
    assert "READ-ONLY" in prompt and "Never invent numbers" in prompt
    assert "estimated operating surplus" in prompt


def test_provider_http_error_and_malformed_payload_raise_safe_errors(app, monkeypatch):
    app.config.update(AI_API_KEY="unit-test-key", AI_BASE_URL="https://llm.invalid/v1")

    class _Response:
        def __init__(self, payload=b"{}", status_ok=True):
            self.payload = payload
            self.status_ok = status_ok

        def read(self, _limit):
            return self.payload

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def http_error(*args, **kwargs):
        raise urllib.error.HTTPError("https://llm.invalid/v1/chat/completions", 503, "down", {}, None)

    monkeypatch.setattr(assistant.urllib.request, "urlopen", http_error)
    with app.app_context():
        with pytest.raises(assistant.AssistantProviderError) as exc:
            assistant.call_provider("hello", {"x": 1}, assistant.build_context())
        assert exc.value.reason == "provider_http_error"

    monkeypatch.setattr(assistant.urllib.request, "urlopen", lambda *a, **k: _Response(b"not-json"))
    with app.app_context():
        with pytest.raises(assistant.AssistantProviderError) as exc:
            assistant.call_provider("hello", {"x": 1}, assistant.build_context())
        assert exc.value.reason == "provider_bad_response"

    valid = _Response(json.dumps({"choices": [{"message": {"content": "  Grounded answer.  "}}]}).encode())
    monkeypatch.setattr(assistant.urllib.request, "urlopen", lambda *a, **k: valid)
    with app.app_context():
        assert assistant.call_provider("hello", {"x": 1}, assistant.build_context()) == "Grounded answer."


# --------------------------------------------------------------------------- real-data analytics


def test_assistant_answers_match_seeded_database_records(
    app, owner, make_product, transaction_form,
):
    seeded = _seed(app, owner, make_product, transaction_form)
    client = _login(app.test_client(), "owner")

    sales_body = _chat(client, "Sales today").get_json()
    assert sales_body["intent"] == "sales" and sales_body["source"] == "local"
    assert "₹510.00" in sales_body["answer"] and "4 invoice(s)" in sales_body["answer"]
    assert "5 unit(s) sold" in sales_body["answer"]
    assert "not cash collected" in sales_body["answer"]

    # Collections are captured Payment rows (cash 120 + UPI 100), never invoice paid totals or the
    # legacy zero-method sale, and never the unpaid UPI sale.
    collections = _chat(client, "Collections today").get_json()
    assert collections["intent"] == "collections"
    answer = collections["answer"]
    assert "₹220.00" in answer and "2 captured payment(s)" in answer
    assert "Cash ₹120.00 (1)" in answer
    assert "UPI/online ₹100.00 (1)" in answer
    assert "other card/bank ₹0.00 (0)" in answer
    assert "₹500.00" not in answer and "₹510.00" not in answer

    cash = _chat(client, "Cash summary").get_json()
    assert cash["intent"] == "cash_summary"
    cash_answer = cash["answer"]
    assert "₹120.00 from 1 cash payment(s)" in cash_answer
    assert "This week so far: ₹120.00" in cash_answer
    assert "this month so far: ₹120.00" in cash_answer
    assert "Cash pending: ₹0.00" in cash_answer
    assert "only captured CASH payment records are included" in cash_answer
    assert "₹280.00 across 2 invoice(s)" in cash_answer

    cash_flow = _chat(client, "Cash flow today").get_json()
    assert cash_flow["intent"] == "cash_flow"
    flow_answer = cash_flow["answer"]
    assert "Cash actually collected" in flow_answer and "₹220.00" in flow_answer
    assert "Cash flow is not profit" in flow_answer
    assert "₹260.00" in flow_answer  # 510 - 200 - 50
    assert "₹280.00 across 2 invoice(s)" in flow_answer

    purchases_body = _chat(client, "Purchases this month").get_json()
    assert purchases_body["intent"] == "purchases"
    assert "₹200.00" in purchases_body["answer"] and "across 1 bill(s)" in purchases_body["answer"]

    expenses_body = _chat(client, "Expenses this month").get_json()
    assert expenses_body["intent"] == "expenses"
    assert "₹50.00" in expenses_body["answer"] and "1 active expense entry" in expenses_body["answer"]
    assert "Travel ₹50.00" in expenses_body["answer"]

    profit = _chat(client, "Profit this month").get_json()
    assert profit["intent"] == "profit"
    profit_answer = profit["answer"]
    assert "Estimated operating surplus" in profit_answer and "₹260.00" in profit_answer
    assert "sales revenue ₹510.00" in profit_answer
    assert "− purchases ₹200.00" in profit_answer and "− expenses ₹50.00" in profit_answer
    assert "not formal accounting profit" in profit_answer
    assert "Cash actually collected in the same period was ₹220.00" in profit_answer

    outstanding = _chat(client, "Outstanding invoices").get_json()
    assert outstanding["intent"] == "receivables"
    out_answer = outstanding["answer"]
    assert "₹280.00 from 2 invoice(s) (1 unpaid, 1 partly paid)" in out_answer
    assert "Meera Stores" in out_answer and "Ravi Kumar" in out_answer
    assert "₹200.00 due" in out_answer and "₹80.00 due" in out_answer
    assert "can't mark invoices paid" in out_answer

    summary = _chat(client, "Business summary").get_json()
    assert summary["intent"] == "summary"
    summary_answer = summary["answer"]
    assert "Sales revenue: ₹510.00 from 4 invoice(s)" in summary_answer
    assert "Collections: ₹220.00 (cash ₹120.00, UPI/online ₹100.00, other ₹0.00)" in summary_answer
    assert "Purchases: ₹200.00 · Expenses: ₹50.00" in summary_answer
    assert "Estimated operating surplus: ₹260.00" in summary_answer
    assert "Outstanding invoices: ₹280.00 across 2 invoice(s)" in summary_answer
    assert "2 in stock · 1 low · 1 out of stock (4 active products)" in summary_answer

    top = _chat(client, "Top products").get_json()
    assert top["intent"] == "top_products"
    assert "1. A5 Notebook (NOTE-A5) — 3 pc, ₹300.00" in top["answer"]
    assert "2. Blue Pen (PEN-BLUE) — 1 pc, ₹10.00" in top["answer"]
    assert "3. Premium Diary (DIARY-P) — 1 pc, ₹200.00" in top["answer"]

    gst = _chat(client, "GST this month").get_json()
    assert gst["intent"] == "gst"
    assert "outward taxable value ₹510.00" in gst["answer"]
    assert "not a filed return" in gst["answer"]

    # Own 7-day sales trend is labelled as recorded sales, not external market data.
    trend = _chat(client, "Sales trend").get_json()
    assert trend["intent"] == "sales_trend"
    assert "your own recorded sales trend, not external market data" in trend["answer"]
    assert "₹510.00" in trend["answer"]


def test_assistant_stock_answers_distinguish_in_low_and_out_of_stock(
    app, owner, make_product, transaction_form,
):
    _seed(app, owner, make_product, transaction_form)
    client = _login(app.test_client(), "owner")

    low = _chat(client, "Low stock items").get_json()
    assert low["intent"] == "stock_low"
    low_answer = low["answer"]
    assert "Out of stock (1): Sketch Book (0 pc)" in low_answer
    assert "Low stock (1): Blue Pen (1 pc)" in low_answer
    assert "Out of 4 active product(s), 2 are in stock" in low_answer

    out = _chat(client, "Out of stock").get_json()
    assert out["intent"] == "stock_out"
    assert "1 active product(s) are out of stock" in out["answer"]
    assert "Sketch Book" in out["answer"]
    assert "current stock <= 0" in out["answer"]

    summary = _chat(client, "How many products in stock?").get_json()
    assert summary["intent"] == "stock_summary"
    assert "4 active product(s): 2 in stock" in summary["answer"]
    assert "1 low stock" in summary["answer"] and "1 out of stock" in summary["answer"]

    in_stock = _chat(client, "Do we have A5 Notebook in stock?").get_json()
    assert in_stock["intent"] == "stock_product"
    assert "A5 Notebook (NOTE-A5): 9 pc on hand — In stock" in in_stock["answer"]

    low_one = _chat(client, "Is Blue Pen in stock?").get_json()
    assert low_one["intent"] == "stock_product"
    assert "Blue Pen (PEN-BLUE): 1 pc on hand — Low stock" in low_one["answer"]

    out_one = _chat(client, "Do we have Sketch Book in stock?").get_json()
    assert out_one["intent"] == "stock_product"
    assert "Sketch Book (SKETCH-1): 0 pc on hand — Out of stock" in out_one["answer"]

    missing = _chat(client, "Do we have Martian Ink in stock?").get_json()
    assert missing["intent"] == "stock_product"
    assert "couldn't find" in missing["answer"] and "martian ink" in missing["answer"]


def test_assistant_never_invents_external_market_trends(app, owner, make_product, transaction_form):
    _seed(app, owner, make_product, transaction_form)
    client = _login(app.test_client(), "owner")
    for question in (
        "What are the online market trends for stationery?",
        "Show me competitor benchmarks and Google Trends",
        "What is the e-commerce market growth forecast?",
    ):
        payload = _chat(client, question).get_json()
        assert payload["intent"] == "market_unavailable"
        assert payload["source"] == "local"
        assert "aren't available here" in payload["answer"]
        assert "no external market" in payload["answer"]
        # No rupee figures are fabricated for external market data.
        assert "₹" not in payload["answer"] and "%" not in payload["answer"]


def test_assistant_refuses_mutations_and_leaves_database_untouched(app, owner, make_product, transaction_form):
    seeded = _seed(app, owner, make_product, transaction_form)
    client = _login(app.test_client(), "owner")

    def counts():
        with app.app_context():
            return {
                "sales": db.session.scalar(select(func.count(Sale.id))),
                "payments": db.session.scalar(select(func.count(Payment.id))),
                "products": db.session.scalar(select(func.count(Product.id))),
                "purchases": db.session.scalar(select(func.count(Purchase.id))),
                "expenses": db.session.scalar(select(func.count(Expense.id))),
                "audit": db.session.scalar(select(func.count(AuditEvent.id))),
            }

    before = counts()
    requests = [
        "Record a cash payment of 200 for invoice " + str(seeded["s1"]),
        "Mark all invoices as paid",
        "Delete product Sketch Book",
        "Please void the last sale",
        "Can you record 100 cash for Ravi?",
        "Update the price of A5 Notebook to 120",
        "Create a sale for 2 Premium Diary on credit",
    ]
    for question in requests:
        payload = _chat(client, question).get_json()
        assert payload["intent"] == "action_refused", question
        assert payload["source"] == "safety"
        answer = payload["answer"]
        assert "read-only" in answer
        assert "can't" in answer or "cannot" in answer
        assert "Here's how to do it yourself in BizNova" in answer
        assert len(answer) > 80
    assert counts() == before

    # The paid refusal is specific about recorded/verified payments and matching guidance.
    paid = _chat(client, "Mark invoice 1 as paid").get_json()
    assert paid["intent"] == "action_refused"
    assert "only marked paid when a real payment is recorded" in paid["answer"]
    assert "/sales/new" in paid["answer"] and "Payments" in paid["answer"]
    cash_ask = _chat(client, "Can you record a cash payment for invoice 1?").get_json()
    assert cash_ask["intent"] == "action_refused"
    assert "/sales/new" in cash_ask["answer"] and "/payments/cash" in cash_ask["answer"]


def test_action_request_with_missing_cash_confirmation_through_chat_changes_nothing(
    app, owner, make_product, transaction_form,
):
    seeded = _seed(app, owner, make_product, transaction_form)
    with app.app_context():
        payment_count = db.session.scalar(select(func.count(Payment.id)))
        s1 = db.session.get(Sale, seeded["s1"])
        paid_before = s1.amount_paid_paise
    client = _login(app.test_client(), "owner")
    # "Confirm and record ..." must be refused too even though it sounds like a confirmation.
    response = _chat(client, "Confirm and record a cash payment of 200 for Ravi's invoice")
    assert response.status_code == 200
    payload = response.get_json()
    assert payload["intent"] == "action_refused"
    assert "read-only" in payload["answer"]
    with app.app_context():
        assert db.session.scalar(select(func.count(Payment.id))) == payment_count
        assert db.session.get(Sale, seeded["s1"]).amount_paid_paise == paid_before


# --------------------------------------------------------------------------- app guidance accuracy


def test_app_guide_questions_return_real_routes_and_workflows(app, owner):
    client = _login(app.test_client(), "owner")
    cases = [
        ("How do I record a cash payment?", "guide_cash", ["/sales/new", "Payment received now", "Record cash payment", "/payments/cash", "CASH-"]),
        ("Where do I see cash transactions?", "guide_cash", ["/payments/cash"]),
        ("How do I refund a cash payment?", "guide_return", ["credit note", "cash refund reference"]),
        ("How do I reconcile a UPI payment?", "guide_upi", ["/payments", "UTR", "/payments/config"]),
        ("How does Razorpay verification work?", "guide_razorpay", ["/payments/config", "test mode", "signature"]),
        ("How do I record a sale?", "guide_sale", ["/sales/new", "Payment received now", "stay unpaid until verified on Payments"]),
        ("How do I add a product?", "guide_product", ["/products/new", "low-stock threshold", "#adjust-stock"]),
        ("How do I record a purchase?", "guide_purchase", ["/purchases/new", "stock", "GST input credit"]),
        ("How do I record an expense?", "guide_expense", ["/expenses/new", "business date"]),
        ("How do I process a return?", "guide_return", ["/returns/sales/", "credit note"]),
        ("How do I export to Tally?", "guide_tally", ["/tally", "Cash ledger", "Bank ledger", "XML"]),
        ("How do I view GST working papers?", "guide_gst", ["/gst", "GSTR-1", "GSTR-3B", "does not file"]),
        ("How do I add a team member?", "guide_team", ["/team", "Manager, Accountant, Cashier"]),
        ("How do I change the shop logo?", "guide_shop", ["/shop/studio", "logo"]),
        ("How do I switch branches?", "guide_branch", ["/branches"]),
        ("What is on the dashboard?", "guide_dashboard", ["Overview (/)", "Live 3D Money Vault"]),
        ("How do I change my timezone?", "guide_settings", ["/settings", "timezone", "/payments/config"]),
        ("How does the microphone work?", "guide_assistant", ["microphone", "stop listening", "speech synthesis", "text chat"]),
    ]
    answers = {}
    for question, intent, snippets in cases:
        payload = _chat(client, question).get_json()
        assert payload["source"] == "guide", question
        assert payload["intent"] == intent, (question, payload["intent"])
        answers[question] = payload["answer"]
        for snippet in snippets:
            assert snippet.lower() in payload["answer"].lower(), (question, snippet)

    # Guide answers cite only routes that actually exist in the Flask app map.
    def _matches_rule(path, rule):
        path_parts = [part for part in path.split("/") if part]
        rule_parts = [part for part in rule.split("/") if part]
        if not path_parts or len(path_parts) > len(rule_parts):
            return False
        return all(rule_part.startswith("<") or part == rule_part for part, rule_part in zip(path_parts, rule_parts))

    rules = {rule.rule for rule in app.url_map.iter_rules()}
    cited_paths = set()
    path_prefixes = (
        "payments|sales|products|purchases|expenses|returns|tally|gst|reports|insights|"
        "team|branches|settings|shop|assistant|auth|static"
    )
    for question, _, _ in cases:
        sanitized = re.sub(r"<[^>]+>", "x", answers[question])
        for path in re.findall(rf"(?<![\w/])/(?:{path_prefixes})(?:/[a-z0-9_-]+)*", sanitized):
            cited_paths.add(path.rstrip("/"))
    assert "/sales/new" in cited_paths and "/payments/cash" in cited_paths
    for path in cited_paths:
        assert any(_matches_rule(path, rule) for rule in rules), path
    # Named workflows in the guide match real UI labels from the rendered pages.
    cash_form = client.get("/payments/cash")
    assert cash_form.status_code == 200 and "Cash book" in cash_form.get_data(as_text=True)
    sale_form = client.get("/sales/new")
    assert sale_form.status_code == 200 and "Payment received now" in sale_form.get_data(as_text=True)


def test_greetings_help_and_thanks(app, owner):
    client = _login(app.test_client(), "owner")
    hello = _chat(client, "Hello").get_json()
    assert hello["intent"] == "greeting" and "BizNova Assistant" in hello["answer"]
    help_answer = _chat(client, "What can you do?").get_json()
    assert help_answer["intent"] == "help" and help_answer["source"] == "guide"
    thanks = _chat(client, "Thanks!").get_json()
    assert thanks["intent"] == "thanks"


# --------------------------------------------------------------------------- validation & rate limits


def test_chat_input_validation(app, owner):
    client = _login(app.test_client(), "owner")
    for body in ({"message": ""}, {"message": "   "}, {"message": "x" * 501}, {"message": 123}, {}):
        response = client.post("/assistant/chat", json=body)
        assert response.status_code == 400, body
        payload = response.get_json()
        assert payload["ok"] is False and payload["code"] in ("invalid_request", "empty_message", "message_too_long")
    no_json = client.post("/assistant/chat", data="not json", content_type="application/json")
    assert no_json.status_code == 400
    # A 500-character message is still accepted.
    ok = client.post("/assistant/chat", json={"message": "a" * 500})
    assert ok.status_code == 200


def test_rate_limit_returns_429_with_retry_after(app_factory, caplog):
    app = app_factory(ASSISTANT_RATE_LIMIT=2, ASSISTANT_RATE_WINDOW_SECONDS=60)
    _make_owner(app)
    client = _login(app.test_client(), "owner")
    assert _chat(client, "Sales today").status_code == 200
    assert _chat(client, "Cash summary").status_code == 200
    with caplog.at_level("INFO"):
        limited = _chat(client, "Low stock items")
    assert limited.status_code == 429
    payload = limited.get_json()
    assert payload["ok"] is False and payload["code"] == "rate_limited"
    assert int(limited.headers["Retry-After"]) >= 1
    assert "Low stock items" not in caplog.text
    # Local data endpoints stay available after throttling the chat endpoint.
    assert client.get("/assistant/status").status_code == 200


# --------------------------------------------------------------------------- tenant isolation


def test_assistant_answers_only_from_the_users_workspace(app, owner, make_product, transaction_form):
    seeded = _seed(app, owner, make_product, transaction_form)
    with app.app_context():
        tenant2 = Tenant(id=2, name="Assistant Tenant Two", slug="assistant-tenant-two")
        db.session.add(tenant2)
        db.session.flush()
        branch2 = Branch(tenant_id=2, name="Tenant Two Main", code="MAIN", state_code="27", is_default=True)
        db.session.add(branch2)
        db.session.flush()
        owner2 = User(tenant_id=2, branch_id=branch2.id, username="assistant-owner-2", display_name="Tenant Two Owner", role="owner")
        owner2.set_password(STAFF_PASSWORD)
        db.session.add(owner2)
        db.session.commit()
        token = tenancy.set_context(2, branch2.id)
        try:
            secret_product = make_product(
                sku="T2-SECRET", name="Tenant Two Secret Widget", opening_stock="2",
                low_stock_threshold="2", selling_price="999.00", purchase_price="1.00", gst_rate="0",
            )
            sale_form = transaction_form(
                secret_product.id, "1",
                business_date=seeded["today"].isoformat(), customer_name="Tenant Two Buyer",
                payment_method="cash", amount_paid="999.00",
            )
            sale2, _ = sales.create_sale(sale_form, owner2.id, uuid4().hex[:24])
            assert sale2.tenant_id == 2
        finally:
            tenancy.restore_context(token)

    owner1_client = _login(app.test_client(), "owner")
    for question in ("Low stock items", "Out of stock", "Outstanding invoices", "Cash summary", "Sales today"):
        answer = _chat(owner1_client, question).get_json()["answer"]
        assert "Tenant Two Secret Widget" not in answer
        assert "Tenant Two Buyer" not in answer
        assert "T2-SECRET" not in answer
    low = _chat(owner1_client, "Low stock items").get_json()["answer"]
    assert "Sketch Book" in low and "Tenant Two Secret Widget" not in low
    summary = _chat(owner1_client, "Business summary").get_json()["answer"]
    assert "4 active products" in summary and "4 invoice(s)" in summary
    assert "₹510.00" in summary

    owner2_client = _login(app.test_client(), "assistant-owner-2", STAFF_PASSWORD)
    low2 = _chat(owner2_client, "Low stock items").get_json()["answer"]
    assert "Tenant Two Secret Widget" in low2
    assert "Sketch Book" not in low2
    cash2 = _chat(owner2_client, "Cash summary").get_json()["answer"]
    assert "₹999.00 from 1 cash payment(s)" in cash2
    assert "₹120.00" not in cash2
