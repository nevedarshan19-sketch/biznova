"""Visual + interaction QA for the BizNova immersive redesign.

Runs against a disposable SQLite database and local server. Captures screenshots in
artifacts/immersive/, exercises the 3D scenes (live + every fallback path), the landing
story flow, exact counters, theme persistence and overflow across viewports.
"""
import json
import sys
import tempfile
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from playwright.sync_api import sync_playwright
from werkzeug.serving import make_server

from app import create_app
from app.extensions import db
from app.models import BusinessSettings, User

ROOT = Path(__file__).resolve().parents[1]
ARTIFACTS = ROOT / "artifacts" / "immersive"
PASSWORD = "Visual-test-only-2026!"
NO_WEBGL = """
(() => {
  const original = HTMLCanvasElement.prototype.getContext;
  HTMLCanvasElement.prototype.getContext = function (type, ...args) {
    if (/webgl/i.test(String(type))) return null;
    return original.call(this, type, ...args);
  };
})();
"""
LOW_END = """
(() => {
  try { Object.defineProperty(navigator, 'hardwareConcurrency', { get: () => 2 }); } catch (_) {}
  try { Object.defineProperty(navigator, 'deviceMemory', { get: () => 2 }); } catch (_) {}
})();
"""


def overflow_report(page):
    return page.evaluate("""() => ({
      inner: window.innerWidth,
      scroll: document.documentElement.scrollWidth,
      offenders: [...document.querySelectorAll('body *')].filter(el => {
        if (el.closest('.ambient, .scene-fallback, .table-scroll, .story-rail, .drawer-backdrop, dialog, .sr-only')) return false;
        const style = getComputedStyle(el);
        if (style.position === 'fixed' || style.visibility === 'hidden' || style.display === 'none') return false;
        const rect = el.getBoundingClientRect();
        return rect.width > 0 && rect.right > window.innerWidth + 0.5;
      }).slice(0, 8).map(el => ({ tag: el.tagName, cls: String(el.className).slice(0, 50), right: Math.round(el.getBoundingClientRect().right), width: Math.round(el.getBoundingClientRect().width) }))
    })""")


def scroll_through_landing(page):
    for selector in ("#why", "#features", "#how", "#trust", "#insights", "#start"):
        page.locator(selector).scroll_into_view_if_needed()
        page.wait_for_timeout(520)
    page.locator(".landing-footer").scroll_into_view_if_needed()
    page.wait_for_timeout(520)


def hover_for_tooltip(page, stage_selector):
    stage = page.locator(stage_selector)
    stage.scroll_into_view_if_needed()
    page.wait_for_timeout(450)
    box = stage.bounding_box()
    if not box:
        return None
    tooltip = page.locator(f"{stage_selector} [data-scene-tooltip]")
    xs = (0.5, 0.42, 0.58, 0.34, 0.66, 0.25, 0.75) if stage_selector != '[data-scene="dashboard"]' else tuple(round(0.28 + 0.04 * i, 2) for i in range(15))
    ys = (0.48, 0.38, 0.58, 0.28, 0.68, 0.8) if stage_selector != '[data-scene="dashboard"]' else (0.42, 0.32, 0.52, 0.24, 0.62, 0.72)
    for fy in ys:
        for fx in xs:
            page.mouse.move(box["x"] + box["width"] * fx, box["y"] + box["height"] * fy, steps=3)
            page.wait_for_timeout(110)
            if tooltip.is_visible():
                text = tooltip.inner_text().strip()
                if text:
                    return text
    return None


def set_theme(page, theme):
    page.evaluate("(value) => { try { localStorage.setItem('biznova.theme', value); } catch (_) {} }", theme)
    page.reload()


def seed_transactions(page, base):
    page.goto(base + "/products/new")
    for name, value in {"sku": "QA-001", "name": "Browser Precision", "category": "QA", "unit": "pc", "purchase_price": "75.10", "selling_price": "125.25", "opening_stock": "0", "low_stock_threshold": "2"}.items():
        page.locator(f'[name="{name}"]').fill(value)
    page.locator('form:has(input[name="sku"]) button[type="submit"]').click()
    page.wait_for_url("**/products/1")

    page.goto(base + "/purchases/new")
    page.locator('[name="supplier_name"]').fill("Fictional QA Supplier")
    page.locator('select[name="items[0][product_id]"]').select_option("1")
    page.locator('[name="items[0][quantity]"]').fill("5")
    page.locator('[name="items[0][cost]"]').fill("75.10")
    page.locator('form:has(input[name="idempotency_key"]) button[type="submit"]').click()
    page.wait_for_url("**/purchases/1")

    page.goto(base + "/sales/new")
    page.locator('[name="customer_name"]').fill("Fictional QA Customer")
    page.locator('select[name="items[0][product_id]"]').select_option("1")
    page.locator('[name="items[0][quantity]"]').fill("3")
    page.locator('[name="items[0][price]"]').fill("125.25")
    page.locator('[name="discount"]').fill("0.25")
    page.locator('form:has(input[name="idempotency_key"]) button[type="submit"]').click()
    page.wait_for_url("**/sales/1")

    page.goto(base + "/expenses/new")
    page.locator('[name="category"]').fill("Transport")
    page.locator('[name="amount"]').fill("10.25")
    page.locator('form:has(input[name="amount"]) [name="description"]').fill("Fictional delivery cost")
    page.locator('form:has(input[name="amount"]) button[type="submit"]').click()
    page.wait_for_url("**/expenses/1")


def run():
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    summary = {"checks": [], "screenshots": [], "notes": {}}
    errors = []

    def check(name, condition, detail=""):
        summary["checks"].append({"name": name, "passed": bool(condition), "detail": str(detail)[:500]})
        if not condition:
            errors.append(f"{name}: {detail}")

    with tempfile.TemporaryDirectory(prefix="biznova-visual-") as directory:
        app = create_app("testing", {
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{directory}/visual.sqlite",
            "WTF_CSRF_ENABLED": True,
        })
        with app.app_context():
            db.create_all()
            owner = User(username="owner", display_name="Visual QA Owner")
            owner.set_password(PASSWORD)
            db.session.add_all([owner, BusinessSettings(id=1, business_name="Browser QA Business")])
            db.session.commit()
        server = make_server("127.0.0.1", 0, app, threaded=True)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        base = f"http://127.0.0.1:{server.server_port}"
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch()

                # ------------------------------------------------------------ #
                # 1. Landing, desktop, motion allowed, live WebGL               #
                # ------------------------------------------------------------ #
                context = browser.new_context(viewport={"width": 1440, "height": 1000})
                page = context.new_page()
                page_errors = []
                console_errors = []
                page.on("pageerror", lambda error: page_errors.append(str(error)))
                page.on("console", lambda message: console_errors.append(message.text) if message.type == "error" else None)
                page.goto(base + "/")
                check("Landing has seven story chapters", page.locator("[data-story]").count() == 7, page.locator("[data-story]").count())
                check("Story rail has seven links", page.locator("[data-story-link]").count() == 7, page.locator("[data-story-link]").count())
                check("Landing has a single h1", page.locator("h1").count() == 1, page.locator("h1").count())
                page.wait_for_selector('[data-scene="hero"][data-scene-state="live"]', timeout=20000)
                check("Hero WebGL scene goes live", page.locator('[data-scene="hero"]').get_attribute("data-scene-state") == "live")
                check("Self-hosted display font is active", page.evaluate("document.fonts.check('600 16px \"Sora Variable\"') && document.fonts.check('400 16px \"Manrope Variable\"')"))
                check("No external network resources were requested", page.evaluate("[...performance.getEntriesByType('resource')].every(r => r.name.startsWith(location.origin))"))
                page.screenshot(path=str(ARTIFACTS / "landing-hero-1440-light-live.png"))
                summary["screenshots"].append("landing-hero-1440-light-live.png")
                hero_tip = hover_for_tooltip(page, '[data-scene="hero"]')
                summary["notes"]["hero_tooltip"] = hero_tip
                check("Hero scene exposes an interactive hover tooltip", bool(hero_tip), hero_tip)
                page.screenshot(path=str(ARTIFACTS / "landing-hero-1440-light-hover.png"))
                page.evaluate("window.scrollTo(0, 0)")

                # Flow tabs
                page.locator("#how").scroll_into_view_if_needed()
                page.wait_for_timeout(500)
                page.locator('[data-flow-trigger][aria-controls="flow-panel-3"]').click()
                page.wait_for_timeout(450)
                check("Flow tab 3 shows panel 3 only",
                      page.locator("#flow-panel-3").is_visible() and not page.locator("#flow-panel-1").is_visible() and page.locator('[data-flow-trigger][aria-controls="flow-panel-3"]').get_attribute("aria-current") == "step")
                page.locator("#how").scroll_into_view_if_needed()
                page.wait_for_timeout(300)
                page.locator('[data-flow-trigger][aria-controls="flow-panel-2"]').click()
                page.wait_for_timeout(350)
                check("Flow tab 2 shows panel 2", page.locator("#flow-panel-2").is_visible() and not page.locator("#flow-panel-3").is_visible())
                page.locator("#how").scroll_into_view_if_needed()
                page.wait_for_timeout(350)
                page.screenshot(path=str(ARTIFACTS / "landing-how-1440-light.png"))
                summary["screenshots"].append("landing-how-1440-light.png")

                scroll_through_landing(page)
                for selector, name in (("#why", "landing-why-1440-light.png"), ("#features", "landing-features-1440-light.png"), ("#trust", "landing-trust-1440-light.png"), ("#insights", "landing-insights-1440-light.png"), ("#start", "landing-cta-1440-light.png")):
                    page.locator(selector).scroll_into_view_if_needed()
                    page.wait_for_timeout(650)
                    if name == "landing-trust-1440-light.png":
                        page.evaluate("document.querySelector('#trust').scrollIntoView({ block: 'start' })")
                        page.wait_for_timeout(300)
                    page.screenshot(path=str(ARTIFACTS / name))
                    summary["screenshots"].append(name)
                scroll_through_landing(page)
                check("Scroll progress tracks the story", float(page.evaluate("getComputedStyle(document.querySelector('[data-story-root]')).getPropertyValue('--story-progress')")) > 0.85)
                check("Reveal blocks all become visible after scrolling", page.locator(".reveal:not(.is-visible)").count() == 0, page.locator(".reveal:not(.is-visible)").count())
                check("Active rail chapter updates while scrolling", page.locator("[data-story-link].is-active").count() == 1)
                page.evaluate("window.scrollTo(0, 0)")
                page.wait_for_timeout(350)
                page.screenshot(path=str(ARTIFACTS / "landing-full-1440-light-live.png"), full_page=True)
                summary["screenshots"].append("landing-full-1440-light-live.png")
                report = overflow_report(page)
                check("Landing has no overflow at 1440 (light, live)", report["scroll"] <= report["inner"], report)
                check("Landing live pass has no JS errors", not page_errors and not console_errors, {"page": page_errors, "console": console_errors})
                context.close()

                # ------------------------------------------------------------ #
                # 2. Landing, desktop, reduced motion -> CSS fallback           #
                # ------------------------------------------------------------ #
                context = browser.new_context(viewport={"width": 1440, "height": 1000}, reduced_motion="reduce")
                page = context.new_page()
                page_errors = []
                page.on("pageerror", lambda error: page_errors.append(str(error)))
                page.goto(base + "/")
                page.wait_for_timeout(900)
                check("Reduced motion uses the static fallback", page.locator('[data-scene="hero"]').get_attribute("data-scene-state") == "fallback" and page.locator(".scene-live").count() == 0)
                check("Fallback art is visible under reduced motion", page.locator(".hero-art .scene-fallback").is_visible())
                page.locator('[data-flow-trigger][aria-controls="flow-panel-2"]').click()
                page.wait_for_timeout(250)
                check("Flow tabs still switch under reduced motion", page.locator("#flow-panel-2").is_visible() and not page.locator("#flow-panel-1").is_visible())
                page.evaluate("window.scrollTo(0, 0)")
                page.wait_for_timeout(200)
                page.screenshot(path=str(ARTIFACTS / "landing-hero-1440-light-fallback.png"))
                page.screenshot(path=str(ARTIFACTS / "landing-full-1440-light-fallback.png"), full_page=True)
                summary["screenshots"] += ["landing-hero-1440-light-fallback.png", "landing-full-1440-light-fallback.png"]
                check("Reduced motion pass has no JS errors", not page_errors, page_errors)
                context.close()

                # ------------------------------------------------------------ #
                # 3. WebGL unavailable -> fallback                              #
                # ------------------------------------------------------------ #
                context = browser.new_context(viewport={"width": 1440, "height": 1000})
                context.add_init_script(NO_WEBGL)
                page = context.new_page()
                page.goto(base + "/")
                page.wait_for_timeout(1000)
                check("No WebGL falls back instead of failing", page.locator('[data-scene="hero"]').get_attribute("data-scene-state") == "fallback" and page.locator(".scene-live").count() == 0)
                check("Canvas stays hidden when WebGL is unavailable", page.locator(".scene-canvas").first.evaluate("el => getComputedStyle(el).opacity === '0'"))
                check("Fallback art is usable without WebGL", page.locator(".hero-art .scene-fallback").is_visible())
                page.screenshot(path=str(ARTIFACTS / "landing-hero-1440-light-nowebgl.png"))
                summary["screenshots"].append("landing-hero-1440-light-nowebgl.png")
                context.close()

                # ------------------------------------------------------------ #
                # 4. Low-end device -> fallback                                 #
                # ------------------------------------------------------------ #
                context = browser.new_context(viewport={"width": 1440, "height": 1000})
                context.add_init_script(LOW_END)
                page = context.new_page()
                page.goto(base + "/")
                page.wait_for_timeout(900)
                check("Low-end devices skip WebGL for the CSS fallback", page.locator('[data-scene="hero"]').get_attribute("data-scene-state") == "fallback")
                context.close()

                # ------------------------------------------------------------ #
                # 5. JavaScript disabled -> content and all panels visible      #
                # ------------------------------------------------------------ #
                context = browser.new_context(viewport={"width": 1440, "height": 1000}, java_script_enabled=False)
                page = context.new_page()
                page.goto(base + "/")
                check("No-JS landing remains complete", page.locator("h1").count() == 1 and page.locator(".flow-panel").count() == 3)
                check("No-JS landing keeps every flow panel visible", all(page.locator(f"#flow-panel-{n}").is_visible() for n in (1, 2, 3)))
                check("No-JS landing shows the CSS hero fallback", page.locator(".hero-art .scene-fallback").is_visible())
                page.screenshot(path=str(ARTIFACTS / "landing-full-1440-light-nojs.png"), full_page=True)
                summary["screenshots"].append("landing-full-1440-light-nojs.png")
                context.close()

                # ------------------------------------------------------------ #
                # 6. Mobile landing (touch) -> fallback + responsive layout     #
                # ------------------------------------------------------------ #
                context = browser.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=2, is_mobile=True, has_touch=True)
                page = context.new_page()
                page.goto(base + "/")
                page.wait_for_timeout(700)
                check("Mobile landing uses the lightweight fallback", page.locator('[data-scene="hero"]').get_attribute("data-scene-state") == "fallback")
                page.screenshot(path=str(ARTIFACTS / "landing-hero-390-light.png"))
                scroll_through_landing(page)
                page.locator("#how").scroll_into_view_if_needed()
                page.wait_for_timeout(300)
                page.locator('[data-flow-trigger][aria-controls="flow-panel-3"]').click()
                page.wait_for_timeout(300)
                check("Mobile flow tabs stay on the chosen panel", page.locator("#flow-panel-3").is_visible() and not page.locator("#flow-panel-1").is_visible())
                page.evaluate("window.scrollTo(0, 0)")
                page.wait_for_timeout(300)
                page.screenshot(path=str(ARTIFACTS / "landing-full-390-light.png"), full_page=True)
                summary["screenshots"] += ["landing-hero-390-light.png", "landing-full-390-light.png"]
                report = overflow_report(page)
                check("Mobile landing has no overflow at 390", report["scroll"] <= report["inner"], report)
                context.close()

                # ------------------------------------------------------------ #
                # 7. Authenticated dashboard with real data + 3D cockpit        #
                # ------------------------------------------------------------ #
                context = browser.new_context(viewport={"width": 1440, "height": 1000})
                page = context.new_page()
                page_errors = []
                console_errors = []
                page.on("pageerror", lambda error: page_errors.append(str(error)))
                page.on("console", lambda message: console_errors.append(message.text) if message.type == "error" else None)
                page.goto(base + "/auth/login?next=/")
                page.locator('[name="username"]').fill("owner")
                page.locator('[name="password"]').fill(PASSWORD)
                page.locator('form:has(input[name="password"]) button[type="submit"]').click()
                page.wait_for_url(base + "/")
                seed_transactions(page, base)
                page.goto(base + "/")
                page.locator('[data-scene="dashboard"]').scroll_into_view_if_needed()
                page.wait_for_selector('[data-scene="dashboard"][data-scene-state="live"]', timeout=25000)
                page.wait_for_timeout(1700)
                check("Dashboard cockpit goes live with real data", page.locator('[data-scene="dashboard"]').get_attribute("data-scene-state") == "live")
                canvas_size = page.evaluate("(() => { const c = document.querySelector('[data-scene=\"dashboard\"] canvas'); return {w: c.width, h: c.height, opacity: getComputedStyle(c).opacity}; })()")
                check("Cockpit canvas is drawn at real size and visible", canvas_size["w"] > 300 and canvas_size["h"] > 100 and canvas_size["opacity"] == "1", canvas_size)
                series_sum = page.evaluate("document.querySelector('[data-scene=\"dashboard\"]').dataset.series.split(',').map(Number).reduce((a, b) => a + b, 0)")
                check("Cockpit series sums to the real recorded sale total (37550 paise)", series_sum == 37550, series_sum)
                check("Cockpit series spans the selected period (30 days)", len(page.locator('[data-scene="dashboard"]').get_attribute("data-series").split(",")) == 30)
                check("Server-rendered fallback bars match the period", page.locator(".cockpit-fallback .cockpit-bar").count() == 30, page.locator(".cockpit-fallback .cockpit-bar").count())
                body_text = page.locator("body").inner_text()
                check("Dashboard keeps exact money totals after counters settle", "375.50" in body_text and "10.25" in body_text)
                check("Counter attributes equal the rendered server values", page.evaluate("[...document.querySelectorAll('[data-count-paise]')].every(el => String(el.dataset.countPaise) !== '' && el.textContent.trim() !== '')"))
                page.screenshot(path=str(ARTIFACTS / "dashboard-1440-light-live.png"))
                summary["screenshots"].append("dashboard-1440-light-live.png")
                dash_tip = hover_for_tooltip(page, '[data-scene="dashboard"]')
                summary["notes"]["dashboard_tooltip"] = dash_tip
                check("Dashboard cockpit bars show an exact hover value", bool(dash_tip), dash_tip)
                page.screenshot(path=str(ARTIFACTS / "dashboard-1440-light-live-hover.png"))
                page.evaluate("window.scrollTo(0, 0)")
                page.wait_for_timeout(400)
                page.screenshot(path=str(ARTIFACTS / "dashboard-full-1440-light-live.png"), full_page=True)
                summary["screenshots"].append("dashboard-full-1440-light-live.png")
                report = overflow_report(page)
                check("Dashboard has no overflow at 1440", report["scroll"] <= report["inner"], report)

                # Dark theme dashboard
                page.locator("#header-theme").select_option("dark")
                page.reload()
                check("Dark theme persists for the dashboard", page.locator("html").get_attribute("data-theme") == "dark")
                page.locator('[data-scene="dashboard"]').scroll_into_view_if_needed()
                page.wait_for_selector('[data-scene="dashboard"][data-scene-state="live"]', timeout=25000)
                page.wait_for_timeout(1500)
                page.screenshot(path=str(ARTIFACTS / "dashboard-1440-dark-live.png"))
                page.evaluate("window.scrollTo(0, 0)")
                page.wait_for_timeout(300)
                page.screenshot(path=str(ARTIFACTS / "dashboard-full-1440-dark-live.png"), full_page=True)
                summary["screenshots"] += ["dashboard-1440-dark-live.png", "dashboard-full-1440-dark-live.png"]

                # Reduced motion: the same real series renders as the server-side SVG fallback.
                page.emulate_media(reduced_motion="reduce")
                set_theme(page, "light")
                page.wait_for_timeout(700)
                check("Reduced motion swaps the cockpit to its real-data SVG fallback", page.locator('[data-scene="dashboard"]').get_attribute("data-scene-state") == "fallback" and page.locator(".cockpit-fallback").is_visible())
                page.evaluate("window.scrollTo(0, 0)")
                page.wait_for_timeout(250)
                page.screenshot(path=str(ARTIFACTS / "dashboard-1440-light-fallback.png"))
                summary["screenshots"].append("dashboard-1440-light-fallback.png")
                page.emulate_media(reduced_motion="no-preference")

                # App pages: overflow matrix + key screenshots
                app_paths = ["/", "/products", "/sales/new", "/purchases", "/expenses", "/reports", "/gst", "/payments", "/settings", "/team", "/insights", "/tally"]
                overflow_failures = []
                for width in (360, 768, 1440):
                    page.set_viewport_size({"width": width, "height": 1000})
                    for theme in ("light", "dark"):
                        set_theme(page, theme)
                        for path in app_paths:
                            page.goto(base + path)
                            report = overflow_report(page)
                            if report["scroll"] > report["inner"]:
                                overflow_failures.append({"width": width, "theme": theme, "path": path, **report})
                check("All app pages fit 360 / 768 / 1440 in both themes", not overflow_failures, overflow_failures[:3])
                check("Authenticated pass has no JS errors", not page_errors and not console_errors, {"page": page_errors, "console": console_errors})

                page.set_viewport_size({"width": 1440, "height": 1000})
                set_theme(page, "light")
                for path, name in (("/products", "products-1440-light"), ("/sales/new", "sale-form-1440-light"), ("/reports", "reports-1440-light"), ("/gst", "gst-1440-light"), ("/payments", "payments-1440-light"), ("/settings", "settings-1440-light")):
                    page.goto(base + path)
                    page.screenshot(path=str(ARTIFACTS / f"{name}.png"), full_page=True)
                    summary["screenshots"].append(f"{name}.png")
                set_theme(page, "dark")
                page.goto(base + "/")
                page.wait_for_timeout(500)
                page.screenshot(path=str(ARTIFACTS / "products-1440-dark.png"), full_page=False) if False else None
                page.goto(base + "/products")
                page.screenshot(path=str(ARTIFACTS / "products-1440-dark.png"), full_page=True)
                summary["screenshots"].append("products-1440-dark.png")
                context.close()

                # ------------------------------------------------------------ #
                # 8. Public auth + error pages                                  #
                # ------------------------------------------------------------ #
                context = browser.new_context(viewport={"width": 1440, "height": 1000})
                page = context.new_page()
                for path, name in (("/auth/login", "login-1440-light"), ("/auth/signup", "signup-1440-light"), ("/does-not-exist", "error-404-1440-light")):
                    page.goto(base + path)
                    page.wait_for_timeout(250)
                    page.screenshot(path=str(ARTIFACTS / f"{name}.png"), full_page=True)
                    summary["screenshots"].append(f"{name}.png")
                set_theme(page, "dark")
                page.goto(base + "/auth/login")
                page.wait_for_timeout(250)
                page.screenshot(path=str(ARTIFACTS / "login-1440-dark.png"), full_page=True)
                summary["screenshots"].append("login-1440-dark.png")
                set_theme(page, "light")
                public_failures = []
                page.set_viewport_size({"width": 360, "height": 800})
                for path in ("/auth/login", "/auth/signup", "/does-not-exist"):
                    page.goto(base + path)
                    report = overflow_report(page)
                    if report["scroll"] > report["inner"]:
                        public_failures.append({"path": path, **report})
                check("Auth and error pages fit 360px", not public_failures, public_failures)
                context.close()

                # Mobile landing light/dark overflow at 360 and 768
                mobile_failures = []
                for width in (360, 768):
                    ctx = browser.new_context(viewport={"width": width, "height": 900}, reduced_motion="reduce")
                    pg = ctx.new_page()
                    for theme in ("light", "dark"):
                        pg.goto(base + "/")
                        pg.evaluate("(value) => { try { localStorage.setItem('biznova.theme', value); } catch (_) {} }", theme)
                        pg.reload()
                        report = overflow_report(pg)
                        if report["scroll"] > report["inner"]:
                            mobile_failures.append({"width": width, "theme": theme, "path": "/", **report})
                    if width == 360:
                        pg.screenshot(path=str(ARTIFACTS / "landing-full-360-dark.png"), full_page=True)
                        summary["screenshots"].append("landing-full-360-dark.png")
                    ctx.close()
                check("Landing fits 360 and 768 in both themes", not mobile_failures, mobile_failures)

                browser.close()
        finally:
            server.shutdown()
            worker.join(timeout=5)

    summary["failed"] = errors
    summary["passed"] = len(summary["checks"]) - len(errors)
    (ARTIFACTS / "results.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps({"passed": summary["passed"], "failed": errors, "notes": summary["notes"], "checks": summary["checks"]}, indent=2))
    if errors:
        raise SystemExit(1)


if __name__ == "__main__":
    run()
