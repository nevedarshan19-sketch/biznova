#!/usr/bin/env python3
"""CI-only migration safety validation on disposable SQLite databases.

This script NEVER connects to production/Neon and never reads ``DATABASE_URL``.
It fails if:

* Alembic has zero or multiple heads;
* a fresh SQLite database cannot be upgraded to the single head;
* upgrading from the documented previous production revision to the head drops
  any existing table or column (forward upgrades must stay non-destructive for
  existing BizNova data);
* expected core/AI/Commercial tables are missing after upgrade.

No downgrade is executed here and no destructive reset is performed.
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

# Isolate completely from any operator/CI database environment before importing app code.
os.environ["BIZNOVA_ENV"] = "testing"
os.environ["DEMO_MODE"] = "false"
os.environ.pop("DATABASE_URL", None)
os.environ.setdefault("SECRET_KEY", "migration-validation-only-not-a-production-secret")

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from alembic.script import ScriptDirectory  # noqa: E402
from sqlalchemy import inspect, text  # noqa: E402

from app import create_app  # noqa: E402

# Last production Alembic revision recorded in docs/DEPLOYMENT_RAILWAY_NEON.md before
# the pending Universal AI 3.0 + Commercial 1.0 migrations. Upgrading from this
# revision exercises the real production upgrade path (b2d... -> head).
PREVIOUS_PRODUCTION_REVISION = "b2d717e3d155"

KEY_TABLES = {
    "tenants",
    "users",
    "business_settings",
    "products",
    "sales",
    "purchases",
    "expenses",
    "payments",
    "user_assistant_preferences",
    "billing_orders",
    "platform_admins",
    "tenant_notifications",
}
NEW_TABLES_EXPECTED_AFTER_UPGRADE = {
    "shop_media",
    "user_assistant_preferences",
    "assistant_conversations",
    "assistant_messages",
    "ai_usage_logs",
    "voice_identities",
    "voice_challenges",
    "billing_orders",
    "billing_webhook_events",
    "tenant_notifications",
    "platform_admins",
    "platform_settings",
    "plans",
}


def alembic_config() -> Config:
    cfg = Config(str(ROOT / "migrations" / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    return cfg


def make_app(db_path: Path, temp_root: Path):
    resolved = db_path.resolve()
    if temp_root.resolve() not in resolved.parents:
        raise RuntimeError("Refusing to run migration validation outside the disposable temp directory.")
    app = create_app("testing", {
        "SQLALCHEMY_DATABASE_URI": f"sqlite:///{resolved}",
        "WTF_CSRF_ENABLED": False,
        "TESTING": True,
        "DEMO_MODE": False,
    })
    if not app.config["SQLALCHEMY_DATABASE_URI"].startswith("sqlite:///"):
        raise RuntimeError("Migration validation must use disposable SQLite only.")
    return app


def current_revision(engine) -> str:
    with engine.connect() as conn:
        return conn.execute(text("select version_num from alembic_version")).scalar_one()


def dispose_app(app) -> None:
    from app.extensions import db

    with app.app_context():
        db.session.remove()
        db.engine.dispose()


def main() -> int:
    cfg = alembic_config()
    script = ScriptDirectory.from_config(cfg)
    heads = script.get_heads()
    print(f"[migrations] heads: {heads}")
    if len(heads) != 1:
        print(f"ERROR: expected exactly one Alembic head, found {len(heads)}: {heads}", file=sys.stderr)
        return 1
    head = heads[0]
    revisions = {rev.revision for rev in script.walk_revisions()}
    if PREVIOUS_PRODUCTION_REVISION not in revisions:
        print(
            f"ERROR: previous production revision {PREVIOUS_PRODUCTION_REVISION} is missing from the migration chain.",
            file=sys.stderr,
        )
        return 1

    with tempfile.TemporaryDirectory(prefix="biznova-migrations-") as tmp:
        temp_root = Path(tmp)

        # 1) Fresh database: full chain upgrade from empty -> head.
        fresh_app = make_app(temp_root / "fresh.sqlite", temp_root)
        try:
            with fresh_app.app_context():
                command.upgrade(cfg, "head")
                engine = fresh_app.extensions["migrate"].db.engine
                if engine.dialect.name != "sqlite":
                    raise RuntimeError("Expected disposable SQLite dialect.")
                version = current_revision(engine)
                if version != head:
                    raise RuntimeError(f"Fresh upgrade ended at {version}, expected {head}.")
                tables = set(inspect(engine).get_table_names())
                missing = sorted(KEY_TABLES - tables)
                if missing:
                    raise RuntimeError(f"Fresh upgrade is missing expected tables: {missing}")
                print(f"[OK] fresh SQLite upgrade -> {head} ({len(tables)} tables)")
        finally:
            dispose_app(fresh_app)

        # 2) Upgrade from the previous production revision -> head and prove
        #    existing tables/columns are preserved (additive/non-destructive).
        upgrade_app = make_app(temp_root / "upgrade.sqlite", temp_root)
        try:
            with upgrade_app.app_context():
                command.upgrade(cfg, PREVIOUS_PRODUCTION_REVISION)
                engine = upgrade_app.extensions["migrate"].db.engine
                before_inspector = inspect(engine)
                before_tables = set(before_inspector.get_table_names())
                before_columns = {
                    table: {col["name"] for col in before_inspector.get_columns(table)}
                    for table in before_tables
                }
                if current_revision(engine) != PREVIOUS_PRODUCTION_REVISION:
                    raise RuntimeError("Could not prepare previous production revision for upgrade test.")

                command.upgrade(cfg, "head")
                if current_revision(engine) != head:
                    raise RuntimeError(f"Upgrade from {PREVIOUS_PRODUCTION_REVISION} did not reach {head}.")
                after_inspector = inspect(engine)
                after_tables = set(after_inspector.get_table_names())
                after_columns = {
                    table: {col["name"] for col in after_inspector.get_columns(table)}
                    for table in after_tables
                }

                removed_tables = sorted(before_tables - after_tables)
                removed_columns = {
                    table: sorted(cols - after_columns.get(table, set()))
                    for table, cols in before_columns.items()
                    if cols - after_columns.get(table, set())
                }
                if removed_tables or removed_columns:
                    raise RuntimeError(
                        "Forward upgrade from the previous production revision removed existing schema: "
                        f"tables={removed_tables}, columns={removed_columns}"
                    )

                new_tables = after_tables - before_tables
                missing_new = sorted(NEW_TABLES_EXPECTED_AFTER_UPGRADE - after_tables)
                if missing_new:
                    raise RuntimeError(f"Upgrade path is missing expected AI/Commercial tables: {missing_new}")
                print(
                    f"[OK] production-path upgrade {PREVIOUS_PRODUCTION_REVISION} -> {head}; "
                    f"preserved {len(before_tables)} existing tables and all existing columns; "
                    f"added {len(new_tables)} tables"
                )
        finally:
            dispose_app(upgrade_app)

    print("[OK] migration validation passed on disposable SQLite (no production database touched)")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:  # clear CI error, no secret values involved
        print(f"ERROR: migration validation failed: {exc}", file=sys.stderr)
        raise SystemExit(1)
