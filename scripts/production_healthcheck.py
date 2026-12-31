#!/usr/bin/env python3
"""Read-only production health checks for BizNova.

SAFETY CONTRACT
* GET requests only. No POST/PUT/PATCH/DELETE requests are ever made.
* No login, no cookies, no credentials are sent or stored.
* Never creates, edits, deletes or marks paid any customer/business record.
* Never touches the database directly; all checks go through the public HTTP app.
* Redirects are not followed so authentication/tenant guards can be inspected.

Usage:
    python scripts/production_healthcheck.py --base-url https://biznova-production.up.railway.app
    python scripts/production_healthcheck.py --base-url http://127.0.0.1:5001 --allow-http  # local test only
"""
from __future__ import annotations

import argparse
import json
import os
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

DEFAULT_BASE_URL = "https://biznova-production.up.railway.app"
MAX_BODY_BYTES = 512 * 1024
USER_AGENT = "BizNova-CI-Healthcheck/1.0"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Return 3xx responses as-is instead of following them."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        return None


@dataclass
class Response:
    status: int | None
    headers: dict[str, str]
    body: str
    error: str | None = None


def _lower_headers(headers) -> dict[str, str]:
    result: dict[str, str] = {}
    if headers is None:
        return result
    for key, value in headers.items():
        result[key.lower()] = value
    return result


def ssl_context() -> ssl.SSLContext:
    """Verified TLS context, with an OS CA-bundle fallback for custom Python builds.

    Standard certificate verification and hostname checking stay enabled. Some
    locally built Pythons ship without OpenSSL's default CA file; on Linux CI
    runners the default store is already populated and used as-is.
    """
    context = ssl.create_default_context()
    try:
        if context.cert_store_stats().get("x509", 0) > 0:
            return context
    except (AttributeError, ValueError):
        pass
    for candidate in (
        "/etc/ssl/cert.pem",
        "/etc/ssl/certs/ca-certificates.crt",
        "/etc/pki/tls/certs/ca-bundle.crt",
    ):
        if os.path.isfile(candidate):
            try:
                context.load_verify_locations(cafile=candidate)
                return context
            except (ssl.SSLError, OSError):
                continue
    return context


def fetch(url: str, *, timeout: float = 15, retries: int = 2, extra_headers: dict[str, str] | None = None) -> Response:
    """HTTP GET with no redirects. Retries transient network/5xx failures only."""
    opener = urllib.request.build_opener(
        NoRedirect(),
        urllib.request.HTTPSHandler(context=ssl_context()),
    )
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/json;q=0.9,*/*;q=0.8",
        "Cache-Control": "no-cache",
    }
    if extra_headers:
        headers.update(extra_headers)
    last_error = "request was not attempted"
    attempts = max(1, retries + 1)
    for attempt in range(attempts):
        request = urllib.request.Request(url, method="GET", headers=headers)
        try:
            with opener.open(request, timeout=timeout) as response:
                body = response.read(MAX_BODY_BYTES).decode("utf-8", "replace")
                result = Response(int(response.status), _lower_headers(response.headers), body)
        except urllib.error.HTTPError as exc:
            try:
                body = exc.read(MAX_BODY_BYTES).decode("utf-8", "replace")
            except Exception:
                body = ""
            result = Response(int(exc.code), _lower_headers(exc.headers), body)
        except (urllib.error.URLError, TimeoutError, OSError, ssl.SSLError) as exc:
            last_error = str(getattr(exc, "reason", exc))
            if attempt + 1 < attempts:
                time.sleep(2)
                continue
            return Response(None, {}, "", error=last_error)

        if result.status in {429, 500, 502, 503, 504} and attempt + 1 < attempts:
            time.sleep(2)
            continue
        return result
    return Response(None, {}, "", error=last_error)


def _security_header_problems(response: Response, *, require_hsts: bool) -> list[str]:
    headers = response.headers
    problems: list[str] = []
    csp = headers.get("content-security-policy", "")
    if "script-src 'self';" not in csp or "style-src 'self';" not in csp:
        problems.append("CSP must contain script-src 'self' and style-src 'self'")
    if "'unsafe-inline'" in csp or "'unsafe-eval'" in csp:
        problems.append("CSP must not allow unsafe-inline/unsafe-eval")
    if headers.get("x-content-type-options", "").lower() != "nosniff":
        problems.append("missing X-Content-Type-Options: nosniff")
    if headers.get("x-frame-options", "").upper() != "DENY":
        problems.append("missing X-Frame-Options: DENY")
    if headers.get("referrer-policy", "").lower() != "same-origin":
        problems.append("missing Referrer-Policy: same-origin")
    policy = headers.get("permissions-policy", "")
    if "microphone=(self)" not in policy or "camera=()" not in policy:
        problems.append("Permissions-Policy must keep microphone=(self) and camera=()")
    if "no-store" not in headers.get("cache-control", "").lower():
        problems.append("dynamic responses must be Cache-Control: no-store")
    if require_hsts and "max-age=" not in headers.get("strict-transport-security", "").lower():
        problems.append("missing Strict-Transport-Security")
    return problems


def _json_body(response: Response):
    try:
        data = json.loads(response.body)
    except (TypeError, ValueError):
        return None
    return data if isinstance(data, dict) else None


class HealthChecker:
    def __init__(self, *, base_url: str, timeout: float = 15, retries: int = 2, allow_http: bool = False, basic: bool = False):
        parsed = urllib.parse.urlsplit(base_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError(f"Invalid base URL: {base_url!r}")
        if parsed.scheme == "http" and not allow_http:
            raise ValueError("Refusing plain HTTP for production checks; pass --allow-http only for local testing.")
        if parsed.query or parsed.fragment:
            raise ValueError("Base URL must not include a query string or fragment.")
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.retries = retries
        self.require_hsts = parsed.scheme == "https"
        self.basic = basic
        self.passed = 0
        self.failed = 0

    def _get(self, path: str, extra_headers: dict[str, str] | None = None) -> Response:
        return fetch(f"{self.base_url}{path}", timeout=self.timeout, retries=self.retries, extra_headers=extra_headers)

    def _record(self, ok: bool, name: str, detail: str) -> None:
        if ok:
            self.passed += 1
            print(f"[PASS] {name}: {detail}", flush=True)
        else:
            self.failed += 1
            print(f"[FAIL] {name}: {detail}", flush=True)

    def _run(self, name: str, validator) -> None:
        try:
            ok, detail = validator()
        except Exception as exc:  # never let one check abort the rest
            ok, detail = False, f"check error: {type(exc).__name__}: {exc}"
        self._record(ok, name, detail)

    def _status_validator(self, path: str, *, expected_status: int, markers: tuple[str, ...] = (), json_check=None,
                          content_type: str | None = None, security_headers: bool = False, extra_headers=None,
                          redirect_location: str | None = None):
        def validate():
            response = self._get(path, extra_headers=extra_headers)
            if response.error:
                return False, f"GET {path} failed: {response.error}"
            problems: list[str] = []
            if response.status != expected_status:
                problems.append(f"expected HTTP {expected_status}, got {response.status}")
            if content_type and content_type not in response.headers.get("content-type", "").lower():
                problems.append(f"expected content-type {content_type}, got {response.headers.get('content-type', 'missing')}")
            if redirect_location is not None:
                location = response.headers.get("location", "")
                location_path = location.split("?", 1)[0]
                if not location_path.startswith(redirect_location):
                    problems.append(f"expected redirect to {redirect_location}, got {location_path or 'no Location'}")
            if json_check is not None:
                data = _json_body(response)
                if data is None:
                    problems.append("response is not a JSON object")
                else:
                    problems.extend(json_check(data))
            for marker in markers:
                if marker not in response.body:
                    problems.append(f"missing body marker {marker!r}")
            if security_headers:
                problems.extend(_security_header_problems(response, require_hsts=self.require_hsts))
            if problems:
                return False, f"GET {path} -> HTTP {response.status}: " + "; ".join(problems)
            detail = f"GET {path} -> HTTP {response.status}"
            if redirect_location is not None:
                detail += f" redirect={response.headers.get('location', '').split('?', 1)[0]}"
            elif expected_status == 200 and content_type == "text/html":
                detail += f" ({len(response.body)} bytes, markers present)"
            elif expected_status == 200 and content_type == "application/json":
                detail += f" {response.body.strip()[:160]}"
            return True, detail
        return validate

    def run(self) -> int:
        print(f"BizNova production health check (read-only GET, no cookies/credentials): {self.base_url}", flush=True)
        if self.require_hsts:
            print("Mode: full" if not self.basic else "Mode: basic (liveness)", flush=True)

        def health_validator():
            response = self._get("/healthz")
            if response.error:
                return False, f"GET /healthz failed: {response.error}"
            problems = _security_header_problems(response, require_hsts=self.require_hsts)
            if response.status != 200:
                problems.append(f"expected HTTP 200, got {response.status}")
            data = _json_body(response)
            if data is None:
                problems.append("response is not JSON")
            elif data.get("status") != "ok" or data.get("database") != "ok":
                problems.append(f"unexpected payload {data!r}")
            if problems:
                return False, "; ".join(problems)
            return True, f"HTTP 200 {json.dumps(data, separators=(',', ':'))}"

        def ready_validator():
            response = self._get("/readyz")
            if response.error:
                return False, f"GET /readyz failed: {response.error}"
            problems = _security_header_problems(response, require_hsts=self.require_hsts)
            if response.status != 200:
                problems.append(f"expected HTTP 200, got {response.status}")
            data = _json_body(response)
            if data is None or data.get("status") != "ok" or data.get("database") != "ok":
                problems.append(f"unexpected payload {data!r}")
            if problems:
                return False, "; ".join(problems)
            return True, f"HTTP 200 {json.dumps(data, separators=(',', ':'))}"

        self._run("healthz", health_validator)
        self._run("readyz", ready_validator)
        self._run("homepage", self._status_validator(
            "/", expected_status=200, content_type="text/html", markers=("BizNova",), security_headers=True,
        ))
        self._run("login_page", self._status_validator(
            "/auth/login", expected_status=200, content_type="text/html",
            markers=('action="/auth/login"', 'name="username"', 'name="password"', 'name="csrf_token"'),
            security_headers=True,
        ))
        if self.basic:
            self._print_summary()
            return 0 if self.failed == 0 else 1

        self._run("platform_login_page", self._status_validator(
            "/platform/login", expected_status=200, content_type="text/html",
            markers=('action="/platform/login"', 'name="username"', 'name="password"', 'name="csrf_token"', "Platform"),
            security_headers=True,
        ))

        protected_pages = [
            ("dashboard_guard_reports", "/reports"),
            ("sales_list_guard", "/sales"),
            ("sales_new_guard", "/sales/new"),
            ("purchases_list_guard", "/purchases"),
            ("purchases_new_guard", "/purchases/new"),
            ("expenses_list_guard", "/expenses"),
            ("expenses_new_guard", "/expenses/new"),
            ("cash_ledger_guard", "/payments/cash"),
            ("payments_list_guard", "/payments"),
            ("reports_export_guard", "/reports/export/sales"),
            ("products_guard", "/products"),
            ("gst_guard", "/gst"),
            ("tally_guard", "/tally"),
            ("settings_guard", "/settings"),
            ("assistant_voice_settings_guard", "/assistant/voice-settings"),
            ("billing_guard", "/billing"),
            ("billing_checkout_guard", "/billing/checkout/1"),
        ]
        for name, path in protected_pages:
            self._run(name, self._status_validator(
                path, expected_status=302, redirect_location="/auth/login",
            ))
        self._run("platform_dashboard_guard", self._status_validator(
            "/platform", expected_status=302, redirect_location="/platform/login",
        ))

        # Customer/tenant isolation smoke checks: forged tenant/branch headers must never bypass auth.
        forged = {"X-Tenant-ID": "1", "X-Tenant-Id": "1", "X-Workspace-ID": "1", "X-Branch-ID": "1"}
        self._run("tenant_isolation_sale_id", self._status_validator(
            "/sales/1", expected_status=302, redirect_location="/auth/login",
        ))
        self._run("tenant_isolation_missing_sale", self._status_validator(
            "/sales/999999", expected_status=302, redirect_location="/auth/login",
        ))
        self._run("tenant_isolation_forged_sale", self._status_validator(
            "/sales/1", expected_status=302, redirect_location="/auth/login", extra_headers=forged,
        ))
        self._run("tenant_isolation_forged_reports", self._status_validator(
            "/reports", expected_status=302, redirect_location="/auth/login", extra_headers=forged,
        ))

        # AI voice assistant: API auth guard plus shipped zero-cost browser voice assets.
        def assistant_status_check():
            def json_check(data):
                problems = []
                if data.get("ok") is not False:
                    problems.append("expected ok=false")
                if data.get("code") != "unauthenticated":
                    problems.append(f"expected code=unauthenticated, got {data.get('code')!r}")
                return problems
            return self._status_validator(
                "/assistant/status", expected_status=401, content_type="application/json",
                json_check=json_check, security_headers=True,
            )()

        def assistant_status_forged_check():
            def json_check(data):
                problems = []
                if data.get("ok") is not False:
                    problems.append("expected ok=false")
                if data.get("code") != "unauthenticated":
                    problems.append(f"expected code=unauthenticated, got {data.get('code')!r}")
                return problems
            return self._status_validator(
                "/assistant/status", expected_status=401, content_type="application/json",
                json_check=json_check, extra_headers=forged,
            )()

        self._run("assistant_status_guard", assistant_status_check)
        self._run("assistant_status_forged_tenant_guard", assistant_status_forged_check)
        self._run("assistant_voice_engine_asset", self._status_validator(
            "/static/js/voice-engine.js", expected_status=200, content_type="javascript",
            markers=("BizNovaVoice", "BrowserSpeechSynthesisProvider", "BrowserSpeechRecognitionProvider"),
        ))
        self._run("assistant_voice_panel_asset", self._status_validator(
            "/static/js/assistant.js", expected_status=200, content_type="javascript",
            markers=("speechSynthesis", "SpeechRecognition", "X-CSRFToken"),
        ))
        self._run("assistant_voice_settings_asset", self._status_validator(
            "/static/js/voice-settings.js", expected_status=200, content_type="javascript",
            markers=("speechProvider", "piperAvailable", "voice_provider"),
        ))

        # Payment/subscription routes exist and remain protected; GET on webhook routes is rejected (405)
        # and never invokes a webhook handler.
        self._run("billing_webhook_route_get_only", self._status_validator(
            "/billing/webhooks/razorpay", expected_status=405,
        ))
        self._run("customer_payment_webhook_route_get_only", self._status_validator(
            "/webhooks/razorpay", expected_status=405,
        ))

        self._print_summary()
        return 0 if self.failed == 0 else 1

    def _print_summary(self) -> None:
        print(f"SUMMARY: {self.passed} passed, {self.failed} failed", flush=True)
        if self.failed:
            print("RESULT: FAILED - production health check did not pass. No records were modified.", flush=True)
        else:
            print("RESULT: OK - read-only production checks passed.", flush=True)


def wait_for_health(base_url: str, *, wait_seconds: int, timeout: float, allow_http: bool, interval: float = 5.0) -> bool:
    if wait_seconds <= 0:
        return True
    opener = urllib.request.build_opener(
        NoRedirect(),
        urllib.request.HTTPSHandler(context=ssl_context()),
    )
    deadline = time.monotonic() + wait_seconds
    last_detail = "no response yet"
    attempt = 0
    while True:
        attempt += 1
        request = urllib.request.Request(
            f"{base_url}/healthz", method="GET",
            headers={"User-Agent": USER_AGENT, "Accept": "application/json", "Cache-Control": "no-cache"},
        )
        try:
            with opener.open(request, timeout=timeout) as response:
                body = response.read(8192).decode("utf-8", "replace")
                data = json.loads(body)
                if response.status == 200 and isinstance(data, dict) and data.get("status") == "ok" and data.get("database") == "ok":
                    print(f"[READY] /healthz returned status=ok database=ok (attempt {attempt})", flush=True)
                    return True
                last_detail = f"HTTP {response.status} {body[:160]}"
        except urllib.error.HTTPError as exc:
            last_detail = f"HTTP {exc.code}"
        except (urllib.error.URLError, TimeoutError, OSError, ssl.SSLError, ValueError) as exc:
            last_detail = str(getattr(exc, "reason", exc))
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            print(f"[FAIL] /healthz did not become ready within {wait_seconds}s: {last_detail}", file=sys.stderr, flush=True)
            return False
        print(f"[WAIT] /healthz not ready ({last_detail}); retrying in {min(interval, remaining):.0f}s", flush=True)
        time.sleep(min(interval, remaining))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read-only BizNova production health checks (GET only).")
    parser.add_argument("--base-url", default=os.environ.get("PRODUCTION_URL") or DEFAULT_BASE_URL)
    parser.add_argument("--wait-seconds", type=int, default=0, help="Poll /healthz for up to this many seconds before full checks.")
    parser.add_argument("--timeout", type=float, default=15.0)
    parser.add_argument("--retries", type=int, default=2)
    parser.add_argument("--allow-http", action="store_true", help="Local verification only; production must be https.")
    parser.add_argument("--basic", action="store_true", help="Only healthz/readyz/homepage/login checks (used on failure diagnostics).")
    args = parser.parse_args(argv)

    try:
        checker = HealthChecker(
            base_url=args.base_url, timeout=args.timeout, retries=args.retries,
            allow_http=args.allow_http, basic=args.basic,
        )
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    if not wait_for_health(
        checker.base_url, wait_seconds=max(0, args.wait_seconds), timeout=args.timeout,
        allow_http=args.allow_http,
    ):
        return 1
    return checker.run()


if __name__ == "__main__":
    raise SystemExit(main())
