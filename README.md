# BizNova 2.0 + Commercial 1.0

**Live production:** <https://biznova-production.up.railway.app> — Flask/Waitress on Railway (free plan) + Neon PostgreSQL (free plan) + Railway persistent volume for product images. The older Render demo (`https://biznova-k4te.onrender.com`) is a legacy deployment awaiting owner cleanup.

**Current production release (2026-12-31):** Commercial 1.0 + Universal AI 3.0 + zero-cost browser voice is live on Railway deployment `ed16edbd-7aeb-4969-bc08-a50cd12df7a3`; production Neon is at Alembic `a7c4d9e2b6f1` with 40 tables, and the read-only production health check passes 34/34 checks. The deployment was performed from commit `67d4c0b` via the owner-authorised Railway CLI fallback; the GitHub Actions workflows still need the owner activation steps below.

BizNova is a Flask + SQLAlchemy multi-tenant business ledger for Indian small businesses: isolated workspaces with branches and role-based access, GST-ready catalog and invoicing, full/partial sales returns with credit notes, manual UPI reconciliation with dynamic invoice QR codes and UTR-based full/partial/multiple payment recording (plus an optional real Razorpay adapter), cash payment management with a cash book, GST working papers, Tally-friendly exports, product images, deterministic business insights, an optional read-only AI business assistant, and a Commercial 1.0 subscription layer (60-day tenant free trial, Starter/Professional/Business monthly plans, backend feature entitlements, business-type onboarding, in-app notifications, and a separate platform console). The landing page and dashboard include an optional, lazily loaded Three.js experience with CSS/SVG fallbacks for mobile, low-end devices, reduced motion, no-WebGL, runtime failures and no-JS.

> **Scope and honesty notes**
> - BizNova prepares GST working papers (GSTR-1 / GSTR-3B views and JSON/CSV exports). It **does not file returns** with GSTN and is not a substitute for a tax professional.
> - Tally exports are generated in Tally's XML/ENVELOPE format plus XLSX/CSV. Validate the import against **your** TallyPrime release before relying on it.
> - Manual UPI reconciliation is staff-verified: generate an invoice-specific UPI QR (UPI ID, payee name, invoice number and exact amount), collect in Google Pay or any UPI app, check the real bank/GPay credit, then record the UTR, received amount and payment date. A QR scan, customer claim or uploaded proof never marks an invoice paid; there is no screenshot/proof upload workflow. Only staff with payment reconciliation permission can reconcile; duplicate UTRs and excess payments are rejected, partial/multiple credits are supported, and every reconciliation is audited. BizNova does not connect to banks or automatically detect UPI credits.
> - Razorpay online checkout uses real HTTP APIs, checkout signature verification and webhook HMAC verification only when **you** configure valid Razorpay credentials. Without credentials, Razorpay initiation is disabled; manual UPI reconciliation remains available. No payment is ever marked successful from browser-side data alone. Production currently runs with Razorpay **disabled** (Test Mode only if the owner configures keys); automatic gateway reconciliation has not been verified end-to-end against a live merchant account.
> - AI insights are deterministic calculations over your recorded data (trends, top sellers, low stock, outstanding invoices, returns rate, GST estimate). No external AI provider is needed for them.
> - Cash payments are real captured `CASH` payment rows tied to an invoice and recorded by authorised staff after counting the cash. They support full, partial and multiple receipts, reject overpayment and future dates, and are idempotent on retry. Cash-book totals, cash-vs-UPI breakdowns and cash history come **only** from recorded payments, never from invoice totals or digital receipts. Cash pending is zero because cash is only counted once recorded. Cash refunds require a manual refund reference.
> - The AI business assistant is **read-only**: it never creates, edits, voids, refunds or marks anything paid. Data answers are computed from your workspace's records; app guidance follows the real UI; external market trends are reported as unavailable. Free-form answers require an owner-configured server-side `AI_API_KEY` (optional `AI_MODEL`, `AI_BASE_URL` for an OpenAI-compatible endpoint). When configured, only a compact sanitised aggregate snapshot (no customer names, GSTINs, phone numbers or secrets) is sent. With no key, data and guide answers still work and other questions get a clear configuration notice. Voice runs at **₹0 recurring software/API cost**: spoken answers use the browser's `speechSynthesis` with dynamically detected device voices, and voice input uses the browser's `SpeechRecognition` where available (text input always works). No paid TTS/STT provider is read or called. Optional offline server TTS is possible only when the owner installs Piper and local voice models themselves. Voice quality and language availability depend on the device/browser; BizNova never claims a browser voice sounds like a human or celebrity, and some browsers use their vendor's online speech-recognition service (not billed by BizNova). See [`docs/ZERO_COST_VOICE.md`](docs/ZERO_COST_VOICE.md).
> - Product images are stored on local disk (`UPLOAD_DIR`). In production this is the Railway persistent volume mounted at `/var/data` (`UPLOAD_DIR=/var/data/uploads`), which survives restarts/redeploys. S3-compatible storage is **not implemented**. Back up the volume separately from the Neon database dump.
> - Commercial 1.0 trials/plans/billing are enforced server-side. The 60-day trial starts once at workspace signup (UTC) and never resets; existing pre-Commercial workspaces are grandfathered legacy-active. SaaS subscription billing uses separate `BILLING_RAZORPAY_*` credentials and never touches customer invoice payment tables. Because the CSP forbids external scripts, Razorpay's `checkout.js` is **not** embedded: server-created orders are verified server-side (signature + provider payment lookup) and via HMAC webhooks; completing payment needs a Razorpay-side flow that returns the order/payment/signature IDs. Trial/billing notifications are in-app only (no email provider is implemented), and monthly plans do **not** auto-renew — the owner pays each month via a fresh order. Razorpay live mode requires owner KYC and explicit approval.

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
| AI business assistant | Optional floating bottom-right chat/voice panel on authorised workspace pages (`assistant.view`). Deterministic multilingual answers (English, हिन्दी, मराठी, Hinglish) for sales revenue, collections, cash, cash flow, purchases, expenses, estimated operating surplus, outstanding invoices, stock (in/low/out), top products, GST estimate, returns and own sales trend from real tenant-scoped records; explains real app workflows; refuses record-changing requests with guidance. Text chat always works; microphone speech-to-text and spoken replies use browser APIs where available, with a text fallback. | Read-only by design. Local data/guide answers need no AI key; optional free-form AI answers call an OpenAI-compatible `/chat/completions` endpoint only when `AI_API_KEY` is set server-side; key is never sent to the browser. Rate-limited per user+IP, CSRF-protected, JSON endpoints. No external market/competitor data. |
| Zero-cost voice & voice settings | `/assistant/voice-settings` (owner/admin, `assistant` feature): enable/disable assistant for the account, choose language, provider (browser or installed local Piper), detected device voice, speed and pitch; preview voice; live compatibility diagnostics (TTS, voices, per-language voice, Marathi availability, STT, microphone state, Piper status) with honest warnings. Hinglish/Marathi/Hindi answers include a `speech_text` that expands `₹`/numbers into Indian-numbering words (lakh/crore). | ₹0 recurring voice cost. Browser SpeechSynthesis is always the first fallback; no paid TTS/STT credentials are read. `/assistant/stt` returns `503 use_browser_stt`; `/assistant/tts` works only for optional self-hosted Piper and otherwise returns `503 use_browser_tts`. Voice quality/availability vary by device; no gender is assumed. See [`docs/ZERO_COST_VOICE.md`](docs/ZERO_COST_VOICE.md). |
| GST reports | `/gst`: GSTR-1 (B2B/B2C/HSN/credit notes/voided warnings), GSTR-3B (outward net of returns, eligible/ineligible ITC, head-wise set-off, closing ITC), notes register, JSON/CSV preparation exports. | Preparation only; no GSTN filing. |
| Tally export | `/tally`: sales, purchases, receipts, payments, credit notes, journals, masters and GST summary; XML (Tally ENVELOPE/IMPORTDATA/TALLYMESSAGE), XLSX, CSV; ledger mappings; preview; SHA-256 duplicate detection; export history. | Validate import in your TallyPrime version. |
| Insights | `/insights`: 30-day revenue trend vs prior period, top seller, low-stock list, outstanding invoices, returns rate, month-to-date GST estimate, pending payments. | Deterministic; no external AI calls. |
| Reports & expenses | Existing period reports, dashboard (now with highlights), CSV exports with formula-injection protection, expenses create/edit/void. | Recorded cash flow = sales revenue − purchase spending − expenses; it is not profit. |


## Commercial 1.0 (trials, plans, billing, platform console)

Full details, billing flow, entitlement rules and limitations are in [`docs/COMMERCIAL_V1.md`](docs/COMMERCIAL_V1.md). Summary:

- **Trial:** every new signup starts a single 60-day trial stored in UTC on the tenant (`TRIAL_DAYS`, 1–60, or platform setting). It never resets for new users or logins. Existing workspaces are marked grandfathered by migration and keep full unrestricted access. Platform admins can extend a trial with a reason (max 60 extra days total, audited).
- **Plans:** Starter ₹199/month (core, reports, exports, shop; 3 users / 1 branch), Professional ₹399/month (+ GST, returns, insights, assistant; 10 users / 3 branches), Business ₹799/month (+ Tally; 50 users / 10 branches). Plan features and limits are configurable in the platform console and enforced by backend route guards plus team/branch checks.
- **Expiry:** locked to read-only for business writes and paid features with upgrade links; login, billing, account security, read-only records and exports remain available. Milestone notifications fire at 30/15/7/3/2/1 days and at expiry.
- **Billing:** `/billing` shows plan/trial status, order history, CSV export and notifications. Owners create server-side Razorpay orders (`/billing/checkout`), complete verification on `/billing/checkout/<order_id>`, and the webhook endpoint `/billing/webhooks/razorpay` verifies HMAC signatures with idempotent event logging and duplicate-payment rejection. Billing is separate from customer invoice payments (`/payments`, `/webhooks/razorpay`).
- **Business types:** signup collects a business type (14 types) that drives product defaults (unit/GST/category), terminology, onboarding and modules. Salon, services and wholesale disable the digital-shop module.
- **Platform console:** separate operator accounts/session at `/platform/login`, created with `flask --app run create-platform-admin`; tenants, trial settings/extensions and plan entitlements are managed there. Tenant sessions cannot open it.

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
| `TRIAL_DAYS` | Default free-trial length in days for **new** workspaces (1–60, default `60`). The platform console setting overrides this once saved; existing trials are never changed. |
| `BILLING_RAZORPAY_KEY_ID`, `BILLING_RAZORPAY_KEY_SECRET`, `BILLING_RAZORPAY_WEBHOOK_SECRET`, `BILLING_RAZORPAY_API_BASE` | Dedicated Razorpay credentials/API base for SaaS subscription billing (separate from customer invoice `RAZORPAY_*`). Leave blank to disable online subscription checkout; keep test-mode keys until owner KYC/approval. The public key id is shown on the checkout page; secrets stay server-side. |
| `UPLOAD_DIR` | Local directory for product image files. Defaults to `instance/uploads`; production uses `/var/data/uploads` on the Railway volume. |
| `AI_ASSISTANT_ENABLED` | `true` (default) shows the assistant panel and endpoints; `false` disables the assistant (chat returns `503`, panel shows a disabled notice). |
| `AI_PROVIDER`, `AI_API_KEY`, `AI_MODEL`, `AI_BASE_URL` | Optional server-side OpenAI-compatible provider for free-form AI answers. `AI_API_KEY` blank = no external calls (data/guide answers still work). Defaults: `openai-compatible`, `gpt-4o-mini`, `https://api.openai.com/v1`. Legacy `AI_PROVIDER_API_KEY` / `AI_PROVIDER_URL` are read as fallbacks. Never expose these to the browser. |
| `AI_TIMEOUT_SECONDS` | Provider request timeout in seconds (default `20`, clamped 5–60). |
| `ASSISTANT_RATE_LIMIT`, `ASSISTANT_RATE_WINDOW_SECONDS` | Assistant chat requests allowed per user+IP per sliding window (default `30` per `60` s). |
| `STT_PROVIDER`, `TTS_PROVIDER` | Zero-cost voice selection. Speech-to-text is fixed to `browser` (server STT is disabled and returns `503 use_browser_stt`); `TTS_PROVIDER` is `browser` (default) or `piper` (optional self-hosted offline Piper). Legacy paid speech variables (`TTS_API_KEY`, `STT_API_KEY`, `*_VOICE_*`, provider names such as `sarvam`/`azure`/`elevenlabs`) are ignored and never called. |
| `PIPER_BINARY`, `PIPER_MODEL_DIR`, `PIPER_DEFAULT_VOICE`, `PIPER_TIMEOUT_SECONDS` | Optional local Piper TTS only. `PIPER_BINARY` defaults to `piper` on `PATH`; `PIPER_MODEL_DIR` points to locally downloaded `*.onnx` + `*.onnx.json` voices (default `instance/piper-voices`); `PIPER_DEFAULT_VOICE` optionally picks a voice id; timeout defaults to `30` s. Nothing is downloaded automatically and no API key/cost is involved. Leave unset to keep browser-only voice. |

See [`docs/CASH_PAYMENTS_AI_ASSISTANT.md`](docs/CASH_PAYMENTS_AI_ASSISTANT.md) for the cash and assistant workflows and [`docs/ZERO_COST_VOICE.md`](docs/ZERO_COST_VOICE.md) for the zero-cost multilingual voice design, Piper setup, test coverage and honest limitations.

Existing `.env` files should be extended from `.env.example`; do not commit `.env` or `instance/`.

## Testing

```sh
.venv/bin/python -m pytest -q
```

Install test tools with `requirements-dev.txt` (pytest is not a production dependency). The suite covers 281 tests: tenancy isolation/IDOR, RBAC and service-layer permission guards, signup/team/branches, signup/login throttling, account-level login bucket and cooldown, GST math and reports, returns/credit notes, manual UPI reconciliation (QR, dashboard filters, full/partial/multiple payments, duplicate UTR, excess detection, permissions, audit, reports/Tally updates), cash payments (sale-form cash capture, partial/multiple receipts, idempotent retries including full settlement, validation, cash book analytics/history, refunds, void refusal, RBAC and tenant isolation, Tally cash ledger), the read-only AI assistant (auth/CSRF/RBAC, missing key and disabled notices, provider success/failure/error handling with sanitised snapshot, real-data analytics, stock status distinctions, action refusal with no DB mutation, app guide route accuracy, market unavailability, rate limit, no secret leakage), zero-cost multilingual voice (`tests/test_voice_assistant.py`: Hindi/Marathi/Hinglish/English real-data answers, ₹0 provider guards and legacy paid-provider ignoring, local Piper provider with a fake local binary/model, language/currency/large-number speech text, tenant isolation, action refusal, voice preferences/pitch/provider/assistant-disable, voice-settings/CSP/JS contracts), payment service/webhooks (including cross-tenant webhook-secret rejection and refunded-capture replay protection), Tally export formats/validation/duplicates, product image pipeline, MFA/TOTP (including pending-challenge expiry and code rate limiting), strict CSP, insights, CLI guards, concurrency and exports, plus Commercial 1.0 (`tests/test_commercial_v1.py`: trial start/non-reset/configurable duration/grandfathering, expiry read-write-export behaviour, plan feature gates and upgrade pages, milestone notification dedupe/read/tenant isolation, team/branch limits, separate platform-admin auth/CSRF/rate limits, audited trial extensions and plan configuration, billing order creation/reuse/cancel/export scoping, checkout signature + provider verification, webhook idempotency/failure/duplicate-payment handling, renewal window, business types/signup redirects/UI and strict CSP on new pages). Tests create disposable SQLite databases via fixtures and never touch your configured business database.

Latest recorded local run (macOS, Python 3.14.8, 2026-12-31): **281 passed** in ~46 s (including `tests/test_ai_assistant.py` 20 passed and `tests/test_commercial_v1.py` 22 passed). Earlier PostgreSQL smoke tests (disposable Docker containers) verified fresh migrations, health checks, signup throttling/cooldown and rendering of all major pages. Production Neon is now at PostgreSQL 18.7, Alembic `a7c4d9e2b6f1`, 40 tables after the 2026-12-31 release deployment (verified read-only; existing data preserved).

### Optional browser QA

```sh
.venv/bin/python -m pip install -r requirements-browser.txt
.venv/bin/python -m playwright install chromium
.venv/bin/python scripts/browser_qa.py        # 15 functional/overflow checks
.venv/bin/python scripts/visual_qa.py         # 43 visual/interaction/3D fallback checks
.venv/bin/python scripts/voice_browser_qa.py  # zero-cost voice scenarios (screenshots in artifacts/voice/)
```

The voice browser QA uses deterministic injected browser voices and speech-recognition stubs so it can verify dynamic voice matching, Hindi/Marathi/Hinglish previews and replies, missing-Marathi warnings, microphone-permission denial, no-voice/no-STT fallbacks, stop/interrupt and 360/768/1440 layout without depending on OS voices. These are browser-API simulations in Chromium, not real Safari/Android audio checks.

All scripts start a temporary server on a disposable SQLite database and write screenshots/results to `artifacts/` only when the run completes. Re-run them after frontend changes.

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

Commercial operator commands:

```sh
python -m flask --app run create-platform-admin   # prompts for username, display name and a strong password
python -m flask --app run seed-plans              # create missing plan rows from code defaults (existing plans left unchanged)
```

The platform console is at `/platform/login`; it uses a separate `PlatformAdmin` account/session and cannot be accessed with a workspace login.

## CI/CD (GitHub Actions → Railway)

Full architecture, gates, security notes, troubleshooting, rollback and activation steps are in [`docs/CICD_DEPLOYMENT.md`](docs/CICD_DEPLOYMENT.md).

- **CI — [`.github/workflows/ci.yml`](.github/workflows/ci.yml):** runs on every push, pull request and manual dispatch with `contents: read` only and **no secrets**. It installs `requirements-dev.txt`, runs Python `compileall` and JavaScript `node --check`, validates Alembic migrations on disposable SQLite (`scripts/validate_migrations.py`: single head, fresh upgrade, and non-destructive upgrade from the previous production revision), runs configuration/workflow/security checks (`scripts/ci_config_check.py`), `git diff --check`, and the full pytest suite. It never connects to Neon.
- **Deploy — [`.github/workflows/deploy.yml`](.github/workflows/deploy.yml):** triggered only by a successful `CI` `workflow_run` for a `push` to `main`, and only when repository variable `DEPLOY_ENABLED` is `'true'`. A `preflight` job checks out the exact CI-tested SHA and refuses anything that is not the current tip of `main`. The `deploy` job targets the GitHub Environment `production` (required reviewers = owner approval), re-verifies the commit after approval, deploys that exact checkout with `railway up --ci` using the `RAILWAY_TOKEN` GitHub secret (Railway project token; never committed or logged), confirms the new Railway deployment is the newest one and has settled as `SUCCESS` (or `SLEEPING` on the idle free tier) and is active, then runs `scripts/production_healthcheck.py`.
- **Production health check:** `scripts/production_healthcheck.py` is read-only — anonymous HTTP `GET`s only, no cookies/credentials, no database access, no record changes. It checks `/healthz`/`/readyz`, homepage, login/platform login, auth redirects for dashboard/reports, sales, purchases, expenses, cash ledger, payments, products, GST, Tally, settings, billing, assistant guards/assets (zero-cost browser voice JS), forged-tenant-header guards, and that Razorpay webhook routes reject `GET` with 405. Authenticated data/business-write paths stay covered by the pytest suite and manual checks.
- **Safety:** Railway auto-deploy is disabled and should stay disabled; GitHub Actions is the single deployment path. The workflows never run `flask db downgrade`, reset/seed demo data, delete deployments or modify database records. Take a verified Neon backup before the first approved deploy because `railway.json` runs forward migrations (`flask --app run db upgrade`) at container start. Roll back bad code by redeploying the previous successful Railway deployment in the dashboard; never downgrade production or restore over live data.
- **GitHub activation status (2026-12-31):** the `production` environment exists with required reviewer `nevedarshan19-sketch` and branch policy `main`. Still pending: pushing `.github/workflows/ci.yml` and `.github/workflows/deploy.yml` (the active GitHub OAuth credential lacks `workflow` scope; the files are committed on local branch `ci-cd/workflows`), adding the `RAILWAY_TOKEN` secret (a Railway project token for project `alert-comfort`, environment `production`), and setting variable `DEPLOY_ENABLED=true` (optional overrides `RAILWAY_PROJECT_ID`, `RAILWAY_SERVICE`, `RAILWAY_ENVIRONMENT`, `PRODUCTION_URL` already default to the live service). After those owner steps, run CI on `main` (for example `gh workflow run ci.yml --ref main`) and approve the pending `production` deployment in the Actions UI. Until then no GitHub Actions workflow runs and Railway auto-deploy remains disabled. See the activation checklist in [`docs/CICD_DEPLOYMENT.md`](docs/CICD_DEPLOYMENT.md#12-activation-checklist).

Run the same CI checks locally:

```sh
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python scripts/validate_migrations.py
.venv/bin/python scripts/ci_config_check.py
.venv/bin/python -m pytest -q
```

## Deployment

Production runs on **Railway (free plan) + Neon PostgreSQL (free plan)**:

- **Web:** Railway project `alert-comfort`, service `biznova`, environment `production` — <https://biznova-production.up.railway.app>. [`railway.json`](railway.json) defines the Railpack build and the start command `flask --app run db upgrade && waitress-serve --host=0.0.0.0 --port=${PORT:-8080} --threads=8 run:app`. Health check: `/healthz` (DB ping); `/readyz` is an alias.
- **Database:** Neon PostgreSQL `biznova_db` on branch `main` (Alembic head `a7c4d9e2b6f1`, 40 tables; verified after the 2026-12-31 release deploy). `DATABASE_URL` uses `sslmode=require&channel_binding=require`.
- **Uploads:** Railway persistent volume `biznova-volume` mounted at `/var/data`, with `UPLOAD_DIR=/var/data/uploads`.
- **Deploy:** the production path is the approval-gated GitHub Actions workflow in [`docs/CICD_DEPLOYMENT.md`](docs/CICD_DEPLOYMENT.md), pending the GitHub activation steps above (Railway auto-deploy remains disabled). Owner-only manual fallback if Actions is unavailable: take a verified Neon backup first, then from the repository root run `railway up -p 1b6aced5-ec51-487e-859a-4492f476d8f1 -s biznova -e production -d` (Railway CLI at `~/.local/node-v22/bin/railway`). The 2026-12-31 release was deployed with this fallback.
- **Runbook:** [`docs/DEPLOYMENT_RAILWAY_NEON.md`](docs/DEPLOYMENT_RAILWAY_NEON.md) covers topology, environment variables, deploy/verify steps, rollback, free-tier limits and owner-only actions.
- **Commercial 1.0:** [`docs/COMMERCIAL_V1.md`](docs/COMMERCIAL_V1.md) covers trial/plan rules, billing architecture, webhook setup, platform console and limitations. Migrations `e9a1c4d72b30`, `f3b8c2a1d4e9` and `a7c4d9e2b6f1` have been applied to production (40 tables; existing tenants marked grandfathered automatically). Remaining owner setup: create the first platform admin (`flask --app run create-platform-admin`), optionally run `seed-plans` (production currently has 0 plan rows and 0 platform admins), and configure `BILLING_RAZORPAY_*` (test mode) plus webhook URL `https://<host>/billing/webhooks/razorpay` only when approved.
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
- Commercial 1.0: trial/billing notifications are in-app only (no email/SMS provider implemented). Monthly plans do not auto-renew or auto-charge; each month needs a fresh server-created order, renewable within 7 days of period end. Razorpay Checkout JS is not embedded because of the strict CSP, so completion needs a Razorpay-side payment flow returning order/payment/signature IDs. The platform console has separate auth/CSRF/rate limiting but no admin MFA yet. The commercial migration currently revises the uncommitted Universal AI 3.0 migration `f3b8c2a1d4e9`; `flask db upgrade` requires that revision to be present. Business types only change defaults/terminology/modules — no batch, expiry, prescription, restaurant-table or job-card features exist. See [`docs/COMMERCIAL_V1.md`](docs/COMMERCIAL_V1.md).
- `docs/guide.md`'s legacy SQLite restore steps apply to SQLite files; use PostgreSQL tooling for production databases.
