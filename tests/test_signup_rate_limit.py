"""Signup throttling, Render/Cloudflare client-IP handling, and production config tests."""
import time

import pytest
from flask import request
from sqlalchemy import select

from app import create_app
from app.extensions import db
from app.models import BusinessSettings, LoginAttempt, User
from app.security import client_ip, reset_rate_limits

PASSWORD = "Test-only-Owner42!"


def _payload(username="newuser", business="New Biz"):
    return {
        "business_name": business,
        "display_name": "Owner Name",
        "username": username,
        "state_code": "27",
        "password": PASSWORD,
        "confirm_password": PASSWORD,
    }


def _bad_payload(username="newuser"):
    data = _payload(username)
    data["password"] = "short"
    data["confirm_password"] = "short"
    return data


def _headers(ip, edge="172.64.10.20"):
    return {
        "CF-Connecting-IP": ip,
        "X-Forwarded-For": f"{ip}, {edge}",
        "X-Forwarded-Proto": "https",
    }


@pytest.fixture
def signup_app(app_factory):
    def factory(**overrides):
        config = {
            "CLIENT_IP_HEADER": "CF-Connecting-IP",
            "PROXY_FIX_HOPS": 1,
            "SIGNUP_MAX_ATTEMPTS": 2,
            "SIGNUP_WINDOW_SECONDS": 60,
        }
        config.update(overrides)
        return app_factory(**config)
    return factory


def test_signup_throttling_uses_real_client_ip_not_shared_proxy_hop(signup_app):
    app = signup_app()
    client = app.test_client()
    edge = {"REMOTE_ADDR": "10.0.0.5"}  # Render internal proxy peer
    shared_edge = "172.64.10.20"

    for _ in range(2):
        blocked = client.post(
            "/auth/signup", data=_bad_payload("blockeduser"),
            headers=_headers("203.0.113.10", shared_edge), environ_base=edge,
        )
        assert blocked.status_code == 422

    denied = client.post(
        "/auth/signup", data=_bad_payload("blockeduser"),
        headers=_headers("203.0.113.10", shared_edge), environ_base=edge,
    )
    assert denied.status_code == 429
    assert denied.headers["Retry-After"].isdigit()
    assert 1 <= int(denied.headers["Retry-After"]) <= 60
    body = denied.get_data(as_text=True)
    assert "Too many signup attempts." in body
    assert "Please try again in 1 minute." in body

    # A different visitor behind the same Cloudflare/Render edge is not blocked.
    other = client.post(
        "/auth/signup", data=_payload("otheruser", "Other Biz"),
        headers=_headers("203.0.113.11", shared_edge), environ_base=edge,
    )
    assert other.status_code == 303
    with app.app_context():
        assert db.session.scalar(select(User).where(User.username == "otheruser")) is not None
        throttled_key = db.session.scalars(
            select(LoginAttempt).where(LoginAttempt.bucket_key == "signup:203.0.113.10")
        ).all()
        assert len(throttled_key) == 2
        assert db.session.scalar(
            select(LoginAttempt).where(LoginAttempt.bucket_key == "signup:203.0.113.11")
        ) is not None


def test_signup_blocked_client_can_register_after_cooldown(signup_app):
    app = signup_app(SIGNUP_MAX_ATTEMPTS=2, SIGNUP_WINDOW_SECONDS=1)
    client = app.test_client()
    headers = _headers("203.0.113.20")

    for _ in range(2):
        assert client.post("/auth/signup", data=_bad_payload(), headers=headers).status_code == 422

    denied = client.post("/auth/signup", data=_payload("aftercooldown"), headers=headers)
    assert denied.status_code == 429
    assert denied.headers["Retry-After"] == "1"
    assert "Please try again in 1 second." in denied.get_data(as_text=True)

    time.sleep(1.1)
    allowed = client.post("/auth/signup", data=_payload("aftercooldown"), headers=headers)
    assert allowed.status_code == 303
    with app.app_context():
        assert db.session.scalar(select(User).where(User.username == "aftercooldown")) is not None


def test_successful_signups_consume_limit_and_do_not_reset_bucket(signup_app):
    app = signup_app(SIGNUP_MAX_ATTEMPTS=2, SIGNUP_WINDOW_SECONDS=600)
    client = app.test_client()
    headers = _headers("203.0.113.30")

    assert client.post(
        "/auth/signup", data=_payload("firstuser", "First Biz"), headers=headers,
    ).status_code == 303
    assert client.post("/auth/logout").status_code == 303
    assert client.post(
        "/auth/signup", data=_payload("seconduser", "Second Biz"), headers=headers,
    ).status_code == 303
    assert client.post("/auth/logout").status_code == 303

    denied = client.post(
        "/auth/signup", data=_payload("thirduser", "Third Biz"), headers=headers,
    )
    assert denied.status_code == 429
    assert denied.headers["Retry-After"].isdigit()
    assert 1 <= int(denied.headers["Retry-After"]) <= 600
    assert "Please try again in 10 minutes." in denied.get_data(as_text=True)
    with app.app_context():
        usernames = set(db.session.scalars(select(User.username)).all())
        assert {"firstuser", "seconduser"} <= usernames
        assert "thirduser" not in usernames


def test_client_ip_header_is_only_trusted_behind_configured_proxy_or_loopback(app_factory):
    direct = app_factory(CLIENT_IP_HEADER="CF-Connecting-IP", PROXY_FIX_HOPS=0)
    with direct.test_request_context(
        "/", environ_base={"REMOTE_ADDR": "198.51.100.77"},
        headers={"CF-Connecting-IP": "203.0.113.99"},
    ):
        assert client_ip() == "198.51.100.77"
    with direct.test_request_context(
        "/", environ_base={"REMOTE_ADDR": "127.0.0.1"},
        headers={"CF-Connecting-IP": "203.0.113.99"},
    ):
        assert client_ip() == "203.0.113.99"
    with direct.test_request_context(
        "/", environ_base={"REMOTE_ADDR": "127.0.0.1"}, headers={"CF-Connecting-IP": "not-an-ip"},
    ):
        assert client_ip() == "127.0.0.1"

    proxied = app_factory(CLIENT_IP_HEADER="CF-Connecting-IP", PROXY_FIX_HOPS=1)
    with proxied.test_request_context(
        "/", environ_base={"REMOTE_ADDR": "10.0.0.7"},
        headers={"CF-Connecting-IP": "203.0.113.99", "X-Forwarded-For": "203.0.113.99, 172.64.1.5"},
    ):
        assert client_ip() == "203.0.113.99"


def test_production_config_https_scheme_signup_limits_and_retry_after(tmp_path):
    app = create_app("production", {
        "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'prod.sqlite'}",
        "SECRET_KEY": "test-only-production-secret",
        "WTF_CSRF_ENABLED": False,
        "CLIENT_IP_HEADER": "CF-Connecting-IP",
        "PROXY_FIX_HOPS": 1,
        "SIGNUP_MAX_ATTEMPTS": 1,
        "SIGNUP_WINDOW_SECONDS": 60,
        "RATE_LIMIT_BACKEND": "db",
    })
    with app.app_context():
        db.create_all()
        db.session.add(BusinessSettings(id=1, business_name="Prod Test"))
        db.session.commit()
        reset_rate_limits()
    try:
        assert app.config["SESSION_COOKIE_SECURE"] is True
        # Even if the proxy chain exposes an internal HTTP hop, secure-cookie
        # production mode must present HTTPS to Flask (url_root, HSTS, links).
        with app.test_request_context("/", headers={"X-Forwarded-Proto": "http"}):
            app.preprocess_request()
            assert request.is_secure
            assert request.url_root.startswith("https://")

        client = app.test_client()
        base = "https://biznova.test"
        login_page = client.get("/auth/login", base_url=base)
        assert login_page.status_code == 200
        assert login_page.headers["Strict-Transport-Security"] == "max-age=31536000"
        assert "Secure" in login_page.headers.get("Set-Cookie", "")

        headers = {
            "CF-Connecting-IP": "203.0.113.50",
            "X-Forwarded-For": "203.0.113.50, 172.64.0.9",
        }
        first = client.post(
            "/auth/signup", base_url=base, data=_bad_payload("produser"), headers=headers,
        )
        assert first.status_code == 422
        denied = client.post(
            "/auth/signup", base_url=base, data=_bad_payload("produser"), headers=headers,
        )
        assert denied.status_code == 429
        assert denied.headers["Retry-After"].isdigit()
        assert 1 <= int(denied.headers["Retry-After"]) <= 60
        assert "Please try again in 1 minute." in denied.get_data(as_text=True)
    finally:
        with app.app_context():
            db.session.remove()
            db.engine.dispose()
