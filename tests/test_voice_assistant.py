"""Zero-cost multilingual voice assistant: local engine, ₹0 providers, settings and safety."""
import re
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.extensions import db
from app.models import (
    BusinessSettings,
    Branch,
    Expense,
    Product,
    Purchase,
    Sale,
    Tenant,
    User,
    UserAssistantPreference,
)
from app.services import (
    expenses,
    payments,
    purchases,
    sales,
    speech,
    tenancy,
    voice_assistant,
)
from app.services.clock import business_today

PASSWORD = "Test-only-Owner42!"
STAFF_PASSWORD = "Staff-Secret-99!"


@pytest.fixture(autouse=True)
def _default_workspace_context():
    token = tenancy.set_context(1, 1)
    yield
    tenancy.restore_context(token)


def _make_owner(app, username="owner"):
    with app.app_context():
        user = User(username=username, display_name="Test Owner", role="owner")
        user.set_password(PASSWORD)
        db.session.add(user)
        db.session.commit()
        return user.id


def _login(client, username="owner", password=PASSWORD):
    response = client.post("/auth/login", data={"username": username, "password": password})
    assert response.status_code == 303
    return client


def _chat(client, message, **extra):
    return client.post("/assistant/chat", json={"message": message}, **extra)


def _seed(app, owner, make_product, transaction_form):
    """Same deterministic dataset pattern as the legacy assistant tests.

    Sales today: 4 invoices, ₹510.00 revenue, ₹220.00 collected (cash ₹120 + UPI ₹100).
    Purchases ₹200, expenses ₹50, so estimated operating surplus is ₹260.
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

        s1 = sale_of(notebook, 2, customer="Ravi Kumar", payment_method="cash", amount_paid="120.00")
        s2 = sale_of(diary, 1, customer="Meera Stores", payment_method="upi", amount_paid="200.00")
        sale_of(pen, 1, customer="Asha", amount_paid="10.00")
        s4 = sale_of(notebook, 1, customer="UPI Buyer", payment_method="upi", amount_paid="100.00")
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
        return {"today": today, "s1": s1.id, "s2": s2.id, "s4": s4.id}


# --------------------------------------------------------------------------- language & money helpers


def test_language_detection_never_misclassifies_plain_english():
    assert voice_assistant.detect_language("Sales today", "auto") == "en-IN"
    assert voice_assistant.detect_language("Low stock items", "auto") == "en-IN"
    assert voice_assistant.detect_language("What is the e-commerce market growth forecast?", "auto") == "en-IN"
    assert voice_assistant.detect_language("Aaj kitni sale hui?", "auto") == "hi-Latn"
    assert voice_assistant.detect_language("Is mahine ka kharcha kitna hai?", "auto") == "hi-Latn"
    assert voice_assistant.detect_language("आज की बिक्री कितनी है?", "auto") == "hi-IN"
    assert voice_assistant.detect_language("आजची विक्री किती आहे?", "auto") == "mr-IN"
    assert voice_assistant.detect_language("या महिन्यातील खर्च किती?", "auto") == "mr-IN"
    # Explicit language selection always wins over detection.
    assert voice_assistant.detect_language("Sales today", "mr-IN") == "mr-IN"
    assert voice_assistant.detect_language("Sales today", "hi-Latn") == "hi-Latn"


def test_indian_currency_and_large_numbers_spoken_in_all_languages():
    # ₹12,34,567.89 -> Indian numbering (twelve lakh thirty-four thousand...), no ₹ symbol left.
    english = voice_assistant.prepare_speech_text("Sales today: ₹12,34,567.89 and 25%", "en-IN")
    assert "₹" not in english and "twelve lakh" in english.lower()
    assert "thirty-four thousand" in english.lower() and "percent" in english.lower()

    hindi = voice_assistant.prepare_speech_text("आज की बिक्री ₹12,34,567.89", "hi-IN")
    assert "₹" not in hindi and "बारह लाख" in hindi and "चौंतीस हज़ार" in hindi

    marathi = voice_assistant.prepare_speech_text("आजची विक्री ₹12,34,567.89", "mr-IN")
    assert "₹" not in marathi and "बारा लाख" in marathi and "चौतीस हजार" in marathi

    hinglish = voice_assistant.prepare_speech_text("Aaj ki sale ₹12,34,567.89", "hi-Latn")
    assert "₹" not in hinglish and "lakh" in hinglish and "rupaye" in hinglish

    crore = voice_assistant.amount_to_words(123456789012, language="hi-IN", currency="INR")
    assert "करोड़" in crore and "लाख" in crore and "रुपये" in crore
    assert voice_assistant.amount_to_words(0, language="mr-IN") == "शून्य रुपये"
    assert voice_assistant.amount_to_words(-15050, language="en-IN") == "minus one hundred fifty rupees and fifty paise"


# --------------------------------------------------------------------------- multilingual real-data answers


def test_conversation_engine_answers_in_hindi_marathi_hinglish_from_real_data(
    app, owner, make_product, transaction_form,
):
    _seed(app, owner, make_product, transaction_form)
    client = _login(app.test_client())

    cases = [
        ("आज की बिक्री कितनी है?", "hi-IN", "sales", ["₹510.00", "4 इनवॉइस"]),
        ("आजची विक्री किती आहे?", "mr-IN", "sales", ["₹510.00", "4 इनव्हॉइस"]),
        ("Aaj kitni sale hui?", "hi-Latn", "sales", ["₹510.00", "4 invoice"]),
        ("आज का खर्च कितना है?", "hi-IN", "expenses", ["₹50.00"]),
        ("आजचा खर्च किती आहे?", "mr-IN", "expenses", ["₹50.00"]),
        ("Aaj ka kharcha kitna hai?", "hi-Latn", "expenses", ["₹50.00"]),
        ("इस महीने का मुनाफ़ा बताओ", "hi-IN", "profit", ["₹260.00"]),
        ("या महिन्यातील नफा सांगा", "mr-IN", "profit", ["₹260.00"]),
        ("Is mahine ka profit kitna hai?", "hi-Latn", "profit", ["₹260.00"]),
        ("कम स्टॉक कौन से हैं?", "hi-IN", "stock_summary", ["Blue Pen", "Sketch Book"]),
        ("कमी साठा कोणता आहे?", "mr-IN", "stock_summary", ["Blue Pen", "Sketch Book"]),
        ("Low stock items", "en-IN", "stock_low", ["Blue Pen", "Sketch Book"]),
        ("बकाया रक्कम कितनी है?", "hi-IN", "receivables", ["₹280.00", "2 इनवॉइस"]),
        ("थकीत रक्कम किती आहे?", "mr-IN", "receivables", ["₹280.00"]),
    ]
    for question, language, intent, snippets in cases:
        response = _chat(client, question)
        assert response.status_code == 200, question
        payload = response.get_json()
        assert payload["ok"] is True
        assert payload["language"] == language, (question, payload["language"])
        assert payload["intent"] == intent, (question, payload["intent"])
        assert payload["source"] == "local" and payload["engine"] == "local"
        assert payload["zero_cost"] is True
        assert payload["executes_financial_actions"] is not True
        answer = payload["answer"]
        for snippet in snippets:
            assert snippet in answer, (question, snippet, answer)
        speech_text = payload["speech_text"]
        assert speech_text and "₹" not in speech_text
        if "₹" in answer:
            assert speech_text != answer  # currency was expanded to spoken words for pronunciation
        # Sales/expense/profit/stock reports stay aggregate-only: no customer,
        # staff or supplier names. The receivables report intentionally names
        # the top overdue customers (same contract as the legacy English report).
        if intent != "receivables":
            for private in ("Ravi Kumar", "Meera Stores", "Asha", "UPI Buyer", "Paper Co", "Test Owner"):
                assert private not in answer


# --------------------------------------------------------------------------- safety & confirmations


def test_financial_action_requests_are_refused_in_all_languages_without_db_changes(
    app, owner, make_product, transaction_form,
):
    seeded = _seed(app, owner, make_product, transaction_form)
    client = _login(app.test_client())

    def counts():
        with app.app_context():
            return {
                "sales": db.session.scalar(select(func.count(Sale.id))),
                "payments": db.session.scalar(select(func.count(func.distinct(Sale.id)))),
                "products": db.session.scalar(select(func.count(Product.id))),
                "purchases": db.session.scalar(select(func.count(Purchase.id))),
                "expenses": db.session.scalar(select(func.count(Expense.id))),
            }

    before = counts()
    requests = [
        ("Record a ₹200 cash payment for invoice " + str(seeded["s1"]), "en-IN"),
        ("कृपया ₹200 का भुगतान रिकॉर्ड करो", "hi-IN"),
        ("कृपया पेमेंट नोंद करा", "mr-IN"),
        ("Ravi ke liye 100 cash record karo", "hi-Latn"),
    ]
    for question, language in requests:
        payload = _chat(client, question).get_json()
        assert payload["intent"] == "action_refused", (question, payload)
        assert payload["source"] == "safety"
        assert payload["language"] == language
        assert payload["requires_confirmation"] is True
        assert payload["executes_financial_actions"] is False
        assert ("confirm" in payload["answer"].lower() or "पुष्टि" in payload["answer"]
                or "खात्री" in payload["answer"] or "confirmation" in payload["answer"])
    assert counts() == before


def test_tenant_isolation_and_permission_guards_for_voice_chat(app, owner, make_product, transaction_form):
    seeded = _seed(app, owner, make_product, transaction_form)
    with app.app_context():
        db.session.add(Tenant(id=2, name="Voice Tenant Two", slug="voice-tenant-two"))
        db.session.flush()
        branch2 = Branch(tenant_id=2, name="Tenant Two Main", code="MAIN", state_code="27", is_default=True)
        db.session.add(branch2)
        db.session.flush()
        owner2 = User(
            tenant_id=2, branch_id=branch2.id, username="voice-owner-2",
            display_name="Tenant Two Owner", role="owner",
        )
        owner2.set_password(STAFF_PASSWORD)
        db.session.add(owner2)
        db.session.commit()
        token = tenancy.set_context(2, branch2.id)
        try:
            secret = make_product(
                sku="T2-VOICE-SECRET", name="Tenant Two Voice Widget", opening_stock="1",
                low_stock_threshold="3", selling_price="999.00", purchase_price="1.00", gst_rate="0",
            )
            form = transaction_form(
                secret.id, "1", business_date=seeded["today"].isoformat(),
                customer_name="Tenant Two Voice Buyer", payment_method="cash", amount_paid="999.00",
            )
            sale2, _ = sales.create_sale(form, owner2.id, uuid4().hex[:24])
            assert sale2.tenant_id == 2
        finally:
            tenancy.restore_context(token)

    # Anonymous users cannot access voice/chat APIs.
    anon = app.test_client()
    assert anon.get("/assistant/status").status_code == 401
    assert anon.post("/assistant/chat", json={"message": "आज की बिक्री"}).status_code == 401
    assert anon.post("/assistant/preferences", json={"language": "mr-IN"}).status_code == 401
    assert anon.post("/assistant/tts", json={"text": "नमस्ते"}).status_code == 401
    assert anon.post("/assistant/stt").status_code == 401

    # Tenant one sees only its own figures, in every language.
    c1 = _login(app.test_client())
    for question, expected, forbidden in (
        ("आज की बिक्री", "₹510.00", "₹999.00"),
        ("आजची विक्री", "₹510.00", "₹999.00"),
        ("Aaj kitni sale hui?", "₹510.00", "₹999.00"),
        ("Sales today", "₹510.00", "₹999.00"),
    ):
        body = _chat(c1, question).get_json()
        assert expected in body["answer"] and forbidden not in body["answer"], (question, body["answer"])
        assert "Tenant Two Voice Widget" not in body["answer"]
        assert "Tenant Two Voice Buyer" not in body["answer"]

    # Tenant two sees only its own figure and never tenant one's low-stock product.
    c2 = _login(app.test_client(), "voice-owner-2", STAFF_PASSWORD)
    mr = _chat(c2, "आजची विक्री किती आहे?").get_json()
    assert "₹999.00" in mr["answer"] and "₹510.00" not in mr["answer"]
    low = _chat(c2, "कमी साठा कोणता आहे?").get_json()
    assert "Tenant Two Voice Widget" in low["answer"] and "Blue Pen" not in low["answer"]


# --------------------------------------------------------------------------- ₹0 providers & prefs


def test_voice_status_tts_stt_are_zero_cost_and_paid_providers_are_disabled(app_factory):
    app = app_factory(
        TTS_PROVIDER="sarvam", STT_PROVIDER="deepgram", TTS_API_KEY="should-never-be-used",
        AI_API_KEY="", AI_BASE_URL="", ASSISTANT_RATE_LIMIT=100,
    )
    _make_owner(app)
    client = _login(app.test_client())

    status = client.get("/assistant/status").get_json()
    assert status["ok"] is True and status["zero_cost_voice"] is True
    languages = {item["code"] for item in status["languages"]}
    assert {"auto", "en-IN", "hi-IN", "mr-IN", "hi-Latn"} <= languages
    assert status["preferences"]["voice_provider"] == "browser"
    assert status["preferences"]["voice_gender"] == "browser"
    assert status["speech"]["mode"] == "zero-cost"
    assert status["speech"]["zero_cost"] is True
    assert status["speech"]["paid_tts_enabled"] is False
    assert status["speech"]["paid_stt_enabled"] is False
    assert status["speech"]["stt_provider"] == "browser"
    assert status["speech"]["stt_server_enabled"] is False
    # Paid provider names/keys in old environment configs are ignored, never echoed.
    body = client.get("/assistant/status").get_data(as_text=True)
    assert "should-never-be-used" not in body
    assert "sarvam" not in body.lower() and "deepgram" not in body.lower()
    for provider in status["speech"]["providers"]:
        assert provider["zero_cost"] is True

    # Legacy/paid provider requests cannot trigger a billable server call.
    tts_browser = client.post("/assistant/tts", json={"text": "नमस्ते", "provider": "browser"})
    assert tts_browser.status_code == 503
    assert tts_browser.get_json()["code"] == "use_browser_tts"
    assert tts_browser.get_json()["fallback"] == "browser"
    tts_paid = client.post("/assistant/tts", json={"text": "नमस्ते", "provider": "elevenlabs", "voice_gender": "male"})
    assert tts_paid.status_code == 503 and tts_paid.get_json()["code"] == "use_browser_tts"
    stt = client.post("/assistant/stt", data={"audio": (b"fake", "clip.webm")})
    assert stt.status_code == 503
    assert stt.get_json()["code"] == "use_browser_stt" and stt.get_json()["fallback"] == "browser"
    empty_tts = client.post("/assistant/tts", json={"text": "  "})
    assert empty_tts.status_code == 400


def test_voice_preferences_marathi_pitch_provider_and_enable_disable(app):
    owner_id = _make_owner(app)
    client = _login(app.test_client())

    pref = client.post("/assistant/preferences", json={
        "language": "mr-IN",
        "voice_provider": "browser",
        "voice_id": "device-voice-uri",
        "speech_speed": 1.25,
        "speech_pitch": 0.9,
        "assistant_enabled": False,
        "auto_speak": False,
        "text_only": True,
    }).get_json()
    assert pref["ok"] is True
    saved = pref["preferences"]
    assert saved["language"] == "mr-IN"
    assert saved["voice_provider"] == "browser"
    assert saved["voice_id"] == "device-voice-uri"
    assert saved["speech_speed"] == 1.25 and saved["speech_speed_bps"] == 125
    assert saved["speech_pitch"] == 0.9 and saved["speech_pitch_bps"] == 90
    assert saved["assistant_enabled"] is False
    assert saved["auto_speak"] is False and saved["text_only"] is True

    # Per-user disable switch blocks chat and reports disabled in status.
    status = client.get("/assistant/status").get_json()
    assert status["enabled"] is False and status["preferences"]["assistant_enabled"] is False
    blocked = _chat(client, "Sales today")
    assert blocked.status_code == 503 and blocked.get_json()["code"] == "disabled"

    # Re-enable and verify invalid values are rejected/clamped safely.
    updated = client.post("/assistant/preferences", json={
        "assistant_enabled": True,
        "text_only": False,
        "language": "xx-IN",
        "voice_provider": "sarvam",
        "speech_pitch": 9.9,
        "speech_speed": 0.1,
    }).get_json()["preferences"]
    assert updated["assistant_enabled"] is True
    assert updated["language"] == "mr-IN"  # invalid language ignored
    assert updated["voice_provider"] == "browser"  # paid provider ignored
    assert updated["speech_pitch_bps"] == 150  # clamped
    assert updated["speech_speed_bps"] == 75  # clamped
    ok = _chat(client, "Sales today")
    assert ok.status_code == 200 and ok.get_json()["source"] == "local"

    # Values persist in a single per-user preferences row.
    with app.app_context():
        rows = db.session.scalars(select(UserAssistantPreference)).all()
        assert len(rows) == 1 and rows[0].user_id == owner_id and rows[0].language == "mr-IN"


def test_local_piper_optional_offline_provider_status_and_synthesis(app_factory, tmp_path):
    app = app_factory()
    _make_owner(app)

    with app.app_context():
        status = speech.speech_status()
        assert status["mode"] == "zero-cost" and status["zero_cost"] is True
        assert status["piper"]["available"] is False
        assert status["piper"]["binary_found"] is False
        assert status["piper"]["voices"] == []
        assert "install" in status["piper"]["install_hint"].lower()
        assert speech.tts_provider() == "browser"
        assert speech.get_tts_provider("azure").provider_id == "browser"
        assert speech.get_stt_provider("openai").provider_id == "browser"
        assert speech.tts_configured() is False and speech.stt_configured() is False

    # Install a fake local Piper binary and a Hindi model inside tmp_path (no network).
    binary = tmp_path / "piper"
    binary.write_text(
        "#!/bin/sh\n"
        "out=''\n"
        "while [ $# -gt 0 ]; do\n"
        "  case \"$1\" in --output_file) out=\"$2\"; shift 2;; *) shift;; esac\n"
        "done\n"
        "cat >/dev/null\n"
        "printf 'RIFFfake-local-wav' > \"$out\"\n",
        encoding="utf-8",
    )
    binary.chmod(0o755)
    models = tmp_path / "voices"
    models.mkdir()
    model = models / "hi_IN-test-medium.onnx"
    model.write_bytes(b"fake-onnx-model")
    (models / "hi_IN-test-medium.onnx.json").write_text(
        '{"language": {"code": "hi_IN"}, "dataset": "Hindi test voice"}', encoding="utf-8",
    )
    app.config.update(PIPER_BINARY=str(binary), PIPER_MODEL_DIR=str(models))

    with app.app_context():
        status = speech.speech_status()
        assert status["piper"]["available"] is True
        assert status["piper"]["binary_found"] is True
        assert status["piper"]["voice_count"] == 1
        voice = status["piper"]["voices"][0]
        assert voice["id"] == "hi_IN-test-medium"
        assert voice["language"] == "Hindi"
        assert "_path" not in str(status)
        provider = speech.get_tts_provider("piper")
        assert isinstance(provider, speech.LocalPiperProvider) and provider.is_available() is True

    client = _login(app.test_client())
    status_payload = client.get("/assistant/status").get_json()
    assert status_payload["speech"]["piper"]["available"] is True
    assert status_payload["speech"]["piper"]["voices"][0]["id"] == "hi_IN-test-medium"

    # Optional local Piper can synthesize on the server at ₹0 (local subprocess only).
    r = client.post("/assistant/tts", json={
        "text": "नमस्ते, आज की बिक्री ₹510.00 रही।",
        "provider": "piper",
        "language": "hi-IN",
        "voice_id": "hi_IN-test-medium",
        "speed": 1.0,
        "pitch": 1.0,
    })
    assert r.status_code == 200
    assert r.mimetype == "audio/wav"
    assert r.get_data().startswith(b"RIFFfake-local-wav")
    assert r.headers["Cache-Control"] == "no-store"

    # Missing/unknown local voice falls back to the first local model; missing binary reports safe fallback.
    app.config.update(PIPER_BINARY=str(tmp_path / "missing-piper"))
    r2 = client.post("/assistant/tts", json={"text": "नमस्ते", "provider": "piper"})
    assert r2.status_code == 503
    assert r2.get_json()["code"] == "use_browser_tts" and r2.get_json()["fallback"] == "browser"

    page = client.get("/assistant/voice-settings")
    html = page.get_data(as_text=True)
    assert page.status_code == 200
    assert "Local Piper" in html and "₹0 recurring voice cost" in html


def test_voice_settings_page_and_assets_meet_csp_and_ui_contract(app):
    _make_owner(app)
    client = _login(app.test_client())

    page = client.get("/assistant/voice-settings")
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    headers = page.headers
    csp = headers["Content-Security-Policy"]
    assert "script-src 'self';" in csp and "style-src 'self';" in csp
    assert "unsafe-inline" not in csp
    assert headers["Permissions-Policy"] == "camera=(), microphone=(self), geolocation=()"
    assert re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html) is None
    assert re.search(r"\sstyle\s*=", html) is None
    assert re.search(r"\son[a-z]+\s*=", html) is None
    for marker in (
        'data-vs-field="assistant_enabled"',
        'data-vs-field="language"',
        'data-vs-field="speech_pitch"',
        'value="mr-IN"',
        'data-vs-provider',
        'data-vs-device-voice',
        'data-vs-test-voice',
        'data-vs-compat="tts"',
        'data-vs-compat="stt"',
        'data-vs-compat="marathi"',
        'data-vs-compat="piper"',
        "js/voice-engine.js",
        "js/voice-settings.js",
    ):
        assert marker in html, marker

    engine_js = client.get("/static/js/voice-engine.js")
    assert engine_js.status_code == 200
    text = engine_js.get_data(as_text=True)
    for marker in ("SpeechRecognition", "speechSynthesis", "pickVoice", "getVoices", "onvoiceschanged", "mr-IN"):
        assert marker in text, marker
    assert "innerHTML" not in text and "eval(" not in text
    assert "https://" not in text and "http://" not in text  # no external speech/CDN calls

    settings_js = client.get("/static/js/voice-settings.js").get_data(as_text=True)
    assert "innerHTML" not in settings_js and "eval(" not in settings_js
    for marker in ("speechProvider", "piperAvailable", "voice_provider"):
        assert marker in settings_js, marker

    # Floating panel is zero-cost-first and no longer references the disabled server STT path.
    panel_html = client.get("/").get_data(as_text=True)
    assert "data-assistant-voice" in panel_html
    assert "data-assistant-preview-voice" in panel_html
    assert "data-assistant-stop-speech" in panel_html
    assert 'value="mr-IN"' in panel_html
    assistant_js = client.get("/static/js/assistant.js").get_data(as_text=True)
    assert "serverSttEnabled" not in assistant_js and "startServerRecording" not in assistant_js
    assert "voice_provider" in assistant_js and "speech_text" in assistant_js
    assert "innerHTML" not in assistant_js and "eval(" not in assistant_js
