# BizNova 2.0

**Live production:** <https://biznova-production.up.railway.app> — Flask/Waitress on Railway (free plan) + Neon PostgreSQL (free plan) + Railway persistent volume for product images. The older Render demo (`https://biznova-k4te.onrender.com`) is a legacy deployment awaiting owner cleanup.

BizNova is a Flask + SQLAlchemy business ledger for Indian small businesses: multi-workspace tenancy with branches and role-based access, GST-ready catalog and invoicing, full/partial sales returns with credit notes, manual UPI reconciliation with dynamic invoice QR codes and UTR-based full/partial/multiple payment recording (plus an optional real Razorpay adapter), cash payment management with a cash book, GST working papers, Tally-friendly exports, product images, deterministic business insights, and an optional read-only AI business assistant. The landing page and dashboard include an optional, lazily loaded Three.js experience with CSS/SVG fallbacks for mobile, low-end devices, reduced motion, no-WebGL, runtime failures and no-JS.

> **Scope and honesty notes**
> - BizNova prepares GST working papers (GSTR-1 / GSTR-3B views and JSON/CSV exports). It **does not file returns** with GSTN and is not a substitute for a tax professional.
> - Tally exports are generated in Tally's XML/ENVELOPE format plus XLSX/CSV. Validate the import against **your** TallyPrime release before relying on it.
> - Manual UPI reconciliation is staff-verified: generate an invoice-specific UPI QR (UPI ID, payee name, invoice number and exact amount), collect in Google Pay or any UPI app, check the real bank/GPay credit, then record the UTR, received amount and payment date. A QR scan, customer claim or uploaded proof never marks an invoice paid; there is no screenshot/proof upload workflow. Only staff with payment reconciliation permission can reconcile; duplicate UTRs and excess payments are rejected, partial/multiple credits are supported, and every reconciliation is audited. BizNova does not connect to banks or automatically detect UPI credits.
> - Razorpay online checkout uses real HTTP APIs, checkout signature verification and webhook HMAC verification only when **you** configure valid Razorpay credentials. Without credentials, Razorpay initiation is disabled; manual UPI reconciliation remains available. No payment is ever marked successful from browser-side data alone. Production currently runs with Razorpay **disabled** (Test Mode only if the owner configures keys); automatic gateway reconciliation has not been verified end-to-end against a live merchant account.
> - AI insights are deterministic calculations over your recorded data (trends, top sellers, low stock, outstanding invoices, returns rate, GST estimate). No external AI provider is needed for them.
> - Cash payments are real captured `CASH` payment rows tied to an invoice and recorded by authorised staff after counting the cash. They support full, partial and multiple receipts, reject overpayment and future dates, and are idempotent on retry. Cash-book totals, cash-vs-UPI breakdowns and cash history come **only** from recorded payments, never from invoice totals or digital receipts. Cash pending is zero because cash is only counted once recorded. Cash refunds require a manual refund reference.
> - The AI business assistant is **read-only**: it never creates, edits, voids, refunds or marks anything paid. Data answers are computed from your workspace's records; app guidance follows the real UI; external market trends are reported as unavailable. Free-form answers require an owner-configured server-side `AI_API_KEY` (optional `AI_MODEL`, `AI_BASE_URL` for an OpenAI-compatible endpoint). When configured, only a compact sanitised aggregate snapshot (no customer names, GSTINs, phone numbers or secrets) is sent. With no key, data and guide answers still work and other questions get a clear configuration notice. Voice input/speech output use the browser's Web Speech API where available, with text chat always available.
> - Product images are stored on local disk (`UPLOAD_DIR`). In production this is the Railway persistent volume mounted at `/var/data` (`UPLOAD_DIR=/var/data/uploads`), which survives restarts/redeploys. S3-compatible storage is **not implemented**. Back up the volume separately from the Neon database dump.

## Quick start (local)

Requires Python 3.11+ (verified locally on 3.14.8).

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt   # runtime deps + pytest (use requirements.txt for runtime only)
cp .env.example .env
python -c "import secrets; print(secrets.token_hex(32))"
```

Paste the generated value into `.env` as `SECRET_KEY`. Leave `DATABASE_URL=` blank for local SQLite (`instance/biznova.sqlite`), keep `BIZNOVA_ENV=development` and `SESSION_COOKIE_SECURE=false` for plain local HTTP. Then:

```sh
python -m flask --app run db upgrade
python -m flask --app run create-owner
python -m flask --app run run --host 127.0.0.1 --port 5001
```

Open <http://127.0.0.1:5001>. `create-owner` creates an owner in the default workspace (no default credentials). Alternatively, visit `/auth/signup` to create a new workspace with its own owner, default branch and settings. Set `ALLOW_SIGNUP=false` in `.env` to disable public self-service signup.

Windows PowerShell equivalents:

```powershell
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements-dev.txt
Copy-Item .env.example .env
python -m flask --app run db upgrade
python -m flask --app run create-owner
python -m flask --app run run --host 127.0.0.1 --port 5001
```

For a local Waitress server:

```sh
waitress-serve --host=127.0.0.1 --port=5001 run:app
```

Never bind a real business database to a public address without HTTPS and the production checklist below.

## Feature overview

| Area | What exists | Notes / limits |
| --- | --- | --- |
| Workspaces & branches | Public signup creates an isolated workspace, owner, default branch and settings. Owners can invite/add team members and manage branches. Every core record carries `tenant_id` (and `branch_id` where relevant); all queries are tenant-scoped. | The initial migration backfills legacy single-workspace data into tenant 1 / branch 1. |
| Roles | `owner`, `manager`, `accountant`, `cashier`, `inventory_manager` with permission checks on sensitive routes (users, branch management, voids, refunds, exports, settings). | Enforced server-side in blueprints/services. |
| Auth & security | Argon2id password hashing (legacy hashes upgrade on successful login), TOTP MFA with QR + single-use recovery codes, expiring pending-MFA challenges with rate-limited code attempts, DB-backed login/signup throttling (per-IP and per-username buckets), CSRF protection, strict same-origin CSP, security headers, safe `next` and `Referer` redirects, tenant-checked `no-store` media delivery, service-level RBAC guards. | CSP uses `script-src 'self'; style-src 'self'` with no `unsafe-inline`. Theme bootstrap is `static/js/theme-init.js`; keep new templates free of inline scripts, styles and event handlers (enforced by `tests/test_csp.py`). Password policy (12–128 chars, upper/lower/digit/symbol) is identical for signup, team creation and password change. |
| Catalog | Barcode, HSN/SAC, GST rate, tax-inclusive pricing, variants (own SKU/barcode/price/GST override), category search, archive/restore, product images. | Images: JPEG/PNG/WEBP up to 5 MB, Pillow re-encode to JPEG (strips metadata, capped dimensions), thumbnail, SHA-256, max 8 per product, tenant-checked URLs. Local disk storage only. |
| Sales & purchases | Exact integer paise, discounts, GST split (CGST/SGST/IGST based on place of supply vs branch state), invoice numbering, whole-unit stock with ledger and optimistic checks, idempotent retries, void with compensating stock. | Branch stock is tracked through `inventory_balances` alongside tenant stock totals in `products.current_stock`. |
| Sales returns | Full/partial quantity returns against a completed invoice, cumulative-proportion GST reversal, credit note numbering (`CN-FY-000001`), stock restoration, refund status tracking. | Returned quantity cannot exceed sold minus previously returned. |
| Payments | Dedicated manual reconciliation dashboard `/payments` (metrics, invoice/customer/UTR search, date/status filters, reconciliation history), dynamic per-invoice UPI QR page with PNG download and copy-UPI-ID, authorized UTR reconciliation for full/partial/multiple payments with excess and duplicate-UTR rejection, audit trail, and optional Razorpay adapter (order creation, UPI QR, checkout signature verify, tenant-bound webhook HMAC verify with idempotent event log, refunds). | Manual UPI config under `/payments/config` (`upi_vpa`, `payee_name`, provider `manual`). Razorpay can be configured per workspace or globally via `RAZORPAY_*` env for tenant 1. Unconfigured = disabled. A tenant's webhook secret only authenticates events referencing that tenant's payments/refunds; capture is idempotent even after partial/full refunds. |
| Cash payments | Payment-method selector on the sale form (Cash, UPI, Razorpay, Card/bank/other). Record cash against unpaid or partly paid invoices at `/payments/sales/<id>/cash`; each saved receipt is a captured `CASH` payment with a unique `CASH-<tenant>-<id>` reference, invoice balance update, audit event and Tally cash-ledger routing. Cash book at `/payments/cash`: today/week/month cash totals, cash-vs-UPI-vs-other breakdown, open invoice balance, and searchable/filterable history with transaction ID, invoice, customer, amount, date/time, recording user and status. | Uses the existing `Payment` table (no migration). Reuses UPI/Razorpay workflows untouched. Cash refunds require a manual reference. Voiding an invoice with recorded payments is refused until payments are reversed or removed. |
| AI business assistant | Optional floating bottom-right chat/voice panel on authorised workspace pages (`assistant.view`). Answers sales revenue, collections, cash, cash flow, purchases, expenses, estimated operating surplus, outstanding invoices, stock (in/low/out), top products, GST estimate, returns and own sales trend from real tenant-scoped records; explains real app workflows; refuses record-changing requests with guidance. Text chat, microphone speech-to-text, spoken answers (toggle) with browser permission/unsupported fallbacks. | Read-only by design. No key = data/guide answers only, with a clear configuration message. Free-form AI answers call an OpenAI-compatible `/chat/completions` endpoint only when `AI_API_KEY` is set server-side; key is never sent to the browser. Rate-limited per user+IP, CSRF-protected, JSON endpoints. No external market/competitor data. |
| GST reports | `/gst`: GSTR-1 (B2B/B2C/HSN/credit notes/voided warnings), GSTR-3B (outward net of returns, eligible/ineligible ITC, head-wise set-off, closing ITC), notes register, JSON/CSV preparation exports. | Preparation only; no GSTN filing. |
| Tally export | `/tally`: sales, purchases, receipts, payments, credit notes, journals, masters and GST summary; XML (Tally ENVELOPE/IMPORTDATA/TALLYMESSAGE), XLSX, CSV; ledger mappings; preview; SHA-256 duplicate detection; export history. | Validate import in your TallyPrime version. |
| Insights | `/insights`: 30-day revenue trend vs prior period, top seller, low-stock list, outstanding invoices, returns rate, month-to-date GST estimate, pending payments. | Deterministic; no external AI calls. |
| Reports & expenses | Existing period reports, dashboard (now with highlights), CSV exports with formula-injection protection, expenses create/edit/void. | Recorded cash flow = sales revenue − purchase spending − expenses; it is not profit. |

## Configuration

Copy `.env.example` to `.env`. Important variables:

| Key | Meaning |
| --- | --- |
| `SECRET_KEY` | Random session/CSRF secret. Missing or `replace-with…` values are rejected at startup. |
| `BIZNOVA_ENV` | `development`, `testing` or `production`. Production forces secure cookies. |
| `DEMO_MODE` | Enables guarded demo commands only (`seed-demo`, `reset-demo`) and selects the demo SQLite filename. Keep `false` for real data. |
| `ALLOW_SIGNUP` | `true` shows the public workspace signup page; set `false` to disable new workspace creation. |
| `DATABASE_URL` | Blank = local SQLite. PostgreSQL URLs are converted to the psycopg driver (`postgresql+psycopg://`). |
| `SESSION_COOKIE_SECURE` | Must be `true` behind HTTPS; `false` is only for loopback HTTP development. |
| `PROXY_FIX_HOPS` | Number of trusted reverse-proxy hops for scheme/host (use `1` on Railway; Render used `1` as well). |
| `CLIENT_IP_HEADER` | Authoritative client-IP header from the edge proxy (`X-Real-IP` on Railway; `CF-Connecting-IP` on legacy Render). Trusted from loopback or when `PROXY_FIX_HOPS > 0`; used for rate limits and audit logs. |
| `RATE_LIMIT_BACKEND` | `db` (default; shared through SQL) or `memory` (single process only; not recommended for production). |
| `LOGIN_MAX_ATTEMPTS`, `LOGIN_WINDOW_SECONDS` | Login attempt limit per client IP and sliding window (default `5` per `600` seconds). Successful login clears the bucket. |
| `LOGIN_ACCOUNT_MAX_ATTEMPTS` | Second login bucket per username across all IPs (default `10` per `LOGIN_WINDOW_SECONDS`) to slow distributed guessing. |
| `SIGNUP_MAX_ATTEMPTS`, `SIGNUP_WINDOW_SECONDS` | Signup attempt limit per client IP and sliding window (default `10` per `3600` seconds). Every signup POST counts, including successful registrations; successful signup never clears the login bucket. |
| `MFA_PENDING_SECONDS`, `MFA_MAX_ATTEMPTS`, `MFA_WINDOW_SECONDS` | Lifetime of a pending password-verified MFA challenge (default `300` s) and verification-attempt limit (default `5` per `300` s). |
| `CREDENTIAL_ENCRYPTION_KEY` | Fernet key used to encrypt Razorpay secrets, MFA secrets and recovery codes. Generate with `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`. If blank, a key is derived from `SECRET_KEY`; changing either makes stored secrets unreadable. |
| `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET`, `RAZORPAY_WEBHOOK_SECRET` | Optional global Razorpay credentials used as fallback for tenant 1 when enabled. Per-workspace encrypted config under `/payments/config` takes precedence. Not set in the current production environment. |
| `UPLOAD_DIR` | Local directory for product image files. Defaults to `instance/uploads`; production uses `/var/data/uploads` on the Railway volume. |
| `AI_ASSISTANT_ENABLED` | `true` (default) shows the assistant panel and endpoints; `false` disables the assistant (chat returns `503`, panel shows a disabled notice). |
| `AI_PROVIDER`, `AI_API_KEY`, `AI_MODEL`, `AI_BASE_URL` | Optional server-side OpenAI-compatible provider for free-form AI answers. `AI_API_KEY` blank = no external calls (data/guide answers still work). Defaults: `openai-compatible`, `gpt-4o-mini`, `https://api.openai.com/v1`. Legacy `AI_PROVIDER_API_KEY` / `AI_PROVIDER_URL` are read as fallbacks. Never expose these to the browser. |
| `AI_TIMEOUT_SECONDS` | Provider request timeout in seconds (default `20`, clamped 5–60). |
| `ASSISTANT_RATE_LIMIT`, `ASSISTANT_RATE_WINDOW_SECONDS` | Assistant chat requests allowed per user+IP per sliding window (default `30` per `60` s). |

See [`docs/CASH_PAYMENTS_AI_ASSISTANT.md`](docs/CASH_PAYMENTS_AI_ASSISTANT.md) for the cash and assistant workflows, configuration steps, limitations and rollback.

Existing `.env` files should be extended from `.env.example`; do not commit `.env` or `instance/`.

## Testing

```sh
.venv/bin/python -m pytest -q
```

Install test tools with `requirements-dev.txt` (pytest is not a production dependency). The suite covers 244 tests: tenancy isolation/IDOR, RBAC and service-layer permission guards, signup/team/branches, signup/login throttling, account-level login bucket and cooldown, GST math and reports, returns/credit notes, manual UPI reconciliation (QR, dashboard filters, full/partial/multiple payments, duplicate UTR, excess detection, permissions, audit, reports/Tally updates), cash payments (sale-form cash capture, partial/multiple receipts, idempotent retries including full settlement, validation, cash book analytics/history, refunds, void refusal, RBAC and tenant isolation, Tally cash ledger), the read-only AI assistant (auth/CSRF/RBAC, missing key and disabled notices, provider success/failure/error handling with sanitised snapshot, real-data analytics, stock status distinctions, action refusal with no DB mutation, app guide route accuracy, market unavailability, rate limit, no secret leakage), payment service/webhooks (including cross-tenant webhook-secret rejection and refunded-capture replay protection), Tally export formats/validation/duplicates, product image pipeline, MFA/TOTP (including pending-challenge expiry and code rate limiting), strict CSP, insights, CLI guards, concurrency and exports. Tests create disposable SQLite databases via fixtures and never touch your configured business database.

Latest recorded local run (macOS, Python 3.14.8, 2026-12-29): **244 passed**. PostgreSQL smoke tests (disposable Docker containers) verified fresh migrations, health checks, signup throttling/cooldown and rendering of all major pages; production Neon was checked read-only (PostgreSQL 18.7, Alembic `b2d717e3d155`, 27 tables).

### Optional browser QA

```sh
.venv/bin/python -m pip install -r requirements-browser.txt
.venv/bin/python -m playwright install chromium
.venv/bin/python scripts/browser_qa.py   # 15 functional/overflow checks
.venv/bin/python scripts/visual_qa.py    # 43 visual/interaction/3D fallback checks
```

Both scripts start a temporary server on a disposable SQLite database and write screenshots/results to `artifacts/` only when the run completes. Re-run them after frontend changes.

## Maintenance commands

SQLite-only commands (they refuse PostgreSQL databases):

```sh
mkdir backups
python -m flask --app run backup backups/biznova-first-backup.sqlite
python -m flask --app run reconcile-stock
```

Demo-only commands require `DEMO_MODE=true` and the canonical filename `biznova_demo.sqlite`:

```sh
python -m flask --app run seed-demo
python -m flask --app run reset-demo --confirm RESET-DEMO
```

`create-owner` uses the same cross-dialect write lock as services and creates an owner in the default workspace (tenant 1). It refuses if tenant 1 already has an owner; use `/auth/signup` for additional workspaces.

## Deployment

Production runs on **Railway (free plan) + Neon PostgreSQL (free plan)**:

- **Web:** Railway project `alert-comfort`, service `biznova`, environment `production` — <https://biznova-production.up.railway.app>. [`railway.json`](railway.json) defines the Railpack build and the start command `flask --app run db upgrade && waitress-serve --host=0.0.0.0 --port=${PORT:-8080} --threads=8 run:app`. Health check: `/healthz` (DB ping); `/readyz` is an alias.
- **Database:** Neon PostgreSQL `biznova_db` on branch `main` (Alembic head `b2d717e3d155`, 27 tables). `DATABASE_URL` uses `sslmode=require&channel_binding=require`.
- **Uploads:** Railway persistent volume `biznova-volume` mounted at `/var/data`, with `UPLOAD_DIR=/var/data/uploads`.
- **Deploy:** create a verified backup first, then from the repository root:
  `railway up -p 1b6aced5-ec51-487e-859a-4492f476d8f1 -s biznova -e production -d`
  (Railway CLI at `~/.local/node-v22/bin/railway`).
- **Runbook:** [`docs/DEPLOYMENT_RAILWAY_NEON.md`](docs/DEPLOYMENT_RAILWAY_NEON.md) covers topology, environment variables, deploy/verify steps, rollback, free-tier limits and owner-only actions.
- **Backup/restore/security:** [`docs/POSTGRES_BACKUP_SECURITY.md`](docs/POSTGRES_BACKUP_SECURITY.md) covers Neon `pg_dump` backups, restore-into-new-branch testing, Railway volume archiving and the security checklist.
- **Legacy Render:** [`render.yaml`](render.yaml) and [`docs/DEPLOYMENT_RENDER.md`](docs/DEPLOYMENT_RENDER.md) document the earlier free Render deployment (no persistent disk, ephemeral uploads). Those Render resources still exist and must be deleted by the owner once satisfied with Railway + Neon.
- The original single-owner operator guide remains in [`docs/guide.md`](docs/guide.md); where it differs from this README (multi-workspace roles, PostgreSQL, `/healthz`), this README and the deployment docs take precedence.

## Known limitations

- Product image storage is local disk only (the Railway volume in production); for multi-instance or object storage you would need shared storage or a future storage adapter. The volume is not included in the Neon database dump and must be backed up separately.
- **Missing product image:** `Notebook-A4` (product 1, tenant 3) references image row `id=2` whose original file (`Screenshot 2026-12-20 104647.png`, 60,912 bytes, 576×556) was lost on the earlier Render ephemeral disk. No original survives locally; it should be re-uploaded by the owner from their device (never substituted with a different image). Railway volume inspection is pending owner SSH-key registration.
- TallyPrime import compatibility has not been tested against a live TallyPrime installation; treat exports as working papers until verified in your environment.
- Razorpay is currently **disabled** in production (no credentials configured). Test-mode/live checkout and automatic gateway reconciliation have not been verified end-to-end; manual UPI reconciliation is the tested path. Live mode requires the owner's Razorpay KYC and explicit approval.
- Manual UPI reconciliation relies on staff checking the bank/GPay statement and entering the real UTR; it is intentionally not an automatic bank-feed integration.
- Free-tier hosting limits apply on Railway (trial/free credit, 500 MB volume) and Neon (storage/compute quotas, compute autosuspend adds cold-start latency). Uptime is not guaranteed by the free tiers.
- CSP is strict (`script-src 'self'; style-src 'self'`, no `unsafe-inline`); new templates must stay free of inline scripts, styles and event handlers. The theme bootstrap is externalized to `static/js/theme-init.js`, and `tests/test_csp.py` enforces template compliance.
- PostgreSQL advisory locks serialize write transactions per tenant (per database); SQLite uses `BEGIN IMMEDIATE`, so SQLite remains single-writer.
- Quantities are whole units; money is exact integer paise.
- `docs/guide.md`'s legacy SQLite restore steps apply to SQLite files; use PostgreSQL tooling for production databases.
