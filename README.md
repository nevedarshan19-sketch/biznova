# BizNova 2.0

**Live demo (existing):** https://biznova-k4te.onrender.com — fictional demo data only.

BizNova is a Flask + SQLAlchemy business ledger for Indian small businesses: multi-workspace tenancy with branches and role-based access, GST-ready catalog and invoicing, full/partial sales returns with credit notes, manual UPI reconciliation with dynamic invoice QR codes and UTR-based full/partial/multiple payment recording (plus an optional real Razorpay adapter), GST working papers, Tally-friendly exports, product images, and deterministic business insights.

> **Scope and honesty notes**
> - BizNova prepares GST working papers (GSTR-1 / GSTR-3B views and JSON/CSV exports). It **does not file returns** with GSTN and is not a substitute for a tax professional.
> - Tally exports are generated in Tally's XML/ENVELOPE format plus XLSX/CSV. Validate the import against **your** TallyPrime release before relying on it.
> - Manual UPI reconciliation is staff-verified: generate an invoice-specific UPI QR (UPI ID, payee name, invoice number and exact amount), collect in Google Pay or any UPI app, check the real bank/GPay credit, then record the UTR, received amount and payment date. A QR scan, customer claim or uploaded proof never marks an invoice paid; there is no screenshot/proof upload workflow. Only staff with payment reconciliation permission can reconcile; duplicate UTRs and excess payments are rejected, partial/multiple credits are supported, and every reconciliation is audited. BizNova does not connect to banks or automatically detect UPI credits.
> - Razorpay online checkout uses real HTTP APIs, checkout signature verification and webhook HMAC verification only when **you** configure valid Razorpay credentials. Without credentials, Razorpay initiation is disabled; manual UPI reconciliation remains available. No payment is ever marked successful from browser-side data alone.
> - AI insights are deterministic calculations over your recorded data (trends, top sellers, low stock, outstanding invoices, returns rate, GST estimate). No external AI provider is called.
> - Product images are stored on local disk (`UPLOAD_DIR`). S3-compatible storage is **not implemented**; the free Render blueprint has no persistent disk, so uploads there are ephemeral. On a paid plan, attach a persistent disk (see the deployment docs).

## Quick start (local)

Requires Python 3.11+ (verified locally on 3.14.8).

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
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
python -m pip install -r requirements.txt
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
| Auth & security | Argon2id password hashing (legacy hashes upgrade on successful login), TOTP MFA with QR + single-use recovery codes, DB-backed login and signup rate limiting, CSRF protection, strict same-origin CSP, security headers, safe `next` redirects, tenant-checked media delivery. | CSP uses `script-src 'self'; style-src 'self'` with no `unsafe-inline`. Theme bootstrap is `static/js/theme-init.js`; keep new templates free of inline scripts, styles and event handlers (enforced by `tests/test_csp.py`). |
| Catalog | Barcode, HSN/SAC, GST rate, tax-inclusive pricing, variants (own SKU/barcode/price/GST override), category search, archive/restore, product images. | Images: JPEG/PNG/WEBP up to 5 MB, Pillow re-encode to JPEG (strips metadata, capped dimensions), thumbnail, SHA-256, max 8 per product, tenant-checked URLs. Local disk storage only. |
| Sales & purchases | Exact integer paise, discounts, GST split (CGST/SGST/IGST based on place of supply vs branch state), invoice numbering, whole-unit stock with ledger and optimistic checks, idempotent retries, void with compensating stock. | Branch stock is tracked through `inventory_balances` alongside tenant stock totals in `products.current_stock`. |
| Sales returns | Full/partial quantity returns against a completed invoice, cumulative-proportion GST reversal, credit note numbering (`CN-FY-000001`), stock restoration, refund status tracking. | Returned quantity cannot exceed sold minus previously returned. |
| Payments | Dedicated manual reconciliation dashboard `/payments` (metrics, invoice/customer/UTR search, date/status filters, reconciliation history), dynamic per-invoice UPI QR page with PNG download and copy-UPI-ID, authorized UTR reconciliation for full/partial/multiple payments with excess and duplicate-UTR rejection, audit trail, and optional Razorpay adapter (order creation, UPI QR, checkout signature verify, webhook HMAC verify with idempotent event log, refunds). | Manual UPI config under `/payments/config` (`upi_vpa`, `payee_name`, provider `manual`). Razorpay can be configured per workspace or globally via `RAZORPAY_*` env for tenant 1. Unconfigured = disabled. |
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
| `PROXY_FIX_HOPS` | Number of trusted reverse-proxy hops for scheme/host (use `1` on Render). |
| `CLIENT_IP_HEADER` | Authoritative client-IP header from the edge proxy (`CF-Connecting-IP` on Render). Trusted from loopback or when `PROXY_FIX_HOPS > 0`; used for rate limits and audit logs. |
| `LOGIN_MAX_ATTEMPTS`, `LOGIN_WINDOW_SECONDS` | Login attempt limit per client IP and sliding window (default `5` per `600` seconds). Successful login clears the bucket. |
| `SIGNUP_MAX_ATTEMPTS`, `SIGNUP_WINDOW_SECONDS` | Signup attempt limit per client IP and sliding window (default `10` per `3600` seconds). Every signup POST counts, including successful registrations. |
| `CREDENTIAL_ENCRYPTION_KEY` | Fernet key used to encrypt Razorpay secrets, MFA secrets and recovery codes. Generate with `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`. If blank, a key is derived from `SECRET_KEY`; changing either makes stored secrets unreadable. |
| `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET`, `RAZORPAY_WEBHOOK_SECRET` | Optional global Razorpay credentials used as fallback for tenant 1 when enabled. Per-workspace encrypted config under `/payments/config` takes precedence. |
| `UPLOAD_DIR` | Local directory for product image files. Defaults to `instance/uploads`. |

Existing `.env` files should be extended from `.env.example`; do not commit `.env` or `instance/`.

## Testing

```sh
.venv/bin/python -m pytest -q
```

The suite covers 186 tests: tenancy isolation/IDOR, RBAC, signup/team/branches, signup throttling and cooldown, GST math and reports, returns/credit notes, manual UPI reconciliation (QR, dashboard filters, full/partial/multiple payments, duplicate UTR, excess detection, permissions, audit, reports/Tally updates), payment service/webhooks, Tally export formats/validation/duplicates, product image pipeline, MFA/TOTP, strict CSP, insights, CLI guards, concurrency and exports. Tests create disposable SQLite databases via fixtures and never touch your configured business database.

Latest recorded local run (macOS, Python 3.14.8): **186 passed**. PostgreSQL smoke tests (disposable Docker containers) verified fresh migrations, health checks, signup throttling/cooldown and rendering of all major pages.

### Optional browser QA

```sh
.venv/bin/python -m pip install -r requirements-browser.txt
.venv/bin/python -m playwright install chromium
.venv/bin/python scripts/browser_qa.py
```

The script starts a temporary server and writes screenshots/results to `artifacts/` only when all steps pass. It was written for the baseline UI; re-run it if you change frontend flows.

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

- [`render.yaml`](render.yaml) describes the free-tier Render blueprint: Render PostgreSQL database `biznova-db` (`plan: free`), free web service `biznova` with no disk, `startCommand` running `flask --app run db upgrade && waitress-serve ...`, and `/healthz` health check. Free services cannot use `preDeployCommand`; uploads are ephemeral and free PostgreSQL expires.
- To upgrade for real production data: Starter web service, 5 GB disk mounted at `/var/data` with `UPLOAD_DIR=/var/data/uploads`, `preDeployCommand: flask --app run db upgrade`, and a paid `biznova-db` plan.
- **Before syncing/deploying:** follow the complete checklist in [`docs/DEPLOYMENT_RENDER.md`](docs/DEPLOYMENT_RENDER.md).
- PostgreSQL backup, restore and security notes are in [`docs/POSTGRES_BACKUP_SECURITY.md`](docs/POSTGRES_BACKUP_SECURITY.md).
- The original single-owner operator guide remains in [`docs/guide.md`](docs/guide.md); where it differs from this README (multi-workspace roles, PostgreSQL, `/healthz`), this README and the deployment docs take precedence.

## Known limitations

- Product image storage is local disk only; for multi-instance or object storage you would need a shared disk or a future storage adapter.
- TallyPrime import compatibility has not been tested against a live TallyPrime installation; treat exports as working papers until verified in your environment.
- Razorpay live-mode testing requires your own merchant account and webhooks; no live payment has been executed in this environment.
- Manual UPI reconciliation relies on staff checking the bank/GPay statement and entering the real UTR; it is intentionally not an automatic bank-feed integration.
- CSP is strict (`script-src 'self'; style-src 'self'`, no `unsafe-inline`); new templates must stay free of inline scripts, styles and event handlers. The theme bootstrap is externalized to `static/js/theme-init.js`, and `tests/test_csp.py` enforces template compliance.
- PostgreSQL advisory locks serialize write transactions per tenant (per database); SQLite uses `BEGIN IMMEDIATE`, so SQLite remains single-writer.
- Quantities are whole units; money is exact integer paise.
- `docs/guide.md`'s legacy SQLite restore steps apply to SQLite files; use PostgreSQL tooling for production databases.
