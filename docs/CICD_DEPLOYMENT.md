# BizNova CI/CD & Production Deployment

This document describes the GitHub Actions CI/CD setup for BizNova: continuous
integration on every push and pull request, and an approval-gated production
deployment to the existing Railway service followed by read-only production
health checks.

> **Current activation status (2026-12-31):**
>
> - **Production release is deployed and public.** Railway deployment
>   `ed16edbd-7aeb-4969-bc08-a50cd12df7a3` is active, Neon is at Alembic
>   `a7c4d9e2b6f1` (40 tables), and the read-only production health check passes
>   34/34 checks. It was deployed once through the owner-authorised Railway CLI
>   fallback from commit `67d4c0b` after a verified Neon backup, because the
>   workflow files could not yet be pushed to GitHub.
> - **GitHub Actions is not active yet.** The `production` environment exists
>   with required reviewer `nevedarshan19-sketch` and branch policy `main`, but
>   `.github/workflows/ci.yml` and `.github/workflows/deploy.yml` are still on
>   local branch `ci-cd/workflows` only: the active GitHub OAuth credential lacks
>   `workflow` scope. No `RAILWAY_TOKEN` secret or `DEPLOY_ENABLED` variable is
>   set, and no workflow has run yet.
> - **Railway GitHub auto-deploy remains disabled** (the service has no connected
>   repository / repo trigger). Until the owner completes
>   [Activation checklist](#12-activation-checklist), the documented owner-run
>   CLI procedure is the operational deployment path.

---

## 1. Architecture

```
 push / pull request / workflow_dispatch
                  │
                  ▼
        ┌───────────────────┐
        │  CI (ci.yml)      │  GitHub-hosted ubuntu-latest, contents: read
        │  no secrets       │  install deps → compile → JS syntax → migrations
        │                   │  → config/security checks → git diff --check → pytest
        └─────────┬─────────┘
                  │ workflow_run: completed, conclusion == success, branch == main
                  ▼
        ┌──────────────────────────────┐
        │ Deploy Production (deploy.yml)│  only when vars.DEPLOY_ENABLED == 'true'
        │  preflight: exact SHA is the  │  checks out workflow_run.head_sha
        │  current tip of main          │  (the commit CI actually tested)
        └─────────┬────────────────────┘
                  │ needs: preflight, environment: production (required reviewers)
                  ▼
        ┌──────────────────────────────┐
        │ deploy job (after approval)   │  RAILWAY_TOKEN from GitHub Secrets
        │  re-verify SHA == main tip    │  railway up --ci from that exact checkout
        │  scripts/railway_deploy.py    │  confirm new deployment settled + active
        └─────────┬────────────────────┘
                  ▼
        ┌──────────────────────────────┐
        │ scripts/production_healthcheck│  read-only GET checks against the live URL
        │ (public HTTPS, no credentials)│  never writes or modifies any record
        └─────────┬────────────────────┘
             pass │ fail
                  ▼
     Actions run succeeds / fails with actual error + diagnostic logs
```

| Component | Location | Purpose |
| --- | --- | --- |
| CI workflow | [`.github/workflows/ci.yml`](../.github/workflows/ci.yml) | Tests and validates every push, PR and manual run. Never receives secrets. |
| Deploy workflow | [`.github/workflows/deploy.yml`](../.github/workflows/deploy.yml) | Approval-gated production deploy of the exact CI-tested commit on `main`. |
| Migration validator | [`scripts/validate_migrations.py`](../scripts/validate_migrations.py) | Single-head + fresh upgrade + production-path upgrade on disposable SQLite. |
| Config/security checker | [`scripts/ci_config_check.py`](../scripts/ci_config_check.py) | Verifies workflow YAML, least privilege, pinned actions, no secrets/databases tracked, `.env.example`, `railway.json` safety and documentation. |
| Railway deploy helper | [`scripts/railway_deploy.py`](../scripts/railway_deploy.py) | Runs `railway up --ci` for the exact commit, waits for the new deployment to settle as `SUCCESS`/`SLEEPING`, and verifies it is active. |
| Production health check | [`scripts/production_healthcheck.py`](../scripts/production_healthcheck.py) | Read-only HTTP checks of production (GET only, no credentials, no data changes). |
| Existing runbook | [`docs/DEPLOYMENT_RAILWAY_NEON.md`](DEPLOYMENT_RAILWAY_NEON.md) | Railway + Neon topology, environment variables, manual deploy and verification. |
| Backup/security runbook | [`docs/POSTGRES_BACKUP_SECURITY.md`](POSTGRES_BACKUP_SECURITY.md) | Neon `pg_dump` backups, restore-into-new-branch testing, volume backup and credentials. |

---

## 2. CI workflow (`ci.yml`)

**Triggers:** `push`, `pull_request`, `workflow_dispatch`.

**Permissions:** `contents: read` only. `persist-credentials: false` on checkout.
The CI workflow never references `secrets.*` or `RAILWAY_TOKEN`.

**Concurrency:** `ci-<workflow>-<ref>`, `cancel-in-progress: true` (safe for
tests; a newer push cancels the superseded test run).

**Steps (all must pass; the first failure stops the job with the real error):**

1. **Checkout** full history (`fetch-depth: 0`) so diff checks work.
2. **Python 3.13** with pip cache keyed on `requirements*.txt`.
3. **Install dependencies** from `requirements-dev.txt` (`requirements.txt`
   runtime pins + pytest, PyYAML and test tooling; production image does not
   install dev tools).
4. **Python compilation check:** `python -m compileall -q -f app tests scripts migrations run.py`.
5. **JavaScript syntax check:** `node --check` on every `app/static/js/**/*.js`
   file (excluding `vendor/`).
6. **Migration validation** on disposable SQLite only (see
   [Database safety](#6-database-and-migration-safety)):
   - exactly one Alembic head;
   - fresh SQLite database upgrades cleanly to that head with all expected
     core/AI/Commercial tables;
   - a second database upgraded to the documented previous production revision
     (`b2d717e3d155`) then to head keeps every existing table and column and
     gains the expected AI/Commercial tables.
   The script deletes `DATABASE_URL` from its environment before importing app
   code and refuses any non-SQLite URI. It never reads or touches Neon.
7. **Required configuration & workflow security checks:**
   `python scripts/ci_config_check.py` verifies required files exist,
   `.gitignore` blocks `.env*` (except `.env.example`), local databases,
   `.venv/`, `instance/`, `artifacts/` and bytecode, no such files are tracked
   in Git, `.env.example` documents required keys and has no legacy paid
   voice variables, `railway.json` is valid and non-destructive, both workflows
   parse as YAML with least-privilege permissions, full-SHA-pinned actions,
   required triggers/gates/approval/health checks, no destructive commands,
   and that this documentation and README are linked.
8. **`git diff --check`:** checks the working tree plus the commit/PR range
   (`origin/<base>...HEAD` for PRs, `BEFORE...CURRENT` for pushes, fallback
   `git show --check` for initial/force-pushed commits).
9. **Automated test suite:** `python -m pytest -q` (all 281 tests, disposable
   SQLite fixtures; environment forces `BIZNOVA_ENV=testing`, `DEMO_MODE=false`
   and no `DATABASE_URL` is provided in CI).

### Running CI checks locally

```sh
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python -m compileall -q -f app tests scripts migrations run.py
for f in $(find app/static/js -type f -name '*.js' -not -path '*/vendor/*'); do node --check "$f"; done
.venv/bin/python scripts/validate_migrations.py
.venv/bin/python scripts/ci_config_check.py
git diff --check
.venv/bin/python -m pytest -q
```

---

## 3. Deploy workflow (`deploy.yml`)

**Trigger:** `workflow_run` for the `CI` workflow, `types: [completed]`,
`branches: [main]`. It never runs directly on `push`, `pull_request` or from
untrusted code, and it has no `workflow_dispatch` trigger.

**Permissions:** `contents: read` only. It does not need `packages`, `actions:
write` or any write scope.

**Concurrency:** group `production-deploy`, `cancel-in-progress: false`.
Deployments never overlap and an in-progress production deploy is never
cancelled. A newer pending run may wait in the queue; once it reaches approval
it re-verifies the commit before touching Railway.

**Hard gates — a deploy job only starts when ALL are true:**

| Gate | Where | Effect |
| --- | --- | --- |
| CI concluded `success` | `preflight` job `if` | Failed, cancelled or skipped CI never triggers deployment. |
| CI was triggered by `push` to `main` in this repository | `preflight` job `if` | PR runs, forks and other branches never deploy. |
| `vars.DEPLOY_ENABLED == 'true'` | `preflight` job `if` | Master off-switch; absent/false means the workflow run is skipped (no request for approval). |
| Exact CI-tested commit is the **current tip** of `origin/main` and on `main` | `preflight` checkout + `git fetch`, `rev-parse`, `merge-base --is-ancestor` | Deploys only the commit CI tested, and refuses a stale run after a newer push. |
| GitHub Environment `production` required reviewer(s) approve | `deploy` job `environment: production` | Nothing reaches Railway until the owner approves in the Actions UI. |
| `RAILWAY_TOKEN` secret present | deploy job pre-step | Fails clearly before any Railway call if the secret is missing. |
| Commit still equals the tip of `main` after approval and working tree is clean | deploy job pre-step | If `main` moved while waiting for approval, the deploy is refused; push again to re-run CI and approve the new commit. |

The deploy job then runs `scripts/railway_deploy.py`:

1. Confirms `HEAD` equals the approved SHA and the Git working tree is clean.
2. Snapshots recent Railway deployments (for before/after comparison).
3. Runs `railway up --ci --project … --service … --environment … --message …`
   from the checked-out commit; build/deploy logs stream to the Actions log.
   The token is passed only through the `RAILWAY_TOKEN` environment variable
   (Railway CLI reads it natively), never on the command line and never printed.
4. Waits for a **new** Railway deployment to appear and settle as `SUCCESS`
   (or `SLEEPING`, which Railway reports for an active free-tier deployment
   that is idle), and confirms it is the newest deployment. Transitional
   statuses (`BUILDING`, `DEPLOYING`, …) are polled for up to 300 s;
   `FAILED`/`CRASHED`/`REMOVED`/`SKIPPED` fail immediately. It then polls
   `railway status --json` until that deployment is the service's active
   deployment.
5. Prints `RAILWAY_DEPLOY_OK`.
6. Runs `scripts/production_healthcheck.py --base-url "$PRODUCTION_URL" --wait-seconds 300`
   (this also wakes a sleeping free-tier service and proves it serves traffic).

`railway up --ci` is not trusted on its own: its docs say it can exit when the
build completes, so a zero exit with no new deployment, a failed/crashed
status, a new deployment that never settles, or one that never becomes active
all fail the job.

### Failure handling

- Any failing step stops the workflow with a non-zero exit and shows the actual
  tool error/build logs in the Actions log.
- A final `if: failure()` step prints the failed-run marker, recent Railway
  deployments, the tail of deployment logs (if the CLI is authenticated) and a
  **basic, read-only** production liveness check, then reminds the operator that
  no database downgrade was attempted.
- If Railway fails to build/start the new deployment, Railway's health check
  (`/healthz`, 120 s) governs rollback/failover of the deployment; existing
  production is left as-is where possible. If the new deployment serves bad
  behaviour, follow [Rollback](#8-rollback).
- The workflow never runs `railway down`, never deletes deployments, and never
  runs database downgrades or resets.

---

## 4. GitHub configuration

### 4.1 Required secret

| Name | Kind | Value | Notes |
| --- | --- | --- | --- |
| `RAILWAY_TOKEN` | Actions **secret** | Railway **project token** scoped to project `alert-comfort` (`1b6aced5-ec51-487e-859a-4492f476d8f1`), environment `production` (`ab2c31b2-405c-4e4f-bb0d-c04f3c61bb85`) | Create in Railway → project `alert-comfort` → Settings → Tokens (project token). Do **not** use an account/workspace token (broader scope than needed). Only the `deploy` job sees it; CI never references it. |

No database URL, Razorpay key, `SECRET_KEY`, `CREDENTIAL_ENCRYPTION_KEY`,
`AI_API_KEY` or other runtime credential belongs in GitHub. All runtime
configuration stays in Railway service variables as documented in
[`DEPLOYMENT_RAILWAY_NEON.md`](DEPLOYMENT_RAILWAY_NEON.md#2-environment-variables-railway--biznova--variables).

### 4.2 Required repository variable

| Name | Value | Notes |
| --- | --- | --- |
| `DEPLOY_ENABLED` | `true` | Master switch. While unset or anything other than `true`, `Deploy Production` runs are skipped after CI. Set to `true` only when secret, environment approval, branch protection and a fresh backup are ready. Set to `false` to freeze production deploys without touching code. |

### 4.3 Optional repository variables (safe defaults already in `deploy.yml`)

| Name | Default | Notes |
| --- | --- | --- |
| `RAILWAY_PROJECT_ID` | `1b6aced5-ec51-487e-859a-4492f476d8f1` | Railway project `alert-comfort`. |
| `RAILWAY_SERVICE` | `biznova` | Railway service name. |
| `RAILWAY_ENVIRONMENT` | `production` | Railway environment name. |
| `PRODUCTION_URL` | `https://biznova-production.up.railway.app` | Public base URL checked by the health script and used for the environment link. Must be `https://`. |

These are non-secret identifiers; override only if the Railway service is
renamed or moved to a different custom domain.

### 4.4 GitHub Environment `production` (mandatory approval gate)

Create the environment and add required reviewers:

1. Repository → **Settings → Environments → New environment** → name it
   exactly `production`.
2. Under **Deployment protection rules**, enable **Required reviewers** and add
   the owner account (`nevedarshan19-sketch`). Save.
3. Optional: restrict deployment branches to `main` (the workflow already
   enforces this in `preflight` and again in `deploy`).
4. Optional: disable "Allow administrators to bypass" so approvals are always
   required.

Do **not** store secrets in the environment unless they are needed only by the
deploy job; `RAILWAY_TOKEN` can live at repository level because CI never uses
it, or at environment level for tighter scope.

### 4.5 Branch protection (recommended, not yet configured)

Protect `main` in repository settings:

- Require a pull request before merging (optional if the owner pushes directly).
- Require status checks to pass: **Test and validate** (the `test` job in CI).
- Require branches to be up to date before merging.
- Do not allow force pushes or deletions on `main`.

Branch protection is defense in depth: even without it, deployment only happens
after CI passes on `main` and the owner approves, and the deploy job refuses any
commit that is not the current `main` tip.

---

## 5. Railway configuration

Existing production service (unchanged by this setup):

| Setting | Value |
| --- | --- |
| Project | `alert-comfort` — `1b6aced5-ec51-487e-859a-4492f476d8f1` |
| Service | `biznova` — `1bcebadd-571b-4a5b-a404-954b1b9b91b3` |
| Environment | `production` — `ab2c31b2-405c-4e4f-bb0d-c04f3c61bb85` |
| Region / volume | `iad` / `biznova-volume` mounted at `/var/data` |
| Live URL | <https://biznova-production.up.railway.app> |
| GitHub auto-deploy | **Disabled** — no connected repository / repo trigger |
| Builder | Railpack (`railway.json`), Python `3.13.5` via `RAILPACK_PYTHON_VERSION` |
| Start command | `flask --app run db upgrade && waitress-serve --host=0.0.0.0 --port=${PORT:-8080} --threads=8 run:app` |
| Health check | `GET /healthz` (DB ping), 120 s timeout, restart on failure up to 5 retries |

How GitHub Actions deploys: `railway up --ci` uploads the checked-out commit
from the runner (Railway CLI ignores paths in `.gitignore`, which is hardened
to exclude `.env*`, `.venv/`, SQLite files, `instance/` and `artifacts/`).
Railway builds that source, starts it, waits for `/healthz` and moves traffic
when healthy. Railway variable values and the volume are untouched.

**Do not enable Railway's GitHub auto-deploy.** With auto-deploy disabled, the
only automatic path to production is the approved GitHub Actions workflow.

### Migrations applied on the 2026-12-31 production deploy

Production previously ran at Alembic `b2d717e3d155`. The 2026-12-31 release
deployment ran these **forward** migrations at container start:

`b2d717e3d155` → `e9a1c4d72b30` (shop profile / media) → `f3b8c2a1d4e9`
(Universal AI 3.0 tables) → `a7c4d9e2b6f1` (Commercial 1.0 trials, plans,
billing, notifications, platform admins).

Production is now verified at `a7c4d9e2b6f1` with 40 tables, and existing data
was preserved (read-only counts before/after: 6 tenants, 5 users, 20 sales,
11 purchases, 1 expense, 11 payments). A verified Neon backup was taken first
at `~/Backups/biznova/pre-cicd-deploy-20261231-095851/`. Take a fresh verified
backup before every future deploy (see
[Database backup & recovery](#7-database-backup-and-recovery)) and never
downgrade the production database.

---

## 6. Database and migration safety

Guarantees built into this setup:

- **CI never touches Neon.** `ci.yml` supplies no `DATABASE_URL`;
  `scripts/validate_migrations.py` removes `DATABASE_URL` from the environment
  before importing app code, creates temporary SQLite files under the OS temp
  directory, asserts `sqlite:///` and deletes them afterwards.
- **Single head required.** Zero or multiple Alembic heads fails CI.
- **Forward upgrade must be non-destructive.** CI fails if upgrading from the
  previous production revision to head removes any table or column, or misses
  expected AI/Commercial tables.
- **No downgrade or reset in CI/CD.** Neither workflow nor `railway.json` runs
  `flask db downgrade`, `reset-demo`, `seed-demo`, `DROP`, `TRUNCATE` or any
  data deletion. No fake customer, invoice, payment or subscription record is
  ever created by CI, deployment or health checks.
- **No automatic database rollback.** A bad deploy is rolled back at the
  application-deployment level only; schema changes are additive so the
  previous image can run against the migrated schema. Restoring data is a
  deliberate, owner-approved operation into a new Neon branch — never over the
  live database.
- **Production migrations are forward-only on startup.** `railway.json` runs
  `flask --app run db upgrade` before Waitress starts. Railway health check must
  pass before traffic moves. If a migration fails, the new container does not
  become active; see [Rollback](#8-rollback).

### Rules for future migrations

1. Keep upgrades additive/non-destructive for existing data; make new columns
   nullable or server-defaulted.
2. Ship a single Alembic head; if two branches add migrations, rebase so one
   revises the other (`scripts/validate_migrations.py` will fail on multiple
   heads).
3. Update `PREVIOUS_PRODUCTION_REVISION` in `scripts/validate_migrations.py`
   only after a release with the new head is live in production, so CI keeps
   testing the real production upgrade path.
4. Never edit an already-deployed migration.

---

## 7. Database backup and recovery

These are **owner-run** steps; the workflows deliberately do not automate
database writes or backup deletion.

### Before the first approved CI/CD deploy (and before each risky release)

```sh
export BIZNOVA_DB_URL="$(cat "$HOME/.config/biznova/neon/main_uri.txt")"
STAMP="$(date +%Y%m%d-%H%M%S)"
OUT="$HOME/Backups/biznova/prod-$STAMP"
mkdir -p "$OUT" && chmod 700 "$OUT"
pg_dump "$BIZNOVA_DB_URL" --format=custom --no-owner --no-privileges --file "$OUT/biznova_prod.dump"
shasum -a 256 "$OUT/biznova_prod.dump" > "$OUT/biznova_prod.dump.sha256"
pg_restore --list "$OUT/biznova_prod.dump" > "$OUT/pg_restore.list"
test -s "$OUT/biznova_prod.dump" && test -s "$OUT/pg_restore.list"
```

Also confirm Neon point-in-time restore/history retention in the Neon console
and back up the Railway volume (`/var/data/uploads`) separately — volume files
are not part of `pg_dump`. Full details and restore-into-new-branch testing are
in [`POSTGRES_BACKUP_SECURITY.md`](POSTGRES_BACKUP_SECURITY.md). Never restore
over the live database and never print `DATABASE_URL` or credentials in logs.

### Recovery outline

1. Restore the verified dump (or a Neon PITR branch) into a **new** Neon
   branch/database.
2. Verify with read-only queries, and if swapping, point Railway `DATABASE_URL`
   at the verified branch deliberately (owner only).
3. Do not re-enable writes until the app health checks and a manual spot-check
   pass.

---

## 8. Rollback

### Preferred: redeploy the last known-good Railway deployment (code only)

The additive schema lets the previous release run against the migrated
database. Use the Railway dashboard:

1. Railway → project `alert-comfort` → service `biznova` → environment
   `production` → **Deployments**.
2. Find the previous deployment that was `SUCCESS` and serving production
   before the bad release (the deploy workflow logs the previous deployment ID
   and `railway deployment list --json` shows history).
3. Open its menu → **Redeploy** (redeploy the existing build/image as-is).
4. Verify `/healthz`, `/readyz` and the read-only health check:

```sh
.venv/bin/python scripts/production_healthcheck.py \
  --base-url https://biznova-production.up.railway.app --wait-seconds 120
```

CLI nuance (Railway CLI 5.91.2): `railway redeploy` redeploys the **latest**
deployment of a service; it has no flag to pick an older deployment ID. Use the
dashboard to roll back to a specific earlier deployment. `railway down` removes
the latest deployment — do **not** use it as a rollback tool unless you
intentionally want the service offline.

After rolling back code, set `DEPLOY_ENABLED=false` (or revert the bad commit
on `main`) before re-enabling, so the next CI run does not redeploy the bad
commit. Then fix forward and push a new commit through CI + approval.

### Database: do not downgrade

- **Never run `flask db downgrade` on production.** Downgrades drop data.
- If the new release's migration itself is the problem, the startup health
  check fails and the new deployment does not become active. Restore from the
  pre-deploy backup into a **new** Neon branch, verify it, then repoint
  `DATABASE_URL` only with owner approval.
- Never run `reset-demo`, `seed-demo`, `DROP DATABASE` or `TRUNCATE` on
  production (`DEMO_MODE=false` and the CLI guards reject them).

### Manual deploys remain possible for the owner

If GitHub Actions is unavailable, the owner can still follow
[`DEPLOYMENT_RAILWAY_NEON.md`](DEPLOYMENT_RAILWAY_NEON.md#4-deploy-procedure)
using the authenticated Railway CLI. Take a backup first. Do not create a second
parallel deployment mechanism (for example Railway auto-deploy) while GitHub
Actions is the chosen path.

---

## 9. Production health checks (read-only)

`scripts/production_healthcheck.py` is the post-deploy gate. It is also safe to
run manually at any time:

```sh
# against production (HTTPS required by default)
.venv/bin/python scripts/production_healthcheck.py \
  --base-url https://biznova-production.up.railway.app

# liveness subset (used for failure diagnostics)
.venv/bin/python scripts/production_healthcheck.py \
  --base-url https://biznova-production.up.railway.app --basic --wait-seconds 30
```

**Safety contract:** anonymous HTTP `GET` requests only; redirects are not
followed; no cookies, sessions or credentials are sent; no database connection;
no customer/business records are created, edited, deleted, marked paid or
otherwise touched; webhook URLs are only probed with `GET`, never `POST`.

What it checks (full mode):

| Area | Check |
| --- | --- |
| Liveness/readiness | `/healthz`, `/readyz` return HTTP 200 JSON `{"status":"ok","database":"ok"}` with security headers. |
| Homepage | `/` returns 200 HTML containing `BizNova`, with strict CSP, HSTS, `X-Content-Type-Options`, `X-Frame-Options: DENY`, `Referrer-Policy`, `Permissions-Policy` (`microphone=(self)`, `camera=()`) and `Cache-Control: no-store`. |
| Login/auth | `/auth/login` returns 200 with username, password and CSRF fields and `action="/auth/login"`. |
| Platform console login | `/platform/login` returns 200 with its own login form and CSRF field. |
| Dashboard | `/reports` redirects anonymous users to `/auth/login` (dashboard is served on `/` when logged in). |
| Sales | `/sales`, `/sales/new` redirect anonymous users to `/auth/login`. |
| Purchases | `/purchases`, `/purchases/new` redirect anonymous users to `/auth/login`. |
| Expenses & cash ledger | `/expenses`, `/expenses/new`, `/payments`, `/payments/cash` redirect anonymous users to `/auth/login`. |
| Reports | `/reports/export/sales` redirects anonymous users to `/auth/login` (no export performed). |
| Catalog, GST, Tally, settings | `/products`, `/gst`, `/tally`, `/settings` redirect anonymous users to `/auth/login`. |
| Commercial billing | `/billing`, `/billing/checkout/1` redirect anonymous users to `/auth/login`; `/platform` redirects anonymous users to `/platform/login`. |
| AI voice assistant | `/assistant/voice-settings` redirects to `/auth/login`; `/assistant/status` returns 401 JSON `ok=false, code=unauthenticated`; public assets `/static/js/voice-engine.js`, `/static/js/assistant.js`, `/static/js/voice-settings.js` return 200 JavaScript with the expected zero-cost browser voice markers. |
| Tenant/customer isolation smoke | Anonymous `/sales/1`, `/sales/999999`, `/reports` still redirect to `/auth/login` even when forged `X-Tenant-ID` / `X-Workspace-ID` / `X-Branch-ID` headers are sent, and `/assistant/status` still returns 401. |
| Payment & subscription routes | `GET /billing/webhooks/razorpay` and `GET /webhooks/razorpay` return 405 (POST-only routes exist; no webhook side effect occurs). |

**Honest coverage boundary:** anonymous probes prove reachability, auth/tenant
guards, security headers, route existence and shipped assets. They cannot and
do not log in, so authenticated rendering, tenant-scoped data isolation, and
write paths (creating sales/purchases/expenses/cash entries, checkout, webhooks)
are covered by the full pytest suite in CI (281 tests, including tenancy/IDOR,
RBAC, billing and voice tests) plus the manual owner checklist in
[`DEPLOYMENT_RAILWAY_NEON.md`](DEPLOYMENT_RAILWAY_NEON.md#commercial-10-post-deploy-steps-owner-approved-only).
Voice quality on real Safari/Android devices and live Razorpay reconciliation
remain manual/owner checks; they cannot be proven by CI.

> **Note:** live production now serves the 2026-12-31 Commercial 1.0 /
> Universal AI 3.0 release, and full mode passes 34/34 checks (including
> `/platform/login`, `/billing`, `/platform` and `/assistant/voice-settings`).
> The workflow is designed so that deploy and health check happen in the same
> run for all future releases.

---

## 10. Troubleshooting

| Symptom | Likely cause | Fix |
| --- | --- | --- |
| `Deploy Production` run is skipped, no approval requested | `DEPLOY_ENABLED` is unset or not exactly `true`; or CI did not succeed; or the CI run was for a PR/branch other than `main` | Check Repo → Settings → Variables. Confirm the CI run was a `push` on `main` with conclusion success. |
| `Missing GitHub secret RAILWAY_TOKEN` | Secret not created at repository or `production` environment scope | Add the Railway project token as `RAILWAY_TOKEN` (repo or `production` environment secret). |
| `Checked out commit … does not match CI-tested commit` | Workflow/checkout ref mismatch or tampering | Re-run from a fresh push to `main`; do not edit the SHA inputs. |
| `Production branch main moved … refusing to deploy stale commit` | New commit was pushed to `main` while the deploy waited for approval | Let the newer CI + deploy run proceed and approve that commit. Do not bypass. |
| `RAILWAY_TOKEN is not set` / Railway authentication error | Secret missing/expired/wrong scope/token deleted | Create a new project token for project `alert-comfort`, environment `production`; update `RAILWAY_TOKEN`. Never paste tokens into logs or issues. |
| `railway up` fails at build | Missing dependency, incompatible Python version, syntax error in build | Read the build log lines in the Actions step; reproduce locally with `requirements.txt` under Python 3.13. Fix and push. |
| New deployment status `FAILED`, `CRASHED`, `REMOVED` or `SKIPPED` | Application start failed, migration failed, missing/invalid Railway variable, health check `/healthz` timed out | Read Railway deploy logs in the failure step (`railway logs --deployment --lines 80`) or the dashboard. Check Railway variables (not GitHub). Do not run DB downgrades. Roll back via dashboard if production is affected. |
| `… did not reach SUCCESS within 300s` / `no new deployment did not reach SUCCESS` | CLI token points at the wrong project/service/environment, Railway did not create a deployment, or the deployment is stuck in a transitional status | Verify `RAILWAY_PROJECT_ID`, `RAILWAY_SERVICE`, `RAILWAY_ENVIRONMENT` variables and token scope. Inspect `railway deployment list` / dashboard for the actual status. |
| `… reported SUCCESS/SLEEPING but did not become active within …` | Railway still promoting or another deployment is active | Inspect `railway status` / dashboard. If production serves the old release, investigate before re-running. |
| Health check fails on `/platform/login`, `/billing` or `/assistant/voice-settings` | Production is running an older image (e.g. first deployment of new features failed or traffic did not switch) or route regressed | Confirm the deployed image; check the deployment active status; run `--basic` to see whether the old release is still healthy; roll back or fix forward. |
| `ci.yml` fails at migration validation with removed table/column | A new migration drops or rewrites an existing table/column | Redesign as additive, or implement a careful data-preserving migration; never weaken this check to hide data loss. |
| `ci.yml` fails at `ci_config_check.py` | Workflow/security/config invariant broken (action not SHA-pinned, tracked `.env`/SQLite file, missing doc/config key, destructive command) | Read the `[FAIL]` line, fix the underlying issue. Do not add `continue-on-error`. |
| `git diff --check` fails | Trailing whitespace, conflict markers or mixed line-ending whitespace | Fix the reported file/lines and push. |
| Approval button missing | Not a required reviewer for `production`, or environment name mismatch | Add the owner as required reviewer on the `production` environment. |
| Need to freeze deploys immediately | — | Set repository variable `DEPLOY_ENABLED` to `false`. Running CI continues; new deploys are skipped. |

Never paste secrets (Railway token, `DATABASE_URL`, Razorpay keys, API keys)
into workflow files, issues, logs or documentation. If a token is exposed,
delete it in Railway immediately and create a replacement.

---

## 11. Security notes

- Only `RAILWAY_TOKEN` is exposed to the deploy job; it is not available to CI
  or to `pull_request` runs. No runtime secret moves into GitHub.
- Actions are pinned to full commit SHAs (`actions/checkout` v4
  `11d5960a326750d5838078e36cf38b85af677262`, `actions/setup-python` v5
  `a26af69be951a213d495a4c3e4e4022e16d87065`, `actions/setup-node` v4
  `49933ea5288caeca8642d1e84afbd3f7d6820020`) with a version comment.
- `permissions: contents: read` at workflow level for both workflows; checkout
  uses `persist-credentials: false`.
- No `pull_request_target`; workflows triggered by PRs never receive secrets.
- `RAILWAY_TOKEN` is passed by environment variable only and never echoed; the
  deploy helper prints tool diagnostics, not the environment.
- `.gitignore` excludes `.env`, `.env.*` (except `.env.example`), `.venv/`,
  `instance/`, `artifacts/`, SQLite files/journal/WAL/SHM and bytecode;
  `ci_config_check.py` fails if any such file is tracked or if the ignore rules
  regress.
- Railway auto-deploy stays disabled; the Railway project token is scoped to
  the single environment `production`.

---

## 12. Activation checklist

All steps below are **owner actions**; nothing here has been performed
automatically.

1. **Review and back up.** Review the pending release diff. Take a fresh,
   verified Neon backup (+ checksum/restore-list) and confirm the Railway
   volume backup as described in [Backup & recovery](#7-database-backup-and-recovery).
2. **Commit and push the release to `main`.** The workflow files and this
   release must be on the default branch. Once pushed, **CI** runs on `main`.
   At this point `Deploy Production` is skipped because `DEPLOY_ENABLED` is not
   set yet.
3. **Confirm CI is green** on `main` (or run it manually:
   `gh workflow run ci.yml --repo nevedarshan19-sketch/biznova --ref main`).
4. **Create the Railway project token** in Railway → project `alert-comfort`
   → Settings → Tokens, scoped to environment `production`. Copy it directly
   into GitHub; never commit or paste it into chat/logs.
5. **Add the GitHub secret:**
   ```sh
   gh secret set RAILWAY_TOKEN --repo nevedarshan19-sketch/biznova
   # paste the Railway project token at the prompt
   ```
6. **Create the `production` GitHub Environment** with required reviewer(s):
   repository Settings → Environments → New environment → `production` →
   Required reviewers → add `nevedarshan19-sketch` → Save.
7. **Configure repository variables** (optional ones only if overriding):
   ```sh
   # optional — defaults already match the existing Railway service/URL
   gh variable set RAILWAY_PROJECT_ID --repo nevedarshan19-sketch/biznova --body "1b6aced5-ec51-487e-859a-4492f476d8f1"
   gh variable set RAILWAY_SERVICE --repo nevedarshan19-sketch/biznova --body "biznova"
   gh variable set RAILWAY_ENVIRONMENT --repo nevedarshan19-sketch/biznova --body "production"
   gh variable set PRODUCTION_URL --repo nevedarshan19-sketch/biznova --body "https://biznova-production.up.railway.app"
   ```
8. **(Recommended) Protect `main`** with required status check
   `Test and validate`, no force pushes/deletions.
9. **Enable production deploys:**
   ```sh
   gh variable set DEPLOY_ENABLED --repo nevedarshan19-sketch/biznova --body "true"
   ```
10. **Trigger the first gated deploy** by re-running CI on `main` (no empty
    commit needed):
    ```sh
    gh workflow run ci.yml --repo nevedarshan19-sketch/biznova --ref main
    ```
    When CI succeeds, `Deploy Production` starts `preflight`, then waits at the
    `production` environment. Open the run in GitHub Actions → **Review
    deployments** → `production` → **Approve and deploy**. (Or watch with
    `gh run list --repo nevedarshan19-sketch/biznova` /
    `gh run watch <run-id> --repo nevedarshan19-sketch/biznova`.)
11. **Watch the deploy:** `railway_deploy.py` must print `RAILWAY_DEPLOY_OK`,
    then the health check must end with `RESULT: OK - read-only production
    checks passed.` The run is green only if both succeed.
12. **Post-deploy owner steps** (only after the deploy succeeds): confirm
    startup logs show migrations through `a7c4d9e2b6f1`, create the first
    platform admin with `flask --app run create-platform-admin` (via
    `railway run` or Railway console), optionally `seed-plans`, and verify
    `/platform`, `/billing`, assistant voice settings and the manual checklist
    in [`DEPLOYMENT_RAILWAY_NEON.md`](DEPLOYMENT_RAILWAY_NEON.md#commercial-10-post-deploy-steps-owner-approved-only).
13. **If anything needs to be frozen:** set `DEPLOY_ENABLED` to `false`.
    Railway auto-deploy remains disabled throughout.

### Deactivation / rotation

- Freeze: set `DEPLOY_ENABLED=false`.
- Rotate Railway token: delete old project token in Railway → create new → update
  `RAILWAY_TOKEN` secret. Delete the old token immediately if exposed.
- To remove the workflow later: delete `.github/workflows/deploy.yml` and set
  `DEPLOY_ENABLED=false`; keep `ci.yml`.

---

## 13. Verification performed

These checks were run against the local workspace and the deployed production
release on 2026-12-31:

- `scripts/validate_migrations.py` — single head `a7c4d9e2b6f1`, fresh SQLite
  upgrade (40 tables), production-path upgrade `b2d717e3d155 → a7c4d9e2b6f1`
  preserving 27 tables and all existing columns, adding 13 tables.
- `scripts/production_healthcheck.py` — full (34 checks) and basic (4 checks)
  modes executed against a disposable local Flask server on temporary SQLite
  (HTTP mode explicitly allowed only for loopback); all pass. Plain `http://`
  is rejected for non-loopback URLs without `--allow-http`.
- **Live production full check (read-only):** full mode passed 34/34 against
  <https://biznova-production.up.railway.app> after the 2026-12-31 deployment
  (Railway deployment `ed16edbd-7aeb-4969-bc08-a50cd12df7a3`, active/SUCCESS).
  It verified `/healthz`, `/readyz`, homepage, login and `/platform/login`,
  auth/tenant guards for all business routes, `/billing` and platform guards,
  assistant status 401 and shipped zero-cost voice assets. No customer/business
  records were created or modified.
- **Production database (read-only):** Alembic `a7c4d9e2b6f1`, 40 tables,
  existing row counts preserved (6 tenants, 5 users, 20 sales, 11 purchases,
  1 expense, 11 payments); `plans=0` and `platform_admins=0` pending owner
  post-deploy setup. Railway auto-deploy remains disabled (`source.repo: null`).
- `scripts/railway_deploy.py` — exercised against a fake `railway` CLI and a
  temporary Git repository: immediate success, `BUILDING → DEPLOYING → SUCCESS`
  polling, `BUILDING → DEPLOYING → SLEEPING`, sleeping-idle success, `railway
  up` failure, `FAILED`/`REMOVED` status, stuck `BUILDING` timeout, success
  that never becomes active, missing token, wrong SHA and dirty tree all behave
  as documented; the dummy token never appeared in logs.
- `scripts/ci_config_check.py` (48 checks), Python `compileall`, JavaScript
  `node --check` (14 files), `git diff --check`, `actionlint` (via
  `actionlint-py`, zero findings) and `pytest` (281 passed) — see the release
  summary/README for the latest recorded results.
- Workflow YAML parse and static invariants verified by
  `scripts/ci_config_check.py` and `actionlint`. Actual GitHub Actions
  execution requires the activation steps above.
