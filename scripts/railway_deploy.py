#!/usr/bin/env python3
"""Deploy the exact checked-out Git commit to the existing Railway service.

Authentication uses the ``RAILWAY_TOKEN`` environment variable (a Railway
project token stored in GitHub Secrets). The token is never printed or passed
as a command-line argument.

Safety checks performed here:
* HEAD must equal the CI-passed commit SHA passed via ``--sha``.
* The Git working tree must be clean (so ``railway up`` uploads exactly that commit).
* A new Railway deployment must appear, settle as ``SUCCESS`` (or ``SLEEPING``
  when the free-tier service is active but idle) and become the active deployment.
* On failure the script exits non-zero after printing the actual Railway status;
  it never runs a database rollback/downgrade or deletes deployments.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time

SHA_RE = re.compile(r"^[0-9a-f]{40}$")
DEPLOY_TIMEOUT_SECONDS = 300
STATUS_TIMEOUT_SECONDS = 90
POLL_INTERVAL_SECONDS = 5
# Free-tier Railway deployments can report SLEEPING when they are active but idle.
SETTLED_OK_STATUSES = {"SUCCESS", "SLEEPING"}
TERMINAL_FAILURE_STATUSES = {"FAILED", "CRASHED", "REMOVED", "SKIPPED"}


class DeployError(RuntimeError):
    pass


def _git(args: list[str], cwd: str) -> str:
    proc = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()[:1000]
        raise DeployError(f"git {' '.join(args)} failed (exit {proc.returncode}): {detail}")
    return proc.stdout.strip()


def _parse_json(text: str, context: str):
    try:
        return json.loads(text)
    except ValueError as exc:
        snippet = text.strip()[:800]
        raise DeployError(f"{context} did not return valid JSON: {exc}; output: {snippet!r}") from exc


def list_deployments(railway: str, cwd: str, env: dict, project: str, service: str, environment: str, limit: int = 20):
    cmd = [
        railway, "deployment", "list",
        "--project", project, "--service", service, "--environment", environment,
        "--limit", str(limit), "--json",
    ]
    proc = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True)
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()[:1200]
        raise DeployError(f"railway deployment list failed (exit {proc.returncode}): {detail}")
    data = _parse_json(proc.stdout, "railway deployment list")
    if not isinstance(data, list):
        raise DeployError("railway deployment list returned an unexpected JSON structure.")
    return [item for item in data if isinstance(item, dict)]


def active_deployment_ids(railway: str, cwd: str, env: dict, project: str, service: str, environment: str) -> tuple[list[str], str]:
    cmd = [
        railway, "status", "--project", project, "--environment", environment, "--json",
    ]
    proc = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True)
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()[:800]
        raise DeployError(f"railway status failed (exit {proc.returncode}): {detail}")
    status = _parse_json(proc.stdout, "railway status")
    if not isinstance(status, dict):
        raise DeployError("railway status returned an unexpected JSON structure.")
    matched: list[str] = []
    fallback: list[str] = []
    found_service = False
    for env_edge in ((status.get("environments") or {}).get("edges") or []):
        env_node = env_edge.get("node") or {}
        for si_edge in ((env_node.get("serviceInstances") or {}).get("edges") or []):
            si = si_edge.get("node") or {}
            active = [
                dep.get("id") for dep in (si.get("activeDeployments") or [])
                if isinstance(dep, dict) and dep.get("id")
            ]
            fallback.extend(active)
            identifiers = {si.get("serviceName"), si.get("serviceId"), si.get("id")}
            if service in identifiers:
                found_service = True
                matched.extend(active)
    if found_service:
        return matched, "matched service"
    return fallback, "environment fallback"


def _print_recent(deployments: list[dict], limit: int = 6) -> None:
    if not deployments:
        print("No Railway deployments returned.", flush=True)
        return
    for dep in deployments[:limit]:
        print(f"  - {dep.get('id', 'unknown')}  {dep.get('status', 'UNKNOWN')}  {dep.get('createdAt', '')}", flush=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Deploy the exact checked-out commit to Railway and verify it is active.")
    parser.add_argument("--project", required=True, help="Railway project ID/name")
    parser.add_argument("--service", required=True, help="Railway service name/ID")
    parser.add_argument("--environment", required=True, help="Railway environment name/ID")
    parser.add_argument("--sha", required=True, help="Exact 40-character Git commit SHA that passed CI")
    parser.add_argument("--message", default="", help="Railway deployment message")
    parser.add_argument("--repo-root", default=os.getcwd(), help="Git repository root to upload")
    parser.add_argument("--deploy-timeout", type=int, default=DEPLOY_TIMEOUT_SECONDS, help="Seconds to wait for the new deployment to reach SUCCESS/SLEEPING.")
    parser.add_argument("--status-timeout", type=int, default=STATUS_TIMEOUT_SECONDS, help="Seconds to wait for the new deployment to become active.")
    args = parser.parse_args(argv)

    if not SHA_RE.fullmatch(args.sha):
        print(f"ERROR: --sha must be a full 40-character lowercase Git SHA, got {args.sha!r}", file=sys.stderr)
        return 2
    if not os.environ.get("RAILWAY_TOKEN", "").strip():
        print("ERROR: RAILWAY_TOKEN is not set. Add a Railway project token as the GitHub secret RAILWAY_TOKEN.", file=sys.stderr)
        return 2
    railway = os.environ.get("RAILWAY_BIN") or shutil.which("railway")
    if not railway:
        print("ERROR: Railway CLI was not found on PATH. Install @railway/cli before running this script.", file=sys.stderr)
        return 2

    cwd = os.path.abspath(args.repo_root)
    env = os.environ.copy()  # contains RAILWAY_TOKEN; never printed
    try:
        head = _git(["rev-parse", "HEAD"], cwd)
        if head != args.sha:
            raise DeployError(f"Checked-out HEAD {head} does not match the CI-passed commit {args.sha}.")
        dirty = _git(["status", "--porcelain"], cwd)
        if dirty:
            raise DeployError("Working tree is not clean; refusing to deploy an ambiguous upload.")
        print(f"Preparing to deploy exact commit {args.sha} to Railway project={args.project} service={args.service} environment={args.environment}", flush=True)

        # 1) Snapshot existing deployments before starting.
        try:
            previous = list_deployments(railway, cwd, env, args.project, args.service, args.environment)
        except DeployError:
            previous = []
            print("WARNING: could not list existing Railway deployments before deploy; continuing and verifying the new deployment afterwards.", flush=True)
        previous_ids = {str(dep.get("id")) for dep in previous if dep.get("id")}
        if previous:
            newest_old = previous[0]
            print(f"Previous latest deployment: {newest_old.get('id', 'unknown')} status={newest_old.get('status', 'UNKNOWN')}", flush=True)

        # 2) Deploy this checkout. --ci streams build logs and exits after the build
        #    (or build failure); deployment status is verified separately below.
        message = " ".join((args.message or f"GitHub Actions deploy {args.sha}").splitlines()).strip()[:200]
        cmd = [
            railway, "up", "--ci",
            "--project", args.project, "--service", args.service, "--environment", args.environment,
            "--message", message,
        ]
        print("Running: railway up --ci (build/deploy logs follow)", flush=True)
        proc = subprocess.run(cmd, cwd=cwd, env=env)
        if proc.returncode != 0:
            print(f"ERROR: railway up failed with exit code {proc.returncode}.", file=sys.stderr, flush=True)
            try:
                recent = list_deployments(railway, cwd, env, args.project, args.service, args.environment, limit=8)
                print("Recent Railway deployments:", flush=True)
                _print_recent(recent)
                if any(dep.get("id") not in previous_ids and dep.get("status") in {"FAILED", "CRASHED"} for dep in recent):
                    print("The new Railway deployment failed or crashed. See Railway build/deploy logs above.", file=sys.stderr, flush=True)
            except DeployError as exc:
                print(f"Could not fetch Railway deployment list after failure: {exc}", file=sys.stderr, flush=True)
            return proc.returncode or 1

        # 3) Wait for a NEW deployment to appear and settle. This protects against a zero
        #    exit that did not actually replace the old deployment, and against --ci
        #    returning at build completion before the deployment is live.
        deploy_deadline = time.monotonic() + max(5, args.deploy_timeout)
        deployments: list[dict] = []
        new_id = ""
        new_status = "not listed yet"
        while True:
            deployments = list_deployments(railway, cwd, env, args.project, args.service, args.environment, limit=20)
            new_deployments = [dep for dep in deployments if str(dep.get("id")) not in previous_ids]
            if new_deployments:
                newest_new = new_deployments[0]
                new_id = str(newest_new.get("id"))
                new_status = str(newest_new.get("status", "UNKNOWN")).upper()
                if new_status in SETTLED_OK_STATUSES:
                    break
                if new_status in TERMINAL_FAILURE_STATUSES:
                    print("Recent Railway deployments:", flush=True)
                    _print_recent(deployments)
                    raise DeployError(
                        f"New Railway deployment {new_id} ended with status {new_status}, expected SUCCESS. "
                        "See the Railway build/deploy logs above."
                    )
            if time.monotonic() >= deploy_deadline:
                print("Recent Railway deployments:", flush=True)
                _print_recent(deployments)
                label = new_id or "no new deployment"
                raise DeployError(
                    f"{label} did not reach SUCCESS within {args.deploy_timeout}s "
                    f"(last status: {new_status}); refusing to report success."
                )
            print(
                f"[WAIT] Railway deployment {new_id or '(not listed yet)'} status={new_status}; "
                f"checking again in {POLL_INTERVAL_SECONDS}s",
                flush=True,
            )
            time.sleep(POLL_INTERVAL_SECONDS)

        if str(deployments[0].get("id")) != new_id:
            print("Recent Railway deployments:", flush=True)
            _print_recent(deployments)
            raise DeployError(f"New deployment {new_id} is not the newest Railway deployment; refusing to report success.")
        print(f"Railway reports deployment {new_id} status={new_status} for commit {args.sha}", flush=True)

        # 4) Confirm the new deployment became active (serving production) before HTTP checks.
        deadline = time.monotonic() + max(5, args.status_timeout)
        last_error = "not checked yet"
        while True:
            try:
                active_ids, source = active_deployment_ids(
                    railway, cwd, env, args.project, args.service, args.environment,
                )
                if new_id in active_ids:
                    print(f"Verified new deployment {new_id} is active in Railway ({source}).", flush=True)
                    print("RAILWAY_DEPLOY_OK", flush=True)
                    return 0
                last_error = f"active deployments are {active_ids or 'none'}"
            except DeployError as exc:
                last_error = str(exc)
            if time.monotonic() >= deadline:
                raise DeployError(
                    f"Deployment {new_id} reported {new_status} but did not become active within {args.status_timeout}s: {last_error}"
                )
            time.sleep(POLL_INTERVAL_SECONDS)
    except DeployError as exc:
        print(f"ERROR: {exc}", file=sys.stderr, flush=True)
        return 1
    except KeyboardInterrupt:
        print("ERROR: deployment interrupted.", file=sys.stderr, flush=True)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
