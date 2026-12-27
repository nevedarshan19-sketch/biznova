# BizNova 2.0 — Codebase Audit

**Audit date:** 18 December 2026  
**Project:** `/Users/darshanyogeshneve/Documents/Default Project/BizNova` (extracted from `BizNova.zip`)  
**Baseline:** Existing application preserved in place. No push or deployment performed.  
**Baseline test run:** `.venv/bin/python -m pytest -q` → **155 passed** (Python 3.14.8).

---

## 1. Current architecture

| Layer | Current implementation |
| --- | --- |
| Runtime | Python 3.11+ (locally 3.14.8), Flask 3.1.3, Waitress 3.0.2 |
| Persistence | SQLite only (hard guard in `create_app`), SQLAlchemy 2.1.8, Flask-Migrate/Alembic |
| UI | Server-rendered Jinja templates, progressive-enhancement vanilla JS (`app/static/js/app.js`), CSS tokens with Light/Dark/System themes |
| Authentication | Single `User` row created by CLI, username/password, Werkzeug password hash, session cookie, CSRF via Flask-WTF, in-process IP login limiter |
| Write safety | `@atomic_write` obtains SQLite `BEGIN IMMEDIATE`, refreshes ORM entities, services own commit/rollback; exact integer paise; idempotency records for sales/purchases |
| Financial core | `products`, `categories`, `stock_movements`, `sales`/`sale_items`, `purchases`/`purchase_items`, `expenses`, `audit_events`, `idempotency_records`, singleton `business_settings` |
| Reports | Period totals, recorded cash flow (revenue − purchases − expenses, explicitly not profit), top products, current inventory/low-stock snapshots, CSV exports with formula-injection protection |
| CLI | `create-owner`, `seed-demo`, `reset-demo`, `backup`, `reconcile-stock` |
| Deployment | `render.yaml` free single web service, MySQL? no — SQLite demo snapshot copied on start, `DEMO_MODE=true`, `PROXY_FIX_HOPS=1`, generated `SECRET_KEY`, health check `/auth/login` |

Entry flow: browser form → CSRF-protected Flask blueprint → service validation under atomic write → SQLite → redirect / server-rendered page.

---

## 2. Existing functionality (verified present)

- Single owner creation, login/logout, generic invalid-login response, safe `next` redirects, idle session expiry, session revocation after password change, security headers.
- Product catalog with normalized unique SKU, category auto-creation, whole-unit stock, opening movements, reasoned stock adjustment with optimistic `expected_stock`, archive/restore preserving snapshots.
- Sales and purchases with exact decimal paise validation, discounts, multi-line forms, duplicate-line rejection, immutable item snapshots, conditional stock updates preventing oversell, idempotent create requests, controlled void with compensating stock ledger entries.
- Expenses create/edit/void with audit trail.
- Period reports, CSV exports with spreadsheet-formula neutralization, dashboard trend and recent activity.
- Operational CLI guards for demo seed/reset, SQLite online backup, and ledger reconciliation.
- Tests for money precision, service rollback, route auth/CSRF/rate limits, concurrency on separate SQLite connections, CLI guards, reports and CSV safety.

---

## 3. Missing functionality vs BizNova 2.0 requirements

| Requirement area | Gap in existing project |
| --- | --- |
| Multi-tenant SaaS | Single global `BusinessSettings(id=1)` and single owner. No tenant/business ownership column on records, no employees, roles, branches, or workspace switching. All queries are unscoped. |
| Roles and branches | No role model, permission checks, invitations/user management, or branch assignment. |
| PostgreSQL | Hard SQLite-only guard; SQLite-specific `typeof(...)` constraints in migration; `BEGIN IMMEDIATE` write boundary; SQLite backup/reconcile/demo commands assume file databases. |
| Product images | No upload/storage/model/UI. No image compression, crop/replace/delete, thumbnails, camera capture, or secure delivery. |
| Catalogue depth | No barcode, HSN/SAC, GST rate, variants, or tax-inclusive/exclusive handling. Search only name/SKU/category filter. |
| UPI/payment integration | No invoices as payable documents, no UPI QR, no merchant provider adapter, no webhook signature verification, no payments/refunds/UTR tracking, no reconciliation. |
| GST | No GSTIN/state, CGST/SGST/IGST split, place of supply, tax totals, credit/debit notes, GSTR-1/GSTR-3B preparation, ITC tracking, or reconciliation. |
| TallyPrime | No ledger masters, stock item masters, voucher exports, XML/Excel exports, ledger mapping, duplicate detection, preview, or export history. |
| Sales returns | Only full void; no full/partial sales returns, quantity validation against original invoice, credit notes, refund tracking, or stock restoration by return. |
| AI business intelligence | No forecasting, profitability estimate, reorder recommendation, slow-moving stock alert, cash-flow projection, or unusual transaction detection. |
| Security hardening | Werkzeug default hash (not Argon2id), no MFA, memory-only rate limiter resets on restart, no tenant isolation tests, CSP allows `unsafe-inline` scripts/styles, no encrypted credential storage, images/upload threat model absent. |
| Frontend | Dark/lime visual language. Requirement asks for white/light theme, deep navy sidebar, emerald accents, premium components, plus new modules (GST, payments, returns, Tally, team, insights). |

---

## 4. Database weaknesses

1. **No tenant boundary anywhere.** A single global settings row and global SKUs/references; adding a second business requires a new database process. Cross-tenant exposure would be trivial without ownership columns and scoped queries.
2. **SQLite-specific constraints** in the initial migration use `typeof(...) = 'integer'`, which PostgreSQL rejects. `deploy/biznova_demo.sqlite` is a binary snapshot, not a migration seed.
3. **Singleton settings row id=1** has no owner column, no GSTIN, state code, UPI VPA, payment provider config, invoice numbering sequence, or per-tenant rounding preferences.
4. **Sale totals model only subtotal − discount.** No taxable value, tax breakdown, place of supply, customer GSTIN, invoice number, or rounding. Adding tax later requires additive columns and careful backfill.
5. **No branch dimension** on stock movements or transactions; one stock number per product cannot represent multiple branches.
6. **No variant model:** SKU/pricing live only on `Product`; barcode/HSN/GST rate absent.
7. **No payment or refund tables.** No provider IDs, UTR/RRN, verified webhook events, or idempotent payment reconciliation.
8. **No returns/credit-note tables.** Voiding reverses everything and cannot represent partial returns.
9. **No Tally mapping/export history tables.**
10. **Rate-limit and demo access state not in DB;** memory limiter is per-process and resets on restart.
11. **`idempotency_records.key` is globally unique** rather than tenant-scoped; scope is a plain string. Future tenant keys could collide.
12. **Audit events lack tenant_id**, actor role/branch, IP/user-agent, and request correlation. `details_json` is free-form.
13. **`stock_movements.reference_type`** has a narrow `CHECK` (`sale`/`purchase` only) and cannot reference returns without a migration.
14. **User table supports multiple rows technically**, but CLI and app enforce one owner; no active flag, role, tenant, MFA fields, or email.

---

## 5. Security weaknesses

| Severity | Finding | Evidence / impact |
| --- | --- | --- |
| Critical (context) | The distributed zip contains `.env`, `instance/demo-access.txt`, and demo database files. | Secrets/demo credentials travel with the archive. Must never commit or deploy these; `.gitignore` correctly excludes `.env` and `instance/`, but zip packaging included them. |
| High (for SaaS) | No tenant isolation or RBAC. | Every authenticated user would see all records; no owner/manager/accountant/cashier/inventory separation. |
| High (for SaaS) | Password hashing is Werkzeug default (scrypt), not Argon2id; no MFA. | Requirement explicitly asks Argon2id + MFA. |
| Medium | CSP uses `script-src 'self' 'unsafe-inline'` and `style-src 'unsafe-inline'`. | Inline script (theme bootstrap) and inline style attributes weaken XSS defense-in-depth. |
| Medium | Login limiter is in-process memory. | Resets on restart, not shared across workers/instances, and only rate-limits login. |
| Medium | Payment/credential encryption absent. | No provider secrets exist yet; future credentials need authenticated encryption at rest. |
| Medium | No upload pipeline. | Product photos will need MIME/magic validation, size limits, re-encoding to strip EXIF/polyglot payloads, randomized storage keys, and tenant-checked delivery. |
| Low | `SECRET_KEY` validation only rejects empty/`replace-with` prefix. | Weak operator-supplied keys are accepted; document/generate strong keys. |
| Low | Login timing: unknown user uses a module-level dummy hash, valid user hash may differ. | Generic message is correct; Argon2 timing is more uniform. |
| Low | No explicit secure defaults for new production envs (e.g. trusted proxy count). | `render.yaml` sets `PROXY_FIX_HOPS=1`; must document and never trust forwarded headers blindly. |
| Good | Existing CSRF, autoescaping, parameterized ORM queries, safe `next`, cache-control `no-store`, security headers, atomic writes and concurrency tests are solid foundations. | Preserve them; extend rather than replace. |

---

## 6. Deployment issues

1. `render.yaml` has no managed PostgreSQL database; free Render disk is ephemeral and each start restores the demo SQLite snapshot.
2. No production migration step; schema is expected to exist already. A fresh PostgreSQL deployment would fail on the SQLite-only migration and on startup checks.
3. Health check is `/auth/login` (200 page) rather than a dedicated liveness/readiness JSON endpoint that checks DB connectivity.
4. No object storage configuration for product images; local disk would be lost on Render restarts.
5. No logging/metrics beyond request logs; no structured error correlation IDs.
6. No production backup strategy for PostgreSQL documented yet; SQLite `backup` command is SQLite-only.
7. Custom `.cv` domain name is unconfirmed; DNS/HTTPS instructions must not guess the domain. Render provides `onrender.com` HTTPS by default.
8. Live URL remains `https://biznova-k4te.onrender.com`; no push/deploy until explicit approval and completed checklist.
9. `.env.example` mentions only core SQLite settings; needs PostgreSQL, object storage, encryption key, provider, and environment documentation.

---

## 7. Recommended implementation sequence

1. **Tenant, role, branch and security foundation** (additive schema + migration; backfill existing data to tenant 1; Argon2id, TOTP MFA, encrypted secrets, tenant-scoped repository helpers, RBAC, tests for cross-tenant IDOR).
2. **PostgreSQL compatibility** (portable constraints/migration, dialect-aware atomic writes, health endpoint, config; keep SQLite for local dev/tests).
3. **GST-ready catalogue** (barcode, HSN/SAC, GST rate, variants; search by barcode; product images with secure storage adapter: local now, S3/S3-compatible via credentials/config; compression, thumbnails, ownership-checked delivery; tests).
4. **GST invoicing, returns and credit notes** (tax split CGST/SGST/IGST, place of supply, customer GSTIN, full/partial returns with stock restoration and refund tracking, GSTR-1/GSTR-3B preparation, ITC, validation; never claim filing).
5. **Real payment provider + UPI QR** (Razorpay-compatible adapter using live HTTP endpoints when credentials exist, signed webhook verification, idempotent reconciliation, partial payments/refunds, UTR/RRN; unconfigured state clearly disabled; no simulated success).
6. **TallyPrime export suite** (masters/vouchers XML + CSV, ledger mapping, preview, validation, duplicate detection, export history).
7. **Security hardening pass** (nonce CSP, DB-backed rate limiting, audit enrichment, webhook/upload abuse tests, backup docs for PostgreSQL).
8. **Premium frontend** (light default, deep navy sidebar, emerald accents; new routes for payments/GST/returns/Tally/team/insights; responsive and accessible).
9. **Optional AI business intelligence** (deterministic forecasting/reorder/slow-moving/unusual detection/cash-flow/profitability estimates; optional narrative provider only when configured).
10. **Full automated test pass, browser QA, docs, deployment checklist** — no push/deploy until user confirms.

---

## 8. Compatibility promises for this continuation

- Preserve existing routes, exact-money behavior, atomic stock updates, idempotency, void/archive history, CSV safety, and existing tests.
- Additive migrations only; no destructive drop of business data.
- External integrations are real protocol implementations, disabled cleanly without credentials. No fabricated payment/GST filing/Tally success will ever be shown.
- No secrets committed; `.env` remains ignored.

---

## 9. Implementation status after BizNova 2.0 work (18 December 2026)

**State:** Implemented locally. **No commit, push, or deployment performed.** Production deployment requires the user to complete and approve `docs/DEPLOYMENT_RENDER.md`.

### Delivered

| Area | Implementation |
| --- | --- |
| SaaS tenancy & branches | `Tenant`, `Branch`, tenant/branch columns on core records, scoped services and media routes, `before_flush` default tenant/branch seeding, signup `/auth/signup`, team `/team`, branches `/branches`, branch switcher. |
| RBAC | Roles `owner`, `manager`, `accountant`, `cashier`, `inventory_manager` with permission decorators and service checks (`app/services/permissions.py`); inactive users blocked. |
| Security | Argon2id hashing with legacy hash upgrade, TOTP MFA + QR + recovery codes, DB-backed login rate limiting, Fernet-encrypted provider/MFA secrets, DB-scoped idempotency, audit events with branch/IP, CSP/security headers retained. |
| PostgreSQL | Dialect-aware config (`postgresql+psycopg://`), portable constraints, dialect-aware `atomic_write` (SQLite `BEGIN IMMEDIATE`, PostgreSQL per-tenant advisory lock), `/healthz` and `/readyz` JSON DB checks, batch migrations. |
| Product images | `ProductImage` model, upload pipeline (JPEG/PNG/WEBP ≤5 MB, Pillow re-encode/thumbnail/dimension caps, SHA-256, max 8/product), tenant-checked delivery, list/detail UI. Local disk storage only. |
| Catalog & GST invoicing | Barcode, HSN/SAC, GST rate, tax-inclusive pricing, variants, place of supply, customer GSTIN, CGST/SGST/IGST split, invoice numbering, per-branch inventory balances. |
| Returns | `SalesReturn`, `SalesReturnItem`, cumulative proportional GST reversal, credit notes `CN-FY-000001`, stock restoration, refund tracking, idempotency. |
| Payments | Real Razorpay HTTPS adapter (orders, UPI QR, checkout signature verification, webhook HMAC verification with idempotent event log and amount/currency checks, refunds) plus manual UPI with staff-confirmed bank UTR. Disabled when unconfigured. |
| GST reports | GSTR-1, GSTR-3B working papers (outward net of returns, eligible/ineligible ITC, head-wise set-off), notes register, JSON/CSV preparation exports. No GSTN filing. |
| Tally export | Vouchers/masters/GST summary builders, XML/XLSX/CSV, ledger mappings, preview validation, SHA-256 duplicate detection, export history. |
| Insights | Deterministic 30-day trend, top seller, low stock, outstanding invoices, returns rate, month-to-date GST estimate, pending payments. |
| Frontend | Light default theme with deep navy sidebar and emerald accents; new routes/pages for Returns, Payments, GST, Tally, Insights, Team, Branches; product list thumbnails + GST column; dashboard highlights. |
| Dependencies & docs | `requirements.txt` updated (argon2-cffi, cryptography, openpyxl, pillow, psycopg[binary], qrcode); `.env.example`, `render.yaml`, `README.md`, `docs/DEPLOYMENT_RENDER.md`, `docs/POSTGRES_BACKUP_SECURITY.md` updated/added. |

### Verification

- `./.venv/bin/python -m pytest -q` → **168 passed** (155 baseline + 13 feature tests).
- SQLite: fresh upgrade, `db check`, upgrade of copied existing demo DB with data backfill, downgrade of both migrations to base, downgrade+re-upgrade roundtrip; all passed.
- PostgreSQL 16 (local Docker smoke): fresh upgrade + `db check` (no new operations), legacy-data upgrade from base revision with verified backfill totals, downgrade to base + re-upgrade, `create-owner` (including duplicate refusal), login and major page GETs, tax-inclusive sale computation. Two PostgreSQL-only bugs found and fixed during this smoke: boolean column update in legacy backfill (`itc_eligible = 1` → bound boolean) and `create-owner` using SQLite `BEGIN IMMEDIATE` (now uses dialect-aware `atomic_write`, scoped to default workspace).

### Remaining gaps / honest limitations

- CSP now strict (`script-src 'self'; style-src 'self'`) as of 27 December 2026; see section 10.
- Product image storage is local disk only; `UPLOAD_STORAGE`/S3 config keys exist but no S3 adapter is implemented. The free Render blueprint has no persistent disk (uploads are ephemeral); attach a paid disk to persist them.
- AI provider config keys are reserved and unused; insights are deterministic only.
- Razorpay live/test-mode flows and webhooks have not been executed against a real merchant account in this environment; unit tests cover service logic and HMAC verification.
- Tally export formats are generated and validated structurally; import into a live TallyPrime installation is unverified.
- Custom `.cv` domain and DNS were not configured or guessed.
- PostgreSQL downgrade is destructive for 2.0-only data (restore-from-backup is the production rollback path).
- Browser QA of the new 2.0 pages and Render deployment remain to be run after approval.

---

## 10. Post-2.0 hardening (27 December 2026)

- **Signup throttling fixed (deployed in `0a69725`):** dedicated signup quota (`SIGNUP_MAX_ATTEMPTS=10` per `SIGNUP_WINDOW_SECONDS=3600`), keyed by the real client IP (`CF-Connecting-IP` on Render behind Cloudflare) instead of the shared proxy hop. Every signup POST, including successful registrations, counts. 429 responses include `Retry-After` and a human-readable wait time. Login and signup remain DB-backed sliding windows.
- **Strict Content-Security-Policy (local change, pending approval):** removed `'unsafe-inline'` from `script-src` and `style-src`. Theme bootstrap moved to `static/js/theme-init.js`; the four inline style attributes replaced with CSS classes. Regression coverage added in `tests/test_csp.py` (public/auth pages, rendered pages and template scan).
- **Landing copy and docs:** landing fact strip now reflects team roles, branches and audit trail instead of the old single-workspace wording; README/deployment/security docs updated for strict CSP and the current test count.
- **Verification:** `./.venv/bin/python -m pytest -q` → **178 passed**; `node --check` passes for both static scripts. No database schema change and no production data touched.
