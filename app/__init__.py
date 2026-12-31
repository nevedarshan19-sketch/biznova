import json
import logging
import sqlite3
import time
from pathlib import Path

from flask import Flask, current_app, g, render_template, request
from flask_wtf.csrf import CSRFError
from sqlalchemy import event, select
from sqlalchemy.exc import OperationalError
from werkzeug.exceptions import HTTPException
from werkzeug.middleware.proxy_fix import ProxyFix

from app.config import engine_options, get_config
from app.extensions import csrf, db, migrate


def create_app(config_name=None, test_config=None):
    app = Flask(__name__, instance_relative_config=True)
    app.config.from_object(get_config(config_name))
    if test_config:
        app.config.update(test_config)
    if not app.config["SECRET_KEY"] or app.config["SECRET_KEY"].startswith("replace-with"):
        raise RuntimeError("Generate and set SECRET_KEY in .env before starting BizNova. See README.md.")
    uri = app.config["SQLALCHEMY_DATABASE_URI"]
    if not (uri.startswith("sqlite:") or uri.startswith("postgresql")):
        raise RuntimeError("BizNova supports SQLite (local) and PostgreSQL (production) databases only.")
    if uri.startswith("sqlite:"):
        Path(app.instance_path).mkdir(parents=True, exist_ok=True)
    app.config["SQLALCHEMY_ENGINE_OPTIONS"] = engine_options(uri)
    if app.config["PROXY_FIX_HOPS"]:
        hops = app.config["PROXY_FIX_HOPS"]
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=hops, x_proto=hops)
    if app.config.get("SESSION_COOKIE_SECURE"):
        @app.before_request
        def force_https_scheme():
            # HTTPS-only deployments (Render behind Cloudflare) may expose an
            # internal HTTP hop through X-Forwarded-Proto. Secure-cookie mode
            # only serves HTTPS, so canonicalize the scheme for url_root, HSTS
            # and external links such as the Razorpay webhook URL.
            request.environ["wsgi.url_scheme"] = "https"
            request.scheme = "https"
    db.init_app(app)
    migrate.init_app(app, db, render_as_batch=uri.startswith("sqlite:"))
    csrf.init_app(app)

    with app.app_context():
        if uri.startswith("sqlite:"):
            @event.listens_for(db.engine, "connect")
            def configure_sqlite(connection, _):
                if isinstance(connection, sqlite3.Connection):
                    cursor = connection.cursor()
                    cursor.execute("PRAGMA foreign_keys=ON")
                    cursor.execute(f"PRAGMA busy_timeout={int(app.config['SQLITE_BUSY_TIMEOUT_MS'])}")
                    cursor.close()


    from app.models import BusinessSettings
    from app.security import load_user
    from app.services.clock import business_today, utc_to_local
    from app.services.errors import ServiceError
    from app.services.money import format_money, money_input
    from app.services.reports import PERIOD_OPTIONS
    from app.services import tenancy, gst
    from app.services.permissions import has_permission
    from app.models import ROLE_LABELS
    from app.models import Branch
    from app.blueprints.auth import bp as auth_bp
    from app.blueprints.dashboard import bp as dashboard_bp
    from app.blueprints.products import bp as products_bp
    from app.blueprints.transactions import sales_bp, purchases_bp
    from app.blueprints.expenses import bp as expenses_bp
    from app.blueprints.reports import bp as reports_bp
    from app.blueprints.settings import bp as settings_bp
    from app.blueprints.workspace import bp as workspace_bp
    from app.blueprints.payments import bp as payments_bp, webhooks_bp
    from app.blueprints.returns import bp as returns_bp
    from app.blueprints.gst import bp as gst_bp
    from app.blueprints.tally import bp as tally_bp
    from app.blueprints.insights import bp as insights_bp
    from app.blueprints.shop import bp as shop_bp
    from app.blueprints.assistant import bp as assistant_bp
    from app.blueprints.billing import bp as billing_bp
    from app.blueprints.platform import bp as platform_bp
    from app.blueprints.guards import locked_response
    for bp in (auth_bp, dashboard_bp, products_bp, sales_bp, purchases_bp, expenses_bp,
               reports_bp, settings_bp, workspace_bp, payments_bp, webhooks_bp,
               returns_bp, gst_bp, tally_bp, insights_bp, shop_bp, assistant_bp,
               billing_bp, platform_bp):
        app.register_blueprint(bp)

    @app.before_request
    def prepare_request():
        from uuid import uuid4
        g.started = time.monotonic()
        g.request_id = uuid4().hex[:12]
        if request.endpoint not in (
            "static", "products.upload_image", "shop.upload_media",
            "assistant.stt_transcribe", "assistant.voice_enroll", "assistant.voice_verify",
        ) and request.content_length and request.content_length > 1024 * 1024:
            from werkzeug.exceptions import RequestEntityTooLarge
            raise RequestEntityTooLarge()
        if request.endpoint in ("static", "healthz", "readyz"):
            # Static assets and liveness/readiness probes never need a session lookup.
            return
        load_user()
        g.business = BusinessSettings.get()
        g.branch = None
        g.business_type = "general"
        if getattr(g, "user", None):
            g.branch = db.session.get(Branch, tenancy.current_branch_id())
            if g.branch is None or g.branch.tenant_id != g.user.tenant_id:
                g.branch = tenancy.default_branch(g.user.tenant_id)
            from app.models import Tenant
            from app.services import commercial
            tenant = db.session.get(Tenant, g.user.tenant_id)
            if tenant is not None:
                g.business_type = tenant.business_type or "general"
                try:
                    if commercial.sync_trial_notifications(tenant):
                        db.session.commit()
                except Exception:
                    db.session.rollback()

    @app.teardown_request
    def reset_request_tenancy(_exc):
        # Never let a request's tenant/branch context leak to the next request or caller on this thread.
        tenancy.set_context(1, 1)

    @app.context_processor
    def common_context():
        business = getattr(g, "business", None) or BusinessSettings(
            business_name="BizNova", currency="INR", timezone="Asia/Kolkata", theme="light",
            state_code="27", invoice_prefix="INV",
        )
        user = getattr(g, "user", None)
        branches = []
        shop_logo = None
        from app.services import business_types, commercial
        biz_type = "general"
        entitlement = None
        notifications = []
        unread_notifications = 0
        try:
            plans = commercial.list_plans()
        except Exception:
            db.session.rollback()
            plans = commercial.default_plans()
        try:
            trial_days = commercial.get_trial_days()
        except Exception:
            db.session.rollback()
            trial_days = 60
        if user:
            biz_type = getattr(g, "business_type", None) or "general"
            branches = db.session.scalars(
                select(Branch).where(Branch.tenant_id == user.tenant_id, Branch.is_active.is_(True))
                .order_by(Branch.is_default.desc(), Branch.name)
            ).all()
            if request.endpoint not in ("static", "healthz", "readyz"):
                from app.models import ShopMedia
                shop_logo = db.session.scalar(
                    select(ShopMedia).where(
                        ShopMedia.tenant_id == user.tenant_id, ShopMedia.kind == "logo"
                    ).order_by(ShopMedia.id.desc())
                )
            try:
                entitlement = commercial.effective_entitlements(user.tenant_id)
                notifications = commercial.notifications_for(user.tenant_id, limit=6)
                unread_notifications = commercial.unread_notification_count(user.tenant_id)
            except Exception:
                db.session.rollback()
        biz_info = business_types.get(biz_type)
        biz_modules = {name: (name in biz_info["modules"]) for name in business_types.ALL_MODULES}
        return {
            "business": business, "current_user": user,
            "current_branch": getattr(g, "branch", None),
            "branches": branches, "role_labels": ROLE_LABELS,
            "shop_logo": shop_logo,
            "can": lambda permission: has_permission(permission, user),
            "today": business_today(business.timezone), "demo_mode": app.config["DEMO_MODE"],
            "errors": {}, "form": {},
            "period_options": PERIOD_OPTIONS, "gst_state_codes": gst.STATE_CODES,
            "plans": plans, "trial_days": trial_days,
            "business_type_choices": business_types.choices(),
            "entitlement": entitlement, "biz_type": biz_type, "biz_info": biz_info,
            "biz_terms": biz_info["terms"], "biz_modules": biz_modules,
            "feature_enabled": lambda feature: bool(entitlement and feature in entitlement.features),
            "feature_labels": commercial.FEATURE_LABELS,
            "notifications": notifications, "unread_notifications": unread_notifications,
        }


    @app.get("/healthz")
    def healthz():
        from flask import jsonify
        from sqlalchemy import text as sql_text
        try:
            db.session.execute(sql_text("SELECT 1"))
            return jsonify({"status": "ok", "database": "ok"}), 200
        except Exception:
            db.session.rollback()
            app.logger.error(json.dumps({"event": "health_failed"}))
            return jsonify({"status": "degraded", "database": "unavailable"}), 503

    @app.get("/readyz")
    def readyz():
        return healthz()

    @app.template_filter("money")
    def money(value):
        return format_money(value, getattr(getattr(g, "business", None), "currency", "INR"))

    app.add_template_filter(money_input, "money_input")

    @app.template_filter("localtime")
    def localtime(value):
        local = utc_to_local(value, getattr(getattr(g, "business", None), "timezone", "Asia/Kolkata"))
        return local.strftime("%d %b %Y, %H:%M") if local else "—"

    def error_page(code, title, message, retryable=False):
        return render_template("error.html", code=code, title=title, message=message, retryable=retryable), code

    @app.errorhandler(ServiceError)
    def service_error(error):
        db.session.rollback()
        return error_page(error.status_code, "Unable to complete request", error.message)

    @app.errorhandler(CSRFError)
    def csrf_error(error):
        return error_page(400, "Security token expired", "Reload the form before submitting. Your request was not saved.")

    @app.errorhandler(OperationalError)
    def database_error(error):
        db.session.rollback()
        app.logger.error(json.dumps({"event": "database_unavailable", "path": request.path}))
        response, status = error_page(503, "Database temporarily unavailable", "Please retry shortly. If you submitted a sale or purchase, retry the same form to prevent duplicates.", True)
        return response, status, {"Retry-After": "3"}

    @app.errorhandler(HTTPException)
    def http_error(error):
        return error_page(error.code, error.name, error.description)

    @app.errorhandler(Exception)
    def unexpected_error(error):
        db.session.rollback()
        app.logger.error(json.dumps({"event": "request_failed", "path": request.path, "type": type(error).__name__}))
        return error_page(500, "Something went wrong", "We could not confirm completion. Keep the form and retry with the same request key.", True)

    @app.after_request
    def secure_response(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "same-origin"
        # Microphone is allowed for this origin only so the in-app voice assistant
        # can request speech input; camera and geolocation stay disabled.
        response.headers["Permissions-Policy"] = "camera=(), microphone=(self), geolocation=()"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self'; "
            "img-src 'self' data:; media-src 'self' blob:; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'; object-src 'none'"
        )
        if request.is_secure or current_app.config.get("SESSION_COOKIE_SECURE"):
            # HTTPS-only deployments (Render/Cloudflare) may not expose the
            # original scheme to the app, so tie HSTS to secure-cookie mode.
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
        if request.endpoint != "static":
            response.headers["Cache-Control"] = "no-store"
        elif response.status_code == 200:
            # Static assets are public and version-free: cache briefly with ETag
            # revalidation so repeat navigations avoid redundant downloads.
            response.headers["Cache-Control"] = "public, max-age=3600"
            if (
                "Content-Encoding" not in response.headers
                and "Content-Range" not in response.headers
                and response.mimetype in {"text/css", "text/javascript", "application/javascript", "image/svg+xml"}
                and "gzip" in (request.headers.get("Accept-Encoding") or "").lower()
            ):
                # Only compress public static assets (never dynamic HTML/JSON
                # containing CSRF tokens or tenant data, avoiding BREACH).
                raw_len = response.content_length
                if raw_len is None or (1024 <= raw_len <= 2 * 1024 * 1024):
                    import gzip
                    response.direct_passthrough = False
                    body = response.get_data()
                    if 1024 <= len(body) <= 2 * 1024 * 1024:
                        compressed = gzip.compress(body, compresslevel=5)
                        if len(compressed) < len(body):
                            response.set_data(compressed)
                            response.headers["Content-Encoding"] = "gzip"
                            response.headers["Content-Length"] = str(len(compressed))
                            vary = response.headers.get("Vary")
                            if vary and "accept-encoding" not in vary.lower():
                                response.headers["Vary"] = f"{vary}, Accept-Encoding"
                            elif not vary:
                                response.headers["Vary"] = "Accept-Encoding"
        from uuid import uuid4
        duration_ms = round((time.monotonic() - getattr(g, "started", time.monotonic())) * 1000, 2)
        response.headers["X-Request-Id"] = getattr(g, "request_id", None) or uuid4().hex[:12]
        app.logger.info(json.dumps({
            "event": "request", "request_id": response.headers["X-Request-Id"],
            "method": request.method, "path": request.path,
            "status": response.status_code, "duration_ms": duration_ms,
        }))
        return response

    from app.cli import register_cli
    register_cli(app)
    app.logger.setLevel(logging.INFO)
    if app.logger.handlers:
        # Avoid duplicate log lines when both Flask's handler and root logger emit.
        app.logger.propagate = False
    return app
