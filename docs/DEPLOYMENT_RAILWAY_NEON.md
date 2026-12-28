# BizNova Production Runbook — Railway + Neon (Free Tier)

**Live URL:** <https://biznova-production.up.railway.app>

This is the current production runbook. The earlier Render blueprint is legacy/historical and is kept in
[`DEPLOYMENT_RENDER.md`](DEPLOYMENT_RENDER.md) and [`render.yaml`](../render.yaml) for reference only.

---

## 1. Production topology

| Component | Service | Notes |
| --- | --- | --- |
| Web app | Railway project `alert-comfort`, service `biznova`, environment `production`, region `iad` | Flask 3.1 + Waitress behind Railway's HTTPS edge. Project ID `1b6aced5-ec51-487e-859a-4492f476d8f1`, service ID `1bcebadd-571b-4a5b-a404-954b1b9b91b3`. |
| Database | Neon PostgreSQL 18.7, project `frosty-scene-20333122`, branch `main` (`br-falling-pine-bmoa1rms`), database `biznova_db` | Alembic head `b2d717e3d155`; 27 tables. TLS required (`sslmode=require&channel_binding=require`). |
| Product images | Railway persistent volume `biznova-volume` mounted at `/var/data` (500 MB volume on free plan) | `UPLOAD_DIR=/var/data/uploads`. Volume backups must be taken separately from the database dump. |
| Connection string | Local operator secret at `~/.config/biznova/neon/main_uri.txt` (mode 600) | Never commit or print. |

Both services are on free plans. No paid upgrades are required or authorised by this setup.

---

## 2. Environment variables (Railway → `biznova` → Variables)

Secrets are stored in Railway only; this file lists names and safe/non-secret values, never secret values.

| Variable | Value / purpose |
| --- | --- |
| `BIZNOVA_ENV` | `production` (forces secure cookies, HTTPS scheme, HSTS). |
| `SECRET_KEY` | Random secret generated for this deployment; also stored in the owner's password manager. Changing it invalidates sessions. |
| `CREDENTIAL_ENCRYPTION_KEY` | Fernet key for encrypted Razorpay secrets, MFA secrets and recovery codes. Changing it makes stored secrets unreadable. |
| `DATABASE_URL` | Neon PostgreSQL URI (`postgresql://…?sslmode=require&channel_binding=require`). The app converts it to the psycopg driver. |
| `ALLOW_SIGNUP` | `true` — public workspace signup is enabled. |
| `DEMO_MODE` | `false`. |
| `SESSION_COOKIE_SECURE` | `true`. |
| `PROXY_FIX_HOPS` | `1` (one Railway edge proxy hop). |
| `CLIENT_IP_HEADER` | `X-Real-IP` — set by the Railway edge and overwritten if supplied by a client. Verified live on 2026-12-28: sending forged `X-Real-IP` / `X-Forwarded-For` headers still recorded the real client IP in `login_attempts`. |
| `UPLOAD_DIR` | `/var/data/uploads` (persistent volume). |
| `RAILPACK_PYTHON_VERSION` | `3.13.5`. |
| `RAZORPAY_*` | Not set. Razorpay remains disabled globally until test-mode credentials are added deliberately. |

Optional tuning variables are documented in [`.env.example`](../.env.example): `RATE_LIMIT_BACKEND=db`,
`LOGIN_MAX_ATTEMPTS`, `LOGIN_WINDOW_SECONDS`, `LOGIN_ACCOUNT_MAX_ATTEMPTS`, `SIGNUP_MAX_ATTEMPTS`,
`SIGNUP_WINDOW_SECONDS`, `MFA_PENDING_SECONDS`, `MFA_MAX_ATTEMPTS`, `MFA_WINDOW_SECONDS`.

---

## 3. Build and start

`railway.json` in the repository root defines the deployment:

- **Build:** Railpack auto-detects Python and installs `requirements.txt` (runtime dependencies only;
  `pytest` and its dependencies live in `requirements-dev.txt`).
- **Start:** `flask --app run db upgrade && waitress-serve --host=0.0.0.0 --port=${PORT:-8080} --threads=8 run:app`
  - Alembic runs forward migrations at container start (free Railway services do not have a separate
    pre-deploy phase). The migration is idempotent and currently a no-op at head `b2d717e3d155`.
  - Waitress serves on Railway's `PORT` with 8 threads.
- **Health check:** `/healthz` executes `SELECT 1` and returns `{"status":"ok","database":"ok"}` (503 when
  the database is unreachable). `/readyz` is an alias. Neither endpoint requires a session lookup.

Startup logs should show `Context impl PostgresqlImpl`, the Alembic version check, then
`Serving on http://0.0.0.0:8080` followed by `/healthz` 200 entries.

---

## 4. Deploy procedure

The Railway CLI is not on the default PATH; it is at `~/.local/node-v22/bin/railway` (logged in as the
owner's account). Always back up the database first.

```sh
# 1. Fresh, verified backup (dump + checksum + restore-list sanity)
export BIZNOVA_DB_URL="$(cat "$HOME/.config/biznova/neon/main_uri.txt")"
STAMP="$(date +%Y%m%d-%H%M%S)"
OUT="$HOME/Backups/biznova/prod-$STAMP"
mkdir -p "$OUT" && chmod 700 "$OUT"
pg_dump "$BIZNOVA_DB_URL" --format=custom --no-owner --no-privileges --file "$OUT/biznova_prod.dump"
shasum -a 256 "$OUT/biznova_prod.dump" > "$OUT/biznova_prod.dump.sha256"
pg_restore --list "$OUT/biznova_prod.dump" > "$OUT/pg_restore.list"
test -s "$OUT/biznova_prod.dump" && test -s "$OUT/pg_restore.list"

# 2. Tests (from repository root, on disposable SQLite only)
.venv/bin/python -m pytest -q

# 3. Commit, then deploy the repository root
export PATH="$HOME/.local/node-v22/bin:$PATH"
railway up -p 1b6aced5-ec51-487e-859a-4492f476d8f1 -s biznova -e production -d
```

> Do **not** run tests against `DATABASE_URL`/Neon. Tests use disposable SQLite files via `create_app("testing", …)`.

After the deployment reports `SUCCESS`, verify:

```sh
BASE=https://biznova-production.up.railway.app
curl -sS "$BASE/healthz"                      # {"database":"ok","status":"ok"}
curl -sS "$BASE/readyz"
curl -sSI "$BASE/" | grep -iE 'strict-transport|cache-control|content-security|x-frame|x-content|referrer-policy|permissions-policy'
curl -sSI "$BASE/auth/login" | head -20
```

Then check the landing page in a browser: `data-scene-state="live"` on desktop WebGL, no Three.js
requests on `/auth/login`, and working mobile / reduced-motion / no-WebGL fallbacks. Run the local
browser QA scripts before deploying any frontend change:

```sh
.venv/bin/python scripts/browser_qa.py   # 15 functional/overflow checks
.venv/bin/python scripts/visual_qa.py    # 43 visual/interaction/fallback checks
```

Logs: `railway logs` (in the linked workdir `~/.config/biznova/railway-work`) shows request JSON
(no secrets) and startup lines.

---

## 5. Rollback

- **Bad code deploy:** redeploy the previous commit with `railway up`, or roll back the deployment in the
  Railway dashboard. Forward migrations in this release are additive/non-destructive (no schema change in
  the hardening release), so the previous image remains compatible.
- **Never run `flask db downgrade` on production with real data.** The 2.0 downgrade drops 2.0-only tables
  (`payments`, `refunds`, `sales_returns`, `product_images`, `tally_exports`, `inventory_balances`, …).
  Rollback strategy is restore-from-backup into a new Neon branch/database or fix-forward.
- **Database restore:** see [`POSTGRES_BACKUP_SECURITY.md`](POSTGRES_BACKUP_SECURITY.md). Never restore over
  the live database; restore into a fresh Neon branch/database, verify, then repoint `DATABASE_URL`.
- **Do not run `seed-demo` / `reset-demo` on production** (`DEMO_MODE=false` and PostgreSQL guards reject it).

---

## 6. Free-tier limits and operational notes

- **Railway free plan:** limited monthly credit / trial usage and one volume (500 MB); the service may be
  restricted if free credit runs out. Keep the app single-instance; the persistent volume is attached to
  this one service.
- **Neon free plan:** storage/compute quotas and compute autosuspend apply (cold starts add a few hundred ms
  to the first request; `/healthz` wakes the compute). Check the Neon dashboard for current quotas; do not
  enable paid add-ons without owner approval.
- **Connection pool:** the app uses `pool_size=4`, `max_overflow=4`, `pool_timeout=10`, `pool_recycle=240`,
  `pool_pre_ping=True`, and `connect_timeout=10` so Waitress threads stay within Neon's free connection
  allowance and stale connections are recycled.
- **Uploads:** persisted on the Railway volume at `/var/data/uploads`. Only local disk storage is
  implemented. The volume is **not** included in the Neon database dump; back it up separately.
- **Egress/ingress:** Railway terminates HTTPS; `SESSION_COOKIE_SECURE=true` forces the HTTPS scheme for
  URL generation and HSTS.
- **Structured request logging:** JSON lines with request ID, method, path, status, duration; provider
  errors log `payment_provider_error` / `payment_provider_unreachable`; never log secrets.

---

## 7. Owner-only actions (not performed autonomously)

1. **Railway SSH access:** `railway ssh` requires the owner to register an SSH key (CLI returned
   `signup_required`). Until then the `/var/data/uploads` volume cannot be inspected from this machine.
   The product image row `product_images.id=2` (Notebook-A4, tenant 3, product 1, storage key
   `3/107057ad9bb68c96e16dfd09908b9841.jpg`, original filename `Screenshot 2026-12-20 104647.png`,
   60,912 bytes, 576×556, SHA-256 `b29f74bb5c1a508f2090ba8ff0ada6d3fd292feb827e4b5ce4360a02fdf8ba95`)
   has no surviving original in the project, git history, local backups, or home-directory searches.
   **Action:** re-upload the original Notebook-A4 image from the owner's device via the product page, or
   register an SSH key with Railway so the volume can be checked before re-uploading. Do not substitute a
   different image.
2. **Delete legacy Render resources** once the owner is satisfied with Railway + Neon (migration is
   complete, production backup verified): Render web service `biznova` (`srv-dbs8g3c9v7es73c0pqjg`) and
   Render PostgreSQL `biznova-db` (`dpg-dcjl755bedkc7381oun0-a`). These are not used by production.
3. **Rotate exposed credentials:** the earlier Render API key and the Gmail password/2FA credentials that
   were exposed must be rotated in their respective accounts. Do not reuse them.
4. **Razorpay:** Test Mode only. To enable online checkout, the owner must complete merchant KYC in
   Razorpay and either enter Test Mode keys at `/payments/config` (or set `RAZORPAY_*` in Railway), then
   configure the webhook URL `https://biznova-production.up.railway.app/webhooks/razorpay` for events
   `payment.captured`, `payment.authorized`, `payment.failed`, `refund.processed`, `refund.failed`.
   Live mode activation and KYC submissions are owner-only. Automatic reconciliation has **not** been
   verified end-to-end against the real gateway; manual UPI reconciliation is the verified path.
5. **Secrets custody:** store `SECRET_KEY` and `CREDENTIAL_ENCRYPTION_KEY` (and the Neon URI) in the
   owner's password manager. Losing `CREDENTIAL_ENCRYPTION_KEY` makes stored MFA/Razorpay secrets
   unreadable.
6. **Billing/domain:** keep free tiers unless the owner explicitly approves paid upgrades; attach a custom
   domain in Railway only if the owner supplies one.

---

## 8. Release verification log — 2026-12-28

| Check | Result |
| --- | --- |
| Fresh production backup | `~/Backups/biznova/final-audit-20261228-170142` — `biznova_prod.dump` 130,312 bytes, `.sha256` recorded, `pg_restore.list` 319 entries, `latest` symlink updated |
| Production DB (read-only) | PostgreSQL 18.7, Alembic `b2d717e3d155`, 27 tables, 3 connections, 11 MB |
| Production env audit | `BIZNOVA_ENV=production`, `ALLOW_SIGNUP=true`, `DEMO_MODE=false`, `SESSION_COOKIE_SECURE=true`, `CLIENT_IP_HEADER=X-Real-IP`, `PROXY_FIX_HOPS=1`, `UPLOAD_DIR=/var/data/uploads`, `RAILWAY_VOLUME_MOUNT_PATH=/var/data`, `RAILPACK_PYTHON_VERSION=3.13.5`; `SECRET_KEY`/`CREDENTIAL_ENCRYPTION_KEY` set; no Razorpay env vars |
| Live header checks | CSP (`script-src 'self'; style-src 'self'`), HSTS, `X-Content-Type-Options`, `X-Frame-Options: DENY`, `Referrer-Policy: same-origin`, `Permissions-Policy`, `Cache-Control: no-store` on HTML/health; static CSS/JS gzip + ETag |
| Client-IP spoof test | Forged `X-Real-IP: 203.0.113.250` / `X-Forwarded-For: 203.0.113.251` on live login recorded the real client IP (`103.207.8.116`) in `login_attempts`; headers cannot spoof throttling |
| Landing / auth pages | `/`, `/auth/login`, `/auth/signup` return 200; landing reaches `data-scene-state="live"` on desktop WebGL; `/auth/login` makes no Three.js/scene requests; mobile and reduced-motion fallbacks verified |
| Test suite | `195 passed` (pytest, disposable SQLite) |
| Browser QA | See final release report / `artifacts/` (rerun before release) |
