"""Strict CSP regression tests: no inline scripts, styles, or event handlers in templates."""
import re
from pathlib import Path

TEMPLATES = Path(__file__).resolve().parents[1] / "app" / "templates"


def _strict_csp(response):
    csp = response.headers["Content-Security-Policy"]
    assert "script-src 'self';" in csp
    assert "style-src 'self';" in csp
    assert "unsafe-inline" not in csp
    assert "unsafe-eval" not in csp
    return csp


def test_public_pages_use_strict_csp_and_external_theme_bootstrap(client):
    for path in ("/", "/auth/login", "/auth/signup"):
        response = client.get(path)
        assert response.status_code == 200
        _strict_csp(response)
        body = response.get_data(as_text=True)
        assert 'src="/static/js/theme-init.js"' in body
        assert re.search(r"<script(?![^>]*\bsrc=)[^>]*>", body) is None

    script = client.get("/static/js/theme-init.js")
    assert script.status_code == 200
    assert "biznova.theme" in script.get_data(as_text=True)


def test_authenticated_pages_use_strict_csp(logged_in):
    for path in ("/", "/products", "/sales", "/purchases", "/expenses", "/reports", "/settings"):
        response = logged_in.get(path)
        assert response.status_code == 200
        _strict_csp(response)


def test_templates_do_not_add_inline_scripts_styles_or_event_handlers():
    offenders = []
    for template in sorted(TEMPLATES.rglob("*.html")):
        text = template.read_text(encoding="utf-8")
        if re.search(r"<script(?![^>]*\bsrc=)[^>]*>", text):
            offenders.append(f"{template.name}: inline <script>")
        if re.search(r"\sstyle\s*=", text):
            offenders.append(f"{template.name}: inline style attribute")
        if re.search(r"\son[a-z]+\s*=", text):
            offenders.append(f"{template.name}: inline event handler")
    assert offenders == []


def test_landing_page_reflects_multi_workspace_features(client):
    body = client.get("/").get_data(as_text=True)
    assert "Team-ready" in body
    assert "Single secure workspace" not in body
