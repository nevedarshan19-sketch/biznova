# BizNova 2.0 — Render Production Deployment Runbook (Legacy)

> **Legacy document.** Production has migrated to Railway + Neon. See
> [`DEPLOYMENT_RAILWAY_NEON.md`](DEPLOYMENT_RAILWAY_NEON.md) for the current runbook. The Render services
> listed below are unused and await owner deletion; keep this file only as historical reference.

**Status:** BizNova 2.0 is committed and pushed (`350514d`). The first deploy attempt
failed because Render ran the old free-service settings (demo SQLite, no migrations).
`render.yaml` has been simplified to the free-tier structure Render accepts; sync the
Blueprint in the Render dashboard to apply it. See section 4.

> **Stop gate:** Do not commit, push, sync a Render Blueprint or deploy until the user has reviewed this checklist and given explicit approval (including answers to the decisions in section 2).

---

## 1. What has been verified locally

| Check | Result |
| --- | --- |
| Test suite `./.venv/bin/python -m pytest -q` | **178 passed** on macOS, Python 3.14.8 |
| Fresh SQLite `flask db upgrade` from empty DB | Passed; `flask db check` reports *No new upgrade operations detected.* |
| Existing SQLite database upgrade (`deploy/biznova_demo.sqlite` copy) | Passed; legacy rows preserved, backfilled to tenant 1 / branch 1, discount allocation balances to the paisa, `PRAGMA foreign_key_check` clean |
| SQLite downgrade to base and re-upgrade | Passed on the copied legacy DB |
| PostgreSQL 16 (Docker container, local) fresh `flask db upgrade` | Passed; `flask db check` reports *No new upgrade operations detected.* |
| PostgreSQL 16 legacy upgrade from base revision with representative legacy data | Passed; tenant/branch/settings/users/purchases/expenses/stock backfilled correctly, sale discount split 1250 + 1250 paise, total 27500 matches |
| PostgreSQL 16 downgrade to base and re-upgrade | Passed |
| PostgreSQL 16 `create-owner` (twice, second refused), login, and GET of `/`, `/products`, `/sales`, `/purchases`, `/expenses`, `/returns`, `/payments`, `/gst`, `/gst?tab=gstr1`, `/tally`, `/insights`, `/team`, `/branches`, `/reports`, `/settings`, product detail, sale detail | Passed (HTTPS-style production config with CSRF disabled in the script only) |
| PostgreSQL 16 tax-inclusive sale smoke | Passed: taxable 11800 + CGST 1062 + SGST 1062 = 13924 paise, invoice `INV-2627-000001` |
| Secrets check | `.env` and `instance/` are gitignored; not staged or printed in docs |

**Not yet verified (needs external accounts / your environment):**

- Live Razorpay test-mode order, checkout signature, webhook delivery and refund against your merchant account.
- Importing Tally XML/XLSX into your specific TallyPrime release.
- Live Render build/deploy, managed PostgreSQL connection, upload persistence across restarts and custom domain/DNS.
- Browser QA of the new 2.0 pages on Render (automated browser script was built for the baseline UI and has not been re-run against the new screens).

---

## 2. Decisions required from the user before approval

1. **Approval to commit and push** all uncommitted BizNova 2.0 changes in `BizNova/` to `origin/main` (`https://github.com/nevedarshan19-sketch/biznova.git`).
2. **Deployment target:**
   - **Option A (update existing service) — applied:** `render.yaml` uses the service name `biznova` (the same service name as the current free demo) on the **free** plan with a **free PostgreSQL** database (`biznova-db`) and no persistent disk. Syncing the Blueprint in Render updates the existing service, stops using `deploy/biznova_demo.sqlite`, runs `flask --app run db upgrade` at start-up and serves from PostgreSQL. The existing `https://biznova-k4te.onrender.com` address should be retained.
   - **Option B (separate new service):** create a new Render Blueprint/service (for example `biznova-prod`) from the same repo while leaving the existing free demo running. This needs a deliberate change to the blueprint/service name before push, or a separate repo/branch.
   - **Option C (stay local):** commit locally only; no push/deploy yet.
3. **Plan/tier note:** the free blueprint avoids billing, but free Render services cannot attach a disk or use `preDeployCommand`, sleep after inactivity, and free PostgreSQL instances expire (Render's free Postgres currently expires after 30 days). Product images therefore live on the instance's ephemeral filesystem and are lost on spin-down/redeploy. For real business data, upgrade the web service to Starter, attach a 5 GB disk at `/var/data` with `UPLOAD_DIR=/var/data/uploads`, move migrations to `preDeployCommand: flask --app run db upgrade`, and upgrade `biznova-db` to a paid plan. Only change `plan`/add the disk after confirming billing in Render.
4. **Signup policy:** keep `ALLOW_SIGNUP=true` (anyone can create a workspace from `/auth/signup`) or set `false` and create the first owner via Render Shell (`flask --app run create-owner`) or sign up once and then disable. Confirm which one.
5. **Custom domain:** production keeps Render's `onrender.com` HTTPS URL unless you provide the exact `.cv` domain and confirm DNS access. No domain/DNS values are guessed here.
6. **Razorpay:** confirm whether you will provide test/live keys via Render environment variables or via the in-app `/payments/config` screen after deployment. Webhook URL to configure in Razorpay: `https://<your-host>/webhooks/razorpay`; subscribe to `payment.captured`, `payment.authorized`, `payment.failed`, `refund.processed`, `refund.failed`. Start in test mode.
7. **TallyPrime:** confirm your TallyPrime release/version so import instructions can be validated against it.

---

## 3. Pre-deploy checklist (after approval)

### Repository hygiene

- [ ] `git status` reviewed; only intended source/docs/tests/migration files staged.
- [ ] Confirm `.env`, `instance/`, `*.sqlite`, `artifacts/` and any backups are **not** staged or committed.
- [ ] Confirm no hardcoded Razorpay keys, webhook secrets, `SECRET_KEY` or `CREDENTIAL_ENCRYPTION_KEY` in the diff.
- [ ] Run full tests once more: `./.venv/bin/python -m pytest -q` → expect 178 passed.
- [ ] Optionally run browser QA and review `artifacts/browser-results.json`.

### Render blueprint settings (`render.yaml`)

- [ ] `databases`: `biznova-db`, `plan: free` (free PostgreSQL; expires per Render's free-tier terms).
- [ ] Web service `biznova`, `runtime: python`, `plan: free`, no `disk:` (free instances cannot attach disks).
- [ ] `buildCommand: pip install -r requirements.txt`.
- [ ] `startCommand: flask --app run db upgrade && waitress-serve --host=0.0.0.0 --port=$PORT --threads=8 run:app` (free instances cannot use `preDeployCommand`, so Alembic runs at start-up; free services run one instance).
- [ ] `healthCheckPath: /healthz` (JSON liveness/readiness with `SELECT 1`).
- [ ] Environment: `PYTHON_VERSION=3.13.5`, `BIZNOVA_ENV=production`, `SESSION_COOKIE_SECURE=true`, `DEMO_MODE=false`, `ALLOW_SIGNUP=<chosen>`, `PROXY_FIX_HOPS=1`, `CLIENT_IP_HEADER=CF-Connecting-IP` (Cloudflare edge header forwarded by Render), generated `SECRET_KEY`, generated `CREDENTIAL_ENCRYPTION_KEY`, `DATABASE_URL` from `biznova-db` connection string. `UPLOAD_DIR` is left unset, so uploads go to `instance/uploads` on the ephemeral filesystem.
- [ ] Razorpay env vars added only if using global credentials (mark as secret / `sync: false` in Render; never commit values).
- [ ] Confirm whether any old persistent env override on the existing service (e.g. `DEMO_MODE=true` or old `startCommand`) conflicts with the blueprint; remove obsolete env vars in the Render dashboard.
- [ ] When upgrading to a paid tier later: set web `plan: starter`, add disk `biznova-uploads` at `/var/data` (`sizeGB: 5`), set `UPLOAD_DIR=/var/data/uploads`, move the migration command to `preDeployCommand`, and upgrade `biznova-db` to `basic-256mb`.

### Before hitting deploy

- [ ] Approve and create a PostgreSQL backup or confirm the database is fresh (no existing production data to lose).
- [ ] Know the migration behaviour: `b2d717e3d155` is additive except for constraint replacement; **downgrade drops 2.0-only tables and data**. Rollback strategy for production is restore-from-backup or fix-forward, not downgrade with real data.
- [ ] Confirm existing Render service state and whether Blueprint auto-sync triggers on push.
- [ ] Approve the exact commit message and push target.

---

## 4. Deployment steps (run only after explicit approval)

1. `git add` the intended files, `git commit` with a clear message, `git push origin main`.
2. In Render: open the Blueprint and click **Sync/Apply** (the failed auto-deploy did not apply `render.yaml`, so the service was still running the old demo config). Watch the deploy log:
   - build succeeds with Python 3.13.5 and all pinned packages;
   - start command executes `flask --app run db upgrade` and reaches head `b2d717e3d155`;
   - service starts with Waitress and passes `/healthz`.
3. Verify from a terminal:
   ```sh
   curl -sS https://<host>/healthz
   # expect: {"status":"ok","database":"ok"}
   curl -sSI https://<host>/auth/login | grep -iE 'strict-transport|cache-control|x-frame|x-content|content-security'
   ```
4. Open the site in a browser:
   - sign in or create the first workspace owner;
   - create a product with HSN, GST rate, image; confirm thumbnail on `/products` and `/products/<id>`;
   - record a purchase, then a tax-inclusive sale; confirm invoice number and tax split on the sale detail;
   - record a partial return; confirm credit note and stock restoration;
   - visit `/gst` (GSTR-1 / GSTR-3B views), `/tally` (preview + XLSX/CSV/XML export), `/payments`, `/payments/reconciliation` and `/payments/config`, `/insights`, `/team`, `/branches`;
   - confirm theme is light by default, sidebar is navy, accents are emerald, pages render at mobile/desktop widths.
5. Payment setup (if approved):
   - Manual UPI: add and enable the UPI ID and payee name in `/payments/config`; open an unpaid invoice's UPI QR page (`/payments/sales/<id>/qr`), confirm the QR includes UPI ID, payee name, invoice number and exact amount, and test download/copy. After a real bank/GPay credit, reconcile it from `/payments` with the UTR, amount and payment date; confirm full/partial balances, history and that duplicate UTR/excess amounts are rejected.
   - Razorpay (optional): enter test keys in `/payments/config` or env, configure webhook URL + secret in Razorpay dashboard, make a test payment, confirm webhook log/status in `/payments`, test a refund, then switch to live keys only after test mode passes.
6. Image check (free tier): upload a product image and confirm the thumbnail shows on `/products` and loads via `/products/media/<id>/thumb`. Note that the free instance has no persistent disk and uploads are lost on redeploy/spin-down; after upgrading to a paid plan with a disk, restart the service and confirm the image still loads.
7. Security checks: HTTPS redirect/HSTS present, session cookie `Secure`/`HttpOnly`/`SameSite=Lax`, login rate limiting triggers after repeated failures, cross-workspace access returns 404/403 (create a second workspace to verify), `ALLOW_SIGNUP` policy matches decision.
8. Set up PostgreSQL backups (Render dashboard backups or scheduled `pg_dump`, see `docs/POSTGRES_BACKUP_SECURITY.md`) and test a restore into a disposable database.

---

## 5. Rollback and post-deploy operations

- **Bad deploy:** use Render's deploy history to roll back the web service. If the new code ran a forward migration, roll back to the previous app image only if schema changes are backward compatible; otherwise restore the database backup into a new database and point `DATABASE_URL` at it.
- **Do not** run `flask db downgrade` against production data: the 2.0 downgrade intentionally drops 2.0-only tables (`payments`, `refunds`, `sales_returns`, `product_images`, `tally_exports`, `inventory_balances`, etc.) and would destroy business records.
- **Do not** run `seed-demo` or `reset-demo` on production (`DEMO_MODE=false`, PostgreSQL-backed so the SQLite filename guard also refuses).
- **Logs:** Render captures INFO request logs with `request_id`, path, status and duration; health failures log `health_failed`; provider failures log `payment_provider_error` / `payment_provider_unreachable`.
- **Backups:** schedule regular PostgreSQL backups and keep at least one tested restore; see `docs/POSTGRES_BACKUP_SECURITY.md`.
- **After deploying a custom `.cv` domain** (only if user supplies it): add the domain in Render, configure DNS records exactly as Render instructs, verify HTTPS/HSTS and update the Razorpay webhook URL.

---

## 6. Signs that deployment must be paused

- Render build fails on new packages (`argon2-cffi`, `cryptography`, `Pillow`, `openpyxl`, `psycopg[binary]`, `qrcode`).
- `flask --app run db upgrade` migration error on managed PostgreSQL (inspect error; do not force).
- `/healthz` returns 503 (`database: unavailable`) or DB connection uses the wrong driver/URL.
- Secrets appear in build logs or repository diff.
- Any billing/plan confirmation unanswered.
