#!/usr/bin/env python3
"""CI configuration, security and database-safety checks for BizNova.

Runs with the dev requirements (PyYAML). It does not read secrets or connect
to any database; it validates repository files and GitHub Actions workflows.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
ERRORS: list[str] = []
PASSED: list[str] = []


def ok(message: str) -> None:
    PASSED.append(message)
    print(f"[OK] {message}")


def fail(message: str) -> None:
    ERRORS.append(message)
    print(f"[FAIL] {message}", file=sys.stderr)


def require(condition: bool, message: str) -> bool:
    if condition:
        ok(message)
        return True
    fail(message)
    return False


def load_yaml(path: Path):
    return yaml.load(path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)


def as_list(value) -> list:
    if value is None or value == "":
        return []
    if isinstance(value, list):
        return value
    return [value]


def git_output(*args: str) -> str | None:
    git = shutil.which("git")
    if not git:
        return None
    proc = subprocess.run([git, *args], cwd=ROOT, capture_output=True, text=True)
    if proc.returncode != 0:
        return None
    return proc.stdout


def git_is_ignored(path: str) -> bool | None:
    git = shutil.which("git")
    if not git:
        return None
    proc = subprocess.run([git, "check-ignore", "-q", path], cwd=ROOT)
    return proc.returncode == 0


def check_required_files() -> None:
    required = [
        "requirements.txt", "requirements-dev.txt", "railway.json", ".env.example", ".gitignore",
        "run.py", "app/__init__.py", "app/config.py", "migrations/env.py",
        "scripts/validate_migrations.py", "scripts/ci_config_check.py",
        "scripts/railway_deploy.py", "scripts/production_healthcheck.py",
        ".github/workflows/ci.yml", ".github/workflows/deploy.yml",
        "docs/CICD_DEPLOYMENT.md", "docs/DEPLOYMENT_RAILWAY_NEON.md", "docs/POSTGRES_BACKUP_SECURITY.md",
    ]
    missing = [name for name in required if not (ROOT / name).is_file()]
    require(not missing, f"required project/CI files present ({len(required)} checked)" + (f"; missing: {missing}" if missing else ""))


def check_gitignore_and_secrets() -> None:
    ignore_text = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    patterns = {line.strip() for line in ignore_text if line.strip() and not line.strip().startswith("#")}
    required_patterns = {".venv/", ".env", ".env.*", "!.env.example", "instance/", "artifacts/", "*.sqlite", "*.sqlite3",
                         "*.sqlite-journal", "*.sqlite-wal", "*.sqlite-shm"}
    missing = sorted(required_patterns - patterns)
    require(not missing, ".gitignore protects .env*, local databases, instance/, artifacts/ and .venv" + (f"; missing {missing}" if missing else ""))

    if shutil.which("git") and (ROOT / ".git").exists():
        ignored_required = [
            ".env", ".env.local", ".env.production", "instance/biznova.sqlite", "artifacts/qa/file.png",
            "tests/tmp.sqlite", "tests/tmp.sqlite3", "app/__pycache__/x.pyc", ".venv/bin/python",
        ]
        not_ignored = [path for path in ignored_required if git_is_ignored(path) is not True]
        require(not not_ignored, "git check-ignore confirms secrets/local data paths are ignored" + (f"; not ignored: {not_ignored}" if not_ignored else ""))
        tracked_ok = git_is_ignored(".env.example") is False
        require(tracked_ok, ".env.example is not ignored and remains tracked as the configuration template")

        tracked = git_output("ls-files", "-z")
        if tracked is None:
            fail("unable to list tracked Git files for secret/database check")
        else:
            bad = []
            for rel in tracked.split("\0"):
                if not rel:
                    continue
                name = Path(rel).name
                if name == ".env" or (name.startswith(".env.") and name != ".env.example"):
                    bad.append(rel)
                elif rel.startswith(("instance/", "artifacts/", ".venv/", "__pycache__/")):
                    bad.append(rel)
                elif rel.endswith((".sqlite", ".sqlite3", ".sqlite-journal", ".sqlite-wal", ".sqlite-shm", ".pyc", ".pyo")):
                    bad.append(rel)
            require(not bad, "no .env secrets, SQLite files, artifacts, venv or bytecode are tracked in Git" + (f"; tracked: {bad[:8]}" if bad else ""))
    else:
        fail("Git metadata is unavailable; cannot verify ignored/tracked secret files")


def check_env_example() -> None:
    path = ROOT / ".env.example"
    text = path.read_text(encoding="utf-8")
    keys = set(re.findall(r"(?m)^([A-Z][A-Z0-9_]*)=", text))
    required = {
        "SECRET_KEY", "BIZNOVA_ENV", "DEMO_MODE", "ALLOW_SIGNUP", "DATABASE_URL",
        "SESSION_COOKIE_SECURE", "PROXY_FIX_HOPS", "CLIENT_IP_HEADER",
        "CREDENTIAL_ENCRYPTION_KEY", "UPLOAD_STORAGE", "UPLOAD_DIR",
        "RAZORPAY_KEY_ID", "RAZORPAY_KEY_SECRET", "RAZORPAY_WEBHOOK_SECRET",
        "BILLING_RAZORPAY_KEY_ID", "BILLING_RAZORPAY_KEY_SECRET", "BILLING_RAZORPAY_WEBHOOK_SECRET",
        "AI_ENABLED", "AI_ASSISTANT_ENABLED", "AI_API_KEY",
        "STT_PROVIDER", "TTS_PROVIDER", "PIPER_BINARY", "PIPER_MODEL_DIR", "VOICE_VERIFY_PROVIDER",
    }
    missing = sorted(required - keys)
    require(not missing, ".env.example documents all required core, billing, AI, voice and Piper keys" + (f"; missing {missing}" if missing else ""))
    forbidden = {"STT_API_KEY", "TTS_API_KEY", "TTS_VOICE_MALE_HI", "TTS_VOICE_FEMALE_HI", "TTS_REGION", "TTS_BASE_URL", "STT_BASE_URL"}
    present = sorted(forbidden & keys)
    require(not present, ".env.example contains no legacy paid TTS/STT credential variables" + (f"; found {present}" if present else ""))
    require("replace-with-a-random-secret-generated-locally" in text or "SECRET_KEY=" in text, ".env.example does not contain a real secret key")


def check_railway_config() -> None:
    path = ROOT / "railway.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        fail(f"railway.json is not valid JSON: {exc}")
        return
    ok("railway.json is valid JSON")
    build = data.get("build") or {}
    deploy = data.get("deploy") or {}
    require(build.get("builder") == "RAILPACK", "railway.json uses RAILPACK builder")
    start = str(deploy.get("startCommand") or "")
    require("flask --app run db upgrade" in start, "railway.json startCommand runs forward Alembic migrations (`flask --app run db upgrade`)")
    require("waitress-serve" in start and "run:app" in start, "railway.json startCommand serves the Flask app with Waitress")
    require(deploy.get("healthcheckPath") == "/healthz", "railway.json health check is /healthz")
    timeout = deploy.get("healthcheckTimeout")
    require(isinstance(timeout, int) and 30 <= timeout <= 600, "railway.json healthcheckTimeout is a safe positive value (30-600s)")
    lowered = start.lower()
    forbidden = ["downgrade", "reset-demo", "seed-demo", "dropdb", "drop table", "truncate", "delete from", "db reset", "alembic downgrade"]
    bad = [token for token in forbidden if token in lowered]
    require(not bad, "railway.json startCommand contains no destructive database reset/downgrade commands" + (f"; found {bad}" if bad else ""))


def check_action_pinning(workflow_name: str, doc: dict) -> None:
    jobs = doc.get("jobs") or {}
    for job_name, job in jobs.items():
        if not isinstance(job, dict):
            continue
        for step in job.get("steps") or []:
            if not isinstance(step, dict) or "uses" not in step:
                continue
            uses = str(step["uses"])
            if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+@[0-9a-f]{40}", uses):
                fail(f"{workflow_name} job {job_name} action is not pinned to a full commit SHA: {uses}")
    ok(f"{workflow_name} actions are pinned to full commit SHAs")


def check_permissions(workflow_name: str, doc: dict) -> None:
    permissions = doc.get("permissions")
    valid = permissions == {"contents": "read"} or (
        isinstance(permissions, dict)
        and set(permissions) <= {"contents"}
        and all(str(v).lower() == "read" for v in permissions.values())
    )
    require(valid, f"{workflow_name} declares least-privilege permissions (contents: read only)")


def step_text(job: dict) -> str:
    chunks = []
    for step in job.get("steps") or []:
        if isinstance(step, dict):
            chunks.append(str(step.get("name") or ""))
            chunks.append(str(step.get("run") or ""))
            chunks.append(str(step.get("uses") or ""))
            chunks.append(json.dumps(step.get("env") or {}, sort_keys=True))
            chunks.append(json.dumps(step.get("with") or {}, sort_keys=True))
    return "\n".join(chunks)


def strip_yaml_comments(text: str) -> str:
    # Good enough for these workflows: drop full-line and trailing comments so
    # documentation comments never count as executable workflow content.
    return "\n".join(line.split("#", 1)[0] for line in text.splitlines())


def check_ci_workflow() -> dict:
    path = ROOT / ".github/workflows/ci.yml"
    raw = path.read_text(encoding="utf-8")
    try:
        doc = load_yaml(path)
    except yaml.YAMLError as exc:
        fail(f"ci.yml YAML parse failed: {exc}")
        return {}
    ok("ci.yml is valid YAML")
    triggers = doc.get("on") or {}
    trigger_keys = set(triggers.keys()) if isinstance(triggers, dict) else set()
    require({"push", "pull_request", "workflow_dispatch"} <= trigger_keys, "ci.yml runs on push, pull_request and workflow_dispatch")
    require("pull_request_target" not in trigger_keys, "ci.yml does not use unsafe pull_request_target trigger")
    check_permissions("ci.yml", doc)
    ci_code = strip_yaml_comments(raw)
    ci_jobs_text = "\n".join(
        step_text(job) for job in (doc.get("jobs") or {}).values() if isinstance(job, dict)
    )
    require(
        "secrets." not in ci_code and "RAILWAY_TOKEN" not in ci_code
        and "secrets." not in ci_jobs_text and "RAILWAY_TOKEN" not in ci_jobs_text,
        "ci.yml never references deployment secrets or RAILWAY_TOKEN",
    )
    check_action_pinning("ci.yml", doc)

    jobs = doc.get("jobs") or {}
    require(isinstance(jobs, dict) and len(jobs) >= 1, "ci.yml defines at least one job")
    text = "\n".join(step_text(job) for job in jobs.values() if isinstance(job, dict))
    required_markers = {
        "install dependencies": "requirements-dev.txt",
        "Python compilation check": "compileall",
        "JavaScript syntax check": "node --check",
        "automated tests": "pytest",
        "safe migration validation": "scripts/validate_migrations.py",
        "git diff --check": "git diff --check",
        "required configuration check": "scripts/ci_config_check.py",
    }
    missing = [label for label, marker in required_markers.items() if marker not in text]
    require(not missing, "ci.yml contains dependency install, compile, JS syntax, tests, migration, diff and config checks" + (f"; missing {missing}" if missing else ""))

    checkout_ok = False
    for job in jobs.values():
        if not isinstance(job, dict):
            continue
        for step in job.get("steps") or []:
            if isinstance(step, dict) and str(step.get("uses", "")).startswith("actions/checkout@"):
                with_cfg = step.get("with") or {}
                if str(with_cfg.get("persist-credentials", "")).lower() == "false" and str(with_cfg.get("fetch-depth", "")) == "0":
                    checkout_ok = True
    require(checkout_ok, "ci.yml checkout disables persisted credentials and fetches full history for diff checks")
    return doc


def check_deploy_workflow() -> dict:
    path = ROOT / ".github/workflows/deploy.yml"
    raw = path.read_text(encoding="utf-8")
    try:
        doc = load_yaml(path)
    except yaml.YAMLError as exc:
        fail(f"deploy.yml YAML parse failed: {exc}")
        return {}
    ok("deploy.yml is valid YAML")
    triggers = doc.get("on") or {}
    trigger_keys = set(triggers.keys()) if isinstance(triggers, dict) else set()
    require(trigger_keys == {"workflow_run"}, "deploy.yml is triggered only by workflow_run (never directly on push/pull_request)")
    workflow_run = (triggers.get("workflow_run") or {}) if isinstance(triggers, dict) else {}
    require("CI" in as_list(workflow_run.get("workflows")), "deploy.yml waits for the CI workflow")
    require("completed" in as_list(workflow_run.get("types")), "deploy.yml runs when CI completes")
    require("main" in as_list(workflow_run.get("branches")), "deploy.yml is scoped to the production branch main")
    check_permissions("deploy.yml", doc)

    concurrency = doc.get("concurrency") or {}
    group = str(concurrency.get("group", "")) if isinstance(concurrency, dict) else ""
    cancel = str(concurrency.get("cancel-in-progress", "")).lower() if isinstance(concurrency, dict) else ""
    require("production" in group.lower(), "deploy.yml serializes production deployments with a production concurrency group")
    require(cancel == "false", "deploy.yml never cancels an in-progress production deployment")
    check_action_pinning("deploy.yml", doc)

    jobs = doc.get("jobs") or {}
    preflight = jobs.get("preflight") if isinstance(jobs, dict) else None
    deploy = jobs.get("deploy") if isinstance(jobs, dict) else None
    require(isinstance(preflight, dict) and isinstance(deploy, dict), "deploy.yml defines preflight and deploy jobs")
    if not isinstance(deploy, dict):
        return doc
    preflight_text = step_text(preflight) if isinstance(preflight, dict) else ""
    deploy_text = step_text(deploy)
    all_text = preflight_text + "\n" + deploy_text
    require("workflow_run.conclusion == 'success'" in (preflight_text + str(preflight.get("if", "")) if isinstance(preflight, dict) else ""),
            "deploy.yml requires workflow_run conclusion == success")
    require("vars.DEPLOY_ENABLED == 'true'" in (str(preflight.get("if", "")) if isinstance(preflight, dict) else ""),
            "deploy.yml is gated by repository variable DEPLOY_ENABLED == 'true'")
    require("head_branch == 'main'" in (str(preflight.get("if", "")) if isinstance(preflight, dict) else ""),
            "deploy.yml requires the CI run to be for branch main")
    environment = deploy.get("environment")
    env_name = environment.get("name") if isinstance(environment, dict) else environment
    require(str(env_name) == "production", "deploy.yml deploy job targets the protected GitHub environment 'production'")
    needs = deploy.get("needs")
    require("preflight" in as_list(needs), "deploy.yml deploy job depends on preflight verification")
    require("secrets.RAILWAY_TOKEN" in deploy_text, "deploy.yml authenticates to Railway with secrets.RAILWAY_TOKEN")
    require("scripts/railway_deploy.py" in deploy_text, "deploy.yml deploys via scripts/railway_deploy.py")
    require("scripts/production_healthcheck.py" in deploy_text, "deploy.yml runs production health checks after deployment")
    require("--wait-seconds 300" in deploy_text, "deploy.yml waits for production health after deployment")
    require("if: failure()" in raw or "failure()" in raw, "deploy.yml includes failure handling step")
    require("git merge-base --is-ancestor" in all_text and "rev-parse HEAD" in all_text, "deploy.yml verifies the exact commit identity and main branch membership")

    forbidden = [
        "flask db downgrade", "alembic downgrade", "db downgrade", "reset-demo", "seed-demo",
        "railway down", "railway delete", "drop database", "truncate", "pull_request_target", "write-all",
    ]
    bad = [token for token in forbidden if token in raw.lower()]
    require(not bad, "deploy.yml contains no destructive database/deployment commands or unsafe triggers" + (f"; found {bad}" if bad else ""))
    return doc


def check_documentation() -> None:
    docs = (ROOT / "docs/CICD_DEPLOYMENT.md").read_text(encoding="utf-8")
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    required_doc_terms = ["RAILWAY_TOKEN", "DEPLOY_ENABLED", "production", "pg_dump", "pg_restore", "rollback", "migrations", "production_healthcheck.py"]
    missing = [term for term in required_doc_terms if term.lower() not in docs.lower()]
    require(not missing, "docs/CICD_DEPLOYMENT.md documents secrets, approval, backups, rollback, migrations and health checks" + (f"; missing {missing}" if missing else ""))
    require("docs/CICD_DEPLOYMENT.md" in readme and "RAILWAY_TOKEN" in readme, "README.md links to docs/CICD_DEPLOYMENT.md and mentions RAILWAY_TOKEN")


def main() -> int:
    print("BizNova CI configuration and security checks")
    check_required_files()
    check_gitignore_and_secrets()
    check_env_example()
    check_railway_config()
    check_ci_workflow()
    check_deploy_workflow()
    check_documentation()
    print(f"SUMMARY: {len(PASSED)} checks passed, {len(ERRORS)} failed")
    if ERRORS:
        for error in ERRORS:
            print(f"ERROR: {error}", file=sys.stderr)
        return 1
    print("CI configuration checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
