"""Browser QA for the zero-cost voice assistant (Playwright Chromium).

Deterministic browser-voice stubs are injected BEFORE page scripts so the QA
can prove language mapping, dynamic voice lists, honest Marathi fallback
warnings, permission-denied handling, voice-input -> text -> spoken reply,
interrupt/stop and responsive layout without depending on OS voices.

Run: .venv/bin/python scripts/voice_browser_qa.py
"""
import json
import sys
import tempfile
import threading
import time
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from playwright.sync_api import sync_playwright, expect
from werkzeug.serving import make_server

from app import create_app
from app.extensions import db
from app.models import BusinessSettings, User
from app.services import expenses, products, sales, tenancy
from app.services.clock import business_today

ARTIFACTS = ROOT / "artifacts" / "voice"
PASSWORD = "Browser-test-only-2026!"


def _seed(app):
    with app.app_context():
        owner = User(username="owner", display_name="Voice QA Owner")
        owner.set_password(PASSWORD)
        db.session.add_all([owner, BusinessSettings(id=1, business_name="Voice QA Shop")])
        db.session.commit()
        token = tenancy.set_context(1, 1)
        try:
            product = products.create_product(
                {
                    "sku": "VOICE-QA-1", "name": "Voice QA Notebook", "category": "Stationery",
                    "unit": "pc", "purchase_price": "60.00", "selling_price": "255.00",
                    "opening_stock": "10", "low_stock_threshold": "2",
                },
                None,
            )
            today = business_today("Asia/Kolkata")
            sales.create_sale(
                {
                    "items[0][product_id]": str(product.id), "items[0][quantity]": "2",
                    "business_date": today.isoformat(), "customer_name": "Voice QA Customer",
                    "payment_method": "cash", "amount_paid": "510.00",
                },
                owner.id, uuid4().hex[:24],
            )
            expenses.create_expense(
                {"category": "Travel", "amount": "50.00", "business_date": today.isoformat()}, owner.id,
            )
        finally:
            tenancy.restore_context(token)


FAKE_VOICE_ENV = """
(() => {
  const config = %s;
  const voices = config.voices.map(v => Object.assign({voiceURI: 'fake-' + v.name, localService: true, default: false}, v));
  window.__spoken = [];
  window.__cancelled = 0;
  window.__pendingUtterance = null;
  function FakeUtterance(text) {
    this.text = text;
    this.lang = '';
    this.voice = null;
    this.rate = 1;
    this.pitch = 1;
    this.volume = 1;
    this.onstart = null;
    this.onend = null;
    this.onerror = null;
  }
  try { window.SpeechSynthesisUtterance = FakeUtterance; }
  catch (_) { Object.defineProperty(window, 'SpeechSynthesisUtterance', {configurable: true, value: FakeUtterance}); }
  const synth = window.speechSynthesis;
  if (synth) {
    try {
      Object.defineProperty(synth, 'getVoices', {configurable: true, value: () => voices});
      synth.speak = (u) => {
        window.__spoken.push({
          text: u.text, lang: u.lang, voice: u.voice ? u.voice.name : '',
          voiceLang: u.voice ? u.voice.lang : '', rate: u.rate, pitch: u.pitch
        });
        window.__pendingUtterance = u;
        setTimeout(() => { try { if (u.onstart) u.onstart({}); } catch (_) {} }, 10);
        if (!config.hold) {
          setTimeout(() => {
            if (window.__pendingUtterance === u) {
              window.__pendingUtterance = null;
              try { if (u.onend) u.onend({}); } catch (_) {}
            }
          }, 150);
        }
      };
      synth.cancel = () => {
        window.__cancelled += 1;
        const u = window.__pendingUtterance;
        window.__pendingUtterance = null;
        if (u) { try { if (u.onend) u.onend({}); } catch (_) {} }
      };
    } catch (_) {}
  }
  if (config.sttMode) {
    function FakeRecognition() {
      this.lang = '';
      this.continuous = false;
      this.interimResults = false;
      this.maxAlternatives = 1;
      this.onstart = null;
      this.onresult = null;
      this.onerror = null;
      this.onend = null;
    }
    FakeRecognition.prototype.start = function () {
      window.__recognitionLang = this.lang;
      setTimeout(() => { if (this.onstart) this.onstart({}); }, 10);
      if (config.sttMode === 'denied') {
        setTimeout(() => { if (this.onerror) this.onerror({error: 'not-allowed'}); if (this.onend) this.onend({}); }, 30);
      } else if (config.sttMode === 'result') {
        setTimeout(() => {
          const alt = [{transcript: config.sttTranscript || 'Sales today'}];
          const result = Object.assign(alt, {isFinal: true});
          if (this.onresult) this.onresult({resultIndex: 0, results: [result]});
          if (this.onend) this.onend({});
        }, 40);
      }
    };
    FakeRecognition.prototype.stop = function () {};
    FakeRecognition.prototype.abort = function () { if (this.onend) this.onend({}); };
    Object.defineProperty(window, 'SpeechRecognition', {configurable: true, value: FakeRecognition});
    Object.defineProperty(window, 'webkitSpeechRecognition', {configurable: true, value: FakeRecognition});
  } else if (config.disableStt) {
    try { delete window.SpeechRecognition; } catch (_) {}
    try { delete window.webkitSpeechRecognition; } catch (_) {}
    Object.defineProperty(window, 'SpeechRecognition', {configurable: true, value: undefined});
    Object.defineProperty(window, 'webkitSpeechRecognition', {configurable: true, value: undefined});
  }
})();
"""


def _wait_js(page, expression, timeout=10.0):
    """Poll a JS expression via CDP evaluate (wait_for_function uses in-page eval
    which the strict script-src 'self' CSP can reject depending on timing)."""
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        last = page.evaluate(expression)
        if last:
            return last
        page.wait_for_timeout(100)
    raise AssertionError(f"Timed out waiting for: {expression} (last={last!r})")


def _login(page, base):
    page.goto(base + "/auth/login")
    page.locator('[name="username"]').fill("owner")
    page.locator('[name="password"]').fill(PASSWORD)
    page.locator('form:has(input[name="password"]) button[type="submit"]').click()
    page.wait_for_url(base + "/")


def _open_assistant(page):
    page.locator("[data-assistant-launcher]").click()
    expect(page.locator("[data-assistant-panel]")).to_be_visible()


def _last_spoken(page):
    return page.evaluate("window.__spoken.length ? window.__spoken[window.__spoken.length - 1] : null")


def _assert_no_overflow(page, width):
    page.set_viewport_size({"width": width, "height": 900})
    page.wait_for_timeout(120)
    metrics = page.evaluate(
        """() => {
          const panel = document.querySelector('[data-assistant-panel]');
          const r = panel ? panel.getBoundingClientRect() : null;
          return {doc: document.documentElement.scrollWidth, win: window.innerWidth,
                  panel: r ? {left: r.left, right: r.right, width: r.width} : null};
        }"""
    )
    assert metrics["doc"] <= metrics["win"], (width, metrics)
    assert metrics["panel"] and metrics["panel"]["left"] >= -0.5 and metrics["panel"]["right"] <= metrics["win"] + 0.5, (width, metrics)


def run():
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    results = []
    with tempfile.TemporaryDirectory(prefix="biznova-voice-qa-") as directory:
        app = create_app("testing", {
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{directory}/voice-browser.sqlite",
            "WTF_CSRF_ENABLED": True,
            "AI_API_KEY": "",
            "AI_BASE_URL": "",
        })
        with app.app_context():
            db.create_all()
        _seed(app)
        server = make_server("127.0.0.1", 0, app, threaded=True)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        base = f"http://127.0.0.1:{server.server_port}"
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch()

                # ---------------------------------------------------------- scenario A: full device voices
                ctx = browser.new_context(viewport={"width": 1440, "height": 1000}, reduced_motion="reduce")
                page = ctx.new_page()
                errors, external = [], []
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.on("request", lambda r: external.append(r.url) if not r.url.startswith((base, "data:", "blob:")) else None)
                page.add_init_script(FAKE_VOICE_ENV % json.dumps({
                    "voices": [
                        {"name": "Fake Hindi", "lang": "hi-IN", "localService": True, "default": True},
                        {"name": "Fake Marathi", "lang": "mr-IN", "localService": True},
                        {"name": "Fake English India", "lang": "en-IN", "localService": True},
                    ],
                    "hold": True,
                }))
                _login(page, base)
                _open_assistant(page)
                _wait_js(page, "document.querySelectorAll('[data-assistant-voice] option').length >= 4")
                voice_options = page.locator("[data-assistant-voice] option").all_text_contents()
                assert any("Fake Hindi" in t for t in voice_options) and any("Fake Marathi" in t for t in voice_options), voice_options

                # Hindi preview uses the Hindi device voice.
                page.locator("[data-assistant-lang]").select_option("hi-IN")
                expect(page.locator("[data-assistant-voice-warning]")).to_be_hidden()
                page.locator("[data-assistant-preview-voice]").click()
                _wait_js(page, "window.__spoken.length === 1")
                hi = _last_spoken(page)
                assert hi["lang"] == "hi-IN" and hi["voice"] == "Fake Hindi", hi
                assert "नमस्ते" in hi["text"], hi
                expect(page.locator("[data-assistant-stop-speech]")).to_be_visible()
                # Stop/interrupt while speaking.
                page.locator("[data-assistant-stop-speech]").click()
                expect(page.locator("[data-assistant-stop-speech]")).to_be_hidden()
                expect(page.locator("[data-assistant-voice-status]")).to_contain_text("Voice stopped")
                assert page.evaluate("window.__cancelled") >= 1
                results.append("Hindi preview uses dynamically detected hi-IN voice; Stop voice interrupts playback")

                # Marathi preview uses the Marathi device voice.
                page.locator("[data-assistant-lang]").select_option("mr-IN")
                page.locator("[data-assistant-preview-voice]").click()
                _wait_js(page, "window.__spoken.length === 2")
                mr = _last_spoken(page)
                assert mr["lang"] == "mr-IN" and mr["voice"] == "Fake Marathi", mr
                assert "नमस्कार" in mr["text"], mr
                page.locator("[data-assistant-stop-speech]").click()

                # Hindi text question -> real tenant data -> spoken in Hindi with currency expanded.
                page.locator("[data-assistant-lang]").select_option("hi-IN")
                page.locator("[data-assistant-input]").fill("आज की बिक्री कितनी है?")
                page.locator("[data-assistant-input]").press("Enter")
                last_bot = page.locator(".assistant-message-bot").last
                expect(last_bot).to_contain_text("₹510.00", timeout=10000)
                _wait_js(page, "window.__spoken.length === 3")
                spoken = _last_spoken(page)
                assert spoken["lang"] == "hi-IN" and spoken["voice"] == "Fake Hindi", spoken
                assert "रुपये" in spoken["text"] and "₹" not in spoken["text"], spoken
                page.screenshot(path=str(ARTIFACTS / "assistant-hindi-1440.png"), full_page=False)
                results.append("Hindi typed question returns real tenant sales and speaks expanded rupee words")

                # Marathi question -> Marathi answer -> Marathi voice.
                page.locator("[data-assistant-lang]").select_option("mr-IN")
                page.locator("[data-assistant-input]").fill("आजची विक्री किती आहे?")
                page.locator("[data-assistant-input]").press("Enter")
                expect(page.locator(".assistant-message-bot").last).to_contain_text("₹510.00", timeout=10000)
                expect(page.locator(".assistant-message-bot").last).to_contain_text("इनव्हॉइस")
                _wait_js(page, "window.__spoken.length === 4")
                spoken_mr = _last_spoken(page)
                assert spoken_mr["lang"] == "mr-IN" and spoken_mr["voice"] == "Fake Marathi", spoken_mr
                assert "रुपये" in spoken_mr["text"], spoken_mr
                page.locator("[data-assistant-stop-speech]").click()
                page.screenshot(path=str(ARTIFACTS / "assistant-marathi-1440.png"), full_page=False)
                results.append("Marathi question returns Marathi answer and speaks with the Marathi voice")

                # Hinglish question -> English-letter answer -> en-IN voice.
                page.locator("[data-assistant-lang]").select_option("hi-Latn")
                page.locator("[data-assistant-input]").fill("Aaj ka kharcha kitna hai?")
                page.locator("[data-assistant-input]").press("Enter")
                expect(page.locator(".assistant-message-bot").last).to_contain_text("₹50.00", timeout=10000)
                _wait_js(page, "window.__spoken.length === 5")
                spoken_hinglish = _last_spoken(page)
                assert spoken_hinglish["lang"] == "en-IN" and spoken_hinglish["voice"] == "Fake English India", spoken_hinglish
                assert "rupaye" in spoken_hinglish["text"].lower() and "₹" not in spoken_hinglish["text"], spoken_hinglish
                page.locator("[data-assistant-stop-speech]").click()
                results.append("Hinglish question answers in Hinglish and speaks with en-IN voice")

                # Responsive: no horizontal overflow with panel open.
                for width in (360, 768, 1440):
                    _assert_no_overflow(page, width)
                page.set_viewport_size({"width": 360, "height": 800})
                page.locator("[data-assistant-panel]").screenshot(path=str(ARTIFACTS / "assistant-360.png"))
                results.append("Assistant panel fits viewport at 360, 768 and 1440 without horizontal overflow")
                assert not errors, errors
                assert not external, external
                results.append("Scenario A: no JS errors and no external network requests")
                ctx.close()

                # ---------------------------------------------------------- scenario B: no Marathi voice installed
                ctx = browser.new_context(viewport={"width": 1440, "height": 1000}, reduced_motion="reduce")
                page = ctx.new_page()
                errors, external = [], []
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.on("request", lambda r: external.append(r.url) if not r.url.startswith((base, "data:", "blob:")) else None)
                page.add_init_script(FAKE_VOICE_ENV % json.dumps({
                    "voices": [
                        {"name": "Fake Hindi", "lang": "hi-IN", "localService": True, "default": True},
                        {"name": "Fake English India", "lang": "en-IN", "localService": True},
                    ],
                    "hold": False,
                }))
                _login(page, base)
                _open_assistant(page)
                _wait_js(page, "document.querySelectorAll('[data-assistant-voice] option').length >= 3")
                page.locator("[data-assistant-lang]").select_option("mr-IN")
                warning = page.locator("[data-assistant-voice-warning]")
                expect(warning).to_be_visible()
                expect(warning).to_contain_text("No मराठी (Marathi) voice is installed on this device")
                expect(warning).to_contain_text("Fake Hindi")
                expect(warning).to_contain_text("Marathi pronunciation may be imperfect")
                page.locator("[data-assistant-preview-voice]").click()
                _wait_js(page, "window.__spoken.length === 1")
                fallback = _last_spoken(page)
                assert fallback["voice"] == "Fake Hindi" and fallback["lang"] == "hi-IN", fallback
                assert "नमस्कार" in fallback["text"], fallback
                page.screenshot(path=str(ARTIFACTS / "assistant-no-marathi-1440.png"), full_page=False)
                results.append("Missing Marathi voice shows honest warning and falls back to Hindi Devanagari voice")

                # Settings page diagnostics for the same device (no Marathi voice).
                page.goto(base + "/assistant/voice-settings")
                _wait_js(page, "document.querySelector('[data-vs-compat=\"tts\"]').textContent !== 'Checking…'")
                compat = {
                    key: page.locator(f'[data-vs-compat="{key}"]').inner_text()
                    for key in ("tts", "voices", "lang-voice", "marathi", "stt", "mic", "piper", "piper-voices")
                }
                assert compat["tts"] == "Supported", compat
                assert compat["voices"].startswith("2 found (2 on-device)"), compat
                assert compat["marathi"] == "Not installed", compat
                assert compat["piper"] == "Not installed" and compat["piper-voices"] == "0", compat
                compat_warning = page.locator("[data-vs-compat-warning]")
                expect(compat_warning).to_be_visible()
                settings_voice_options = page.locator("[data-vs-device-voice] option").all_text_contents()
                assert any("Fake Hindi" in t for t in settings_voice_options), settings_voice_options
                assert any("Fake English India" in t for t in settings_voice_options), settings_voice_options
                page.locator("#vs-language").select_option("mr-IN")
                expect(compat_warning).to_contain_text("No मराठी (Marathi) voice is installed on this device")
                detected = page.locator("[data-vs-detected-voices] option").all_text_contents()
                assert any("No installed voice for मराठी (Marathi)" in t for t in detected), detected
                page.locator("[data-vs-test-voice]").click()
                _wait_js(page, "window.__spoken.length >= 1")
                preview = _last_spoken(page)
                assert preview["lang"] == "hi-IN" and preview["voice"] == "Fake Hindi", preview
                expect(page.locator("[data-vs-preview-warning]")).to_contain_text("No मराठी (Marathi) voice is installed")
                page.screenshot(path=str(ARTIFACTS / "settings-no-marathi-1440.png"), full_page=True)
                results.append("Voice settings show live diagnostics, dynamic voices and Marathi warning; preview falls back honestly")

                # Provider select: Piper is not installed, so preview stays on browser voice.
                provider_options = page.locator("[data-vs-provider] option").evaluate_all("els => els.map(e => ({value: e.value, disabled: e.disabled, text: e.textContent}))")
                assert provider_options[0]["value"] == "browser" and provider_options[1]["value"] == "piper", provider_options
                assert provider_options[1]["disabled"] is True and "not installed" in provider_options[1]["text"].lower(), provider_options
                assert "₹0 recurring voice cost" in page.locator("body").inner_text()
                results.append("Provider select offers browser-first TTS and disables uninstalled local Piper")

                # Save preferences from the settings page and prove they reach the floating assistant.
                page.locator("#vs-speed").select_option("1.15")
                page.locator("#vs-pitch").select_option("0.9")
                page.locator("[data-vs-save]").click()
                expect(page.locator("[data-vs-status]")).to_contain_text("Preferences saved")
                results.append("Voice settings save language, speed and pitch preferences")
                assert not errors, errors
                assert not external, external
                ctx.close()

                # ---------------------------------------------------------- scenario C: browser with no voices / no STT
                ctx = browser.new_context(viewport={"width": 1440, "height": 1000}, reduced_motion="reduce")
                page = ctx.new_page()
                errors = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.add_init_script(FAKE_VOICE_ENV % json.dumps({"voices": [], "hold": False, "disableStt": True}))
                _login(page, base)
                _open_assistant(page)
                warning = page.locator("[data-assistant-voice-warning]")
                expect(warning).to_be_visible()
                expect(warning).to_contain_text("No browser voices are available yet")
                voice_options = page.locator("[data-assistant-voice] option").all_text_contents()
                assert len(voice_options) == 1 and "Auto voice" in voice_options[0], voice_options
                page.locator("[data-assistant-mic]").click()
                expect(page.locator("[data-assistant-voice-status]")).to_contain_text("Voice input isn't supported in this browser")
                assert page.locator("[data-assistant-voice-status]").get_attribute("data-tone") == "error"
                # Text chat still works and calls the default browser voice.
                # (The account still has the mr-IN preference saved by scenario B.)
                page.locator("[data-assistant-lang]").select_option("en-IN")
                page.locator("[data-assistant-input]").fill("Sales today")
                page.locator("[data-assistant-input]").press("Enter")
                expect(page.locator(".assistant-message-bot").last).to_contain_text("₹510.00", timeout=10000)
                _wait_js(page, "window.__spoken.length === 1")
                no_voice = _last_spoken(page)
                assert no_voice["voice"] == "" and no_voice["lang"] == "en-IN", no_voice
                assert "five hundred ten rupees" in no_voice["text"].lower(), no_voice
                assert abs(no_voice["rate"] - 1.15) < 0.001 and abs(no_voice["pitch"] - 0.9) < 0.001, no_voice
                page.goto(base + "/assistant/voice-settings")
                _wait_js(page, "document.querySelector('[data-vs-compat=\"tts\"]').textContent !== 'Checking…'")
                assert page.locator('[data-vs-compat="voices"]').inner_text() == "0 found (0 on-device)"
                assert page.locator('[data-vs-compat="stt"]').inner_text() == "Not supported"
                expect(page.locator("[data-vs-compat-warning]")).to_contain_text("No browser voices are available yet")
                page.screenshot(path=str(ARTIFACTS / "settings-no-voices-1440.png"), full_page=True)
                assert not errors, errors
                results.append("No device voices / no STT browser: honest warning, text chat still works and speaks with browser default")
                ctx.close()

                # ---------------------------------------------------------- scenario D: microphone permission denied
                ctx = browser.new_context(viewport={"width": 1440, "height": 1000}, reduced_motion="reduce")
                page = ctx.new_page()
                errors = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.add_init_script(FAKE_VOICE_ENV % json.dumps({
                    "voices": [{"name": "Fake Hindi", "lang": "hi-IN", "localService": True}],
                    "hold": False, "sttMode": "denied",
                }))
                _login(page, base)
                _open_assistant(page)
                _wait_js(page, "document.querySelectorAll('[data-assistant-voice] option').length >= 2")
                page.locator("[data-assistant-mic]").click()
                expect(page.locator("[data-assistant-voice-status]")).to_contain_text("Microphone permission is blocked")
                expect(page.locator("[data-assistant-voice-status]")).to_contain_text("type your question instead")
                assert page.locator("[data-assistant-mic]").get_attribute("aria-pressed") == "false"
                # Auto-detect so the Hinglish question is detected as hi-Latn.
                page.locator("[data-assistant-lang]").select_option("auto")
                page.locator("[data-assistant-input]").fill("Aaj ka kharcha kitna hai?")
                page.locator("[data-assistant-input]").press("Enter")
                expect(page.locator(".assistant-message-bot").last).to_contain_text("₹50.00", timeout=10000)
                page.screenshot(path=str(ARTIFACTS / "assistant-mic-denied-1440.png"), full_page=False)
                assert not errors, errors
                results.append("Microphone permission denial shows clear fallback message; typing still answers")
                ctx.close()

                # ---------------------------------------------------------- scenario E: voice input -> reply
                ctx = browser.new_context(viewport={"width": 1440, "height": 1000}, reduced_motion="reduce")
                page = ctx.new_page()
                errors = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.add_init_script(FAKE_VOICE_ENV % json.dumps({
                    "voices": [
                        {"name": "Fake Hindi", "lang": "hi-IN", "localService": True},
                        {"name": "Fake Marathi", "lang": "mr-IN", "localService": True},
                    ],
                    "hold": False, "sttMode": "result", "sttTranscript": "आजची विक्री किती आहे?",
                }))
                _login(page, base)
                _open_assistant(page)
                _wait_js(page, "document.querySelectorAll('[data-assistant-voice] option').length >= 3")
                page.locator("[data-assistant-lang]").select_option("mr-IN")
                page.locator("[data-assistant-mic]").click()
                _wait_js(page, "window.__spoken.length === 1", timeout=10)
                assert page.evaluate("window.__recognitionLang") == "mr-IN"
                expect(page.locator(".assistant-message-user").last).to_contain_text("आजची विक्री किती आहे?")
                expect(page.locator(".assistant-message-bot").last).to_contain_text("₹510.00", timeout=10000)
                spoken = _last_spoken(page)
                assert spoken["lang"] == "mr-IN" and spoken["voice"] == "Fake Marathi", spoken
                page.screenshot(path=str(ARTIFACTS / "assistant-voice-input-1440.png"), full_page=False)
                assert not errors, errors
                results.append("Browser voice input (mr-IN) sends transcript, answers from real data and speaks the reply")
                ctx.close()

                browser.close()
        finally:
            server.shutdown()
            worker.join(timeout=5)
    (ARTIFACTS / "voice-browser-results.json").write_text(json.dumps({"passed": results}, indent=2), encoding="utf-8")
    print(json.dumps({"passed": results}, indent=2))


if __name__ == "__main__":
    run()
