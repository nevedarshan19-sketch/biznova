# PostgreSQL Backup, Restore and Security Notes (BizNova 2.0)

This document covers the production PostgreSQL deployment prepared for Render. Local SQLite backup (`python -m flask --app run backup <new-file.sqlite>`) remains available for SQLite installations and is unchanged.

---

## 1. What production stores

| Data | Location | Backup required |
| --- | --- | --- |
| Business data (workspaces, products, invoices, returns, payments, GST/Tally records, audit log, users) | Render PostgreSQL database `biznova-db` | Yes |
| Product image files and thumbnails | Free blueprint: ephemeral `instance/uploads` on the web instance (lost on spin-down/redeploy). Paid blueprint: persistent disk `biznova-uploads` at `/var/data`, files under `/var/data/uploads` | Yes (separate from database; requires a paid disk) |
| Configuration and secrets | Render environment variables (`SECRET_KEY`, `CREDENTIAL_ENCRYPTION_KEY`, optional `RAZORPAY_*`) | Store in a password manager; Render encrypts env vars at rest, but you must keep recoverable copies |
| Demo snapshot `deploy/biznova_demo.sqlite` | Repository, fictional data only | Not used by production |

Database rows reference image files by `storage_key` / `thumbnail_key`. Back up the database and the uploads directory as a matched pair: restoring one without the other yields missing images or orphaned files.

---

## 2. Backups

### 2.1 Render managed backups

Render's PostgreSQL plans provide managed backups depending on plan tier (check the current Render dashboard for `biznova-db`: backups, point-in-time recovery and retention depend on your plan). The free plan has limited/no managed backup retention and expires after 30 days; for real business data upgrade the database plan and/or schedule your own dumps (below).

### 2.2 Manual `pg_dump` (recommended before every deploy and on a schedule)

Requirements: PostgreSQL client tools (`pg_dump`, `pg_restore`) installed locally or run from Render Shell. Use the **external** database URL from Render only over TLS, or the internal URL from inside the same Render region. Never paste credentials into tickets or chat.

```sh
# Replace with your real PostgreSQL URL (postgresql://user:pass@host:5432/biznova?sslmode=require)
export BIZNOVA_DB_URL='postgresql://...'

# Custom format keeps ownership/ACL out and supports selective restore
pg_dump --format=custom --no-owner --no-privileges --file "biznova-$(date +%Y%m%d-%H%M%S).dump" "$BIZNOVA_DB_URL"
```

- Store dumps encrypted (age, GPG or an encrypted disk) in at least two places (e.g. encrypted cloud storage + offline copy).
- Restrict file permissions (`chmod 600`), and delete old dumps according to your retention policy.
- Test restore at least monthly; an untested backup is not a backup.

### 2.3 Product image files

On a paid blueprint the persistent disk is attached to the single web service instance. Snapshot/copy it periodically:

- Use Render Shell to archive `/var/data/uploads` and transfer it over an encrypted channel; or mount/archive via your Render plan's disk snapshot capability if available.
- Schedule archives immediately **after** a successful database dump so image references in the dump exist in the files copy.

On the free blueprint there is no persistent disk: uploads live in `instance/uploads` on the ephemeral filesystem and are lost when the service spins down or redeploys. Export/download important images or upgrade to a paid disk before storing real product photos.

### 2.4 PostgreSQL integrity/maintenance checks

SQLite-only commands (`backup`, `reconcile-stock`, `seed-demo`, `reset-demo`) refuse or do not apply to PostgreSQL. Use PostgreSQL tooling instead:

```sh
psql "$BIZNOVA_DB_URL" -c "SELECT version();"
psql "$BIZNOVA_DB_URL" -c "SELECT count(*) FROM alembic_version;"
# Stock ledger reconciliation query (tenant-scoped totals vs movement sums)
psql "$BIZNOVA_DB_URL" -c "
SELECT p.tenant_id, p.id AS product_id, p.current_stock, COALESCE(SUM(m.quantity_change), 0) AS ledger_sum
FROM products p LEFT JOIN stock_movements m ON m.product_id = p.id
GROUP BY p.tenant_id, p.id, p.current_stock
HAVING p.current_stock <> COALESCE(SUM(m.quantity_change), 0);"
```

An empty result for the reconciliation query means product totals match the movement ledger.

---

## 3. Restore procedures

### 3.1 Restore into a new database (recommended)

Never overwrite the live database during testing. Create a fresh PostgreSQL database and restore there first.

```sh
createdb -h <host> -U <admin-user> biznova_restore_test
pg_restore --no-owner --no-privileges --dbname "postgresql://<admin-user>:<password>@<host>:5432/biznova_restore_test" biznova-YYYYMMDD-HHMMSS.dump
```

Then point a staging app instance at the restored database (`DATABASE_URL=...`) and run:

```sh
flask --app run db upgrade   # should be a no-op if dump is current; applies newer migrations otherwise
```

Verify: login, workspace isolation, product images, invoice totals, payments, Tally/GST exports. Only then consider promoting the restored database (update `DATABASE_URL` and redeploy) and, if you use a persistent disk, restore the matching `/var/data/uploads` copy to the disk.

### 3.2 Full disaster recovery (new Render service/database)

1. Create a new Render PostgreSQL database (same region) and restore the latest dump into it.
2. Recreate the web service/blueprint with the same env vars (`SECRET_KEY`, `CREDENTIAL_ENCRYPTION_KEY`, `ALLOW_SIGNUP`, `PROXY_FIX_HOPS`, etc.) and, on a paid disk plan, attach/restore the uploads archive to `/var/data/uploads` (free instances have no persistent uploads to restore).
3. Point `DATABASE_URL` at the restored database; deploy and check `/healthz`.
4. **Keep the same `SECRET_KEY` and `CREDENTIAL_ENCRYPTION_KEY`** with the restored database, otherwise sessions are invalid and encrypted provider/MFA secrets stored in the database cannot be decrypted.
5. Verify a product image loads and a test login works; then update DNS/custom domain and Razorpay webhook URLs if the hostname changed.

### 3.3 Restoring local SQLite (for reference)

SQLite-only, unaffected by production:

```sh
# Stop the app writing to the database first; use a NEW destination for backup
python -m flask --app run backup backups/biznova-backup.sqlite
# Restore = copy the verified backup over the old file while the app is stopped, then:
python -m flask --app run reconcile-stock
```

Backups contain password hashes and business data. Keep them private. Do not rename a real database to `biznova_demo.sqlite`.

---

## 4. Security hardening checklist

### Secrets and encryption

- [ ] `SECRET_KEY` is a random 32-byte hex value generated by Render (`generateValue: true`) or locally (`secrets.token_hex(32)`). `replace-with…` placeholders are rejected at startup.
- [ ] `CREDENTIAL_ENCRYPTION_KEY` is a Fernet key generated by Render (`generateValue: true`) or locally. It encrypts stored Razorpay key/webhook secrets, TOTP secrets and recovery codes.
- [ ] Keep both keys in a password manager. Changing `CREDENTIAL_ENCRYPTION_KEY` (or `SECRET_KEY` when `CREDENTIAL_ENCRYPTION_KEY` is blank) makes existing encrypted secrets unreadable; users must re-enter Razorpay credentials and MFA may need to be re-enrolled.
- [ ] Never commit `.env`, dumps, uploads or keys. `.gitignore` excludes `.env` and `instance/`; review `git diff --cached` before every push.
- [ ] Rotate Razorpay keys/webhook secret if they were ever exposed; update them in `/payments/config` or Render env vars.

### Sessions, transport and headers

- [ ] `BIZNOVA_ENV=production` forces `SESSION_COOKIE_SECURE=true`; serve HTTPS only (Render provides TLS). Local `development`/HTTP is not for real data.
- [ ] Session cookies are `HttpOnly`, `SameSite=Lax`, `Secure` in production; lifetime and idle timeout are 8 hours.
- [ ] `PROXY_FIX_HOPS=1` on Render (for scheme/host). Also set `CLIENT_IP_HEADER=CF-Connecting-IP`: Render fronts services with Cloudflare, and Werkzeug's one-hop ProxyFix reads the rightmost `X-Forwarded-For` entry (the shared Cloudflare/Render edge) rather than the visitor. `CF-Connecting-IP` is set by Cloudflare and forwarded by Render, so rate limits and audit records use the real client IP. Do not trust arbitrary client-supplied IP headers outside loopback or a configured proxy.
- [ ] Security headers verified: `Content-Security-Policy`, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: same-origin`, `Permissions-Policy`, HSTS on HTTPS, `Cache-Control: no-store` on non-static responses.
- [ ] **Strict CSP:** `Content-Security-Policy` uses `script-src 'self'; style-src 'self'` with no `unsafe-inline`. The theme bootstrap is an external synchronous script (`static/js/theme-init.js`), and templates contain no inline scripts, style attributes or event handlers. Add new JS/CSS as files under `app/static` and bind behaviour with classes/ids/`data-*` attributes. `tests/test_csp.py` guards this; do not add untrusted HTML.

### Accounts and access

- [ ] Complete signup or `flask --app run create-owner` immediately after deployment, then decide whether to set `ALLOW_SIGNUP=false` if you do not want public workspace creation. With `ALLOW_SIGNUP=true`, anyone with the URL can create a workspace (tenant-isolated, but consumes resources and receives a trial-free full account).
- [ ] Each workspace owner should enable TOTP MFA under account security and store single-use recovery codes safely.
- [ ] Passwords are hashed with Argon2id; legacy Werkzeug hashes upgrade on successful login.
- [ ] Assign least-privilege roles (`manager`, `accountant`, `cashier`, `inventory_manager`) and deactivate departed staff (toggle in `/team`). Only owners manage team/branches/settings; refunds/voids are permission-gated.
- [ ] Workspace isolation is enforced server-side on every tenant-owned query and media route; verify cross-workspace IDs return 404/403 in smoke tests.
- [ ] Login and signup rate limiting are DB-backed sliding windows (survive restarts; shared across processes using the same database), bucketed per real client IP. Login allows `LOGIN_MAX_ATTEMPTS` (default 5) per `LOGIN_WINDOW_SECONDS` (300-600s suggested) and clears on success; signup allows `SIGNUP_MAX_ATTEMPTS` (default 10) per `SIGNUP_WINDOW_SECONDS` (default 3600s) and counts every POST, including successful registrations. 429 responses include a `Retry-After` header and a human-readable wait time. This is application-level abuse protection, not a full WAF; put Cloudflare/Render rate rules in front for internet-facing public signup if needed.

### Uploads and media

- [ ] Product images: JPEG/PNG/WEBP only; max 5 MB per file; Pillow re-encodes to JPEG (strips EXIF/polyglot payloads, caps dimensions at 6000 px / 25 MP), generates thumbnails, stores SHA-256; max 8 images per product.
- [ ] Media is served through tenant-checked Flask routes (`/products/media/<id>` and `/thumb`) with `nosniff`, not by exposing the uploads directory directly.
- [ ] Product image storage is **local disk only**. S3/S3-compatible storage is not implemented. On the free blueprint uploads are ephemeral; for durable images upgrade to a paid plan, keep the persistent disk private, and back it up. Running more than one web instance would require shared storage.

### Payments

- [ ] No payment is marked captured from a browser callback alone: Razorpay checkout requires server-side HMAC signature verification; webhooks require `X-Razorpay-Signature` HMAC-SHA256 verification over the raw request body (1 MiB limit), with idempotent `payment_webhook_events` and amount/currency checks.
- [ ] Manual UPI reconciliation requires an authorized staff member (`payments.manage`) to check the real bank/GPay credit and record the UTR, received amount and payment date from `/payments`. Duplicate UTRs (case-insensitive per workspace) and excess payments are rejected; full, partial and multiple payments are tracked against the invoice balance; every reconciliation writes an immutable audit event (`payment.reconciled`). QR generation never marks an invoice paid, and there is no screenshot/proof upload workflow.
- [ ] Payment screens collect no screenshots or proof files; product image upload remains separate and tenant-checked.
- [ ] Configure the webhook URL in Razorpay (`https://<host>/webhooks/razorpay`) with a strong secret; events handled: `payment.captured`, `payment.authorized`, `payment.failed`, `refund.processed`, `refund.failed`.
- [ ] Test manual UPI QR generation + reconciliation and Razorpay test mode first; verify capture, duplicate webhook replay, failure, refund and partial refund before using live keys.
- [ ] Unconfigured Razorpay credentials leave online initiation disabled by design; there is no simulated success path.

### Database and network

- [ ] Use Render's internal connection string for the web service where possible, or require TLS (`sslmode=require`) externally. Never expose PostgreSQL publicly or share the URL.
- [ ] Migrations run `flask --app run db upgrade` on PostgreSQL: in the free blueprint `startCommand` runs it before Waitress (free instances cannot use `preDeployCommand`); on a paid blueprint use `preDeployCommand: flask --app run db upgrade`. Tested on PostgreSQL 16 (fresh, legacy backfill, downgrade/re-upgrade); run a backup before deploying migrations with real data.
- [ ] Never run `seed-demo`, `reset-demo`, or `flask db downgrade` on production: the downgrade drops 2.0 tables and data.
- [ ] Keep the database plan and region consistent with the web service; review Render access controls (team members, 2FA on Render/GitHub accounts).
- [ ] Rotate database credentials if exposed and update `DATABASE_URL` / blueprint linkage.

### Monitoring and response

- [ ] Uptime check against `/healthz` (expects HTTP 200 and `{"status":"ok","database":"ok"}`).
- [ ] Review Render logs for `health_failed`, `request_failed`, `payment_provider_error`, `payment_provider_unreachable`; request logs include `request_id`, path, status and duration.
- [ ] After any incident, review `audit_events` (login, team changes, payments, refunds, returns, Tally/gst exports) and rotate affected secrets.
- [ ] Keep dependencies updated deliberately (`requirements.txt` is pinned) and re-run `./.venv/bin/python -m pytest -q` after upgrades.

---

## 5. Known limitations to communicate to users

- BizNova prepares GST working papers but does **not** file returns; verify figures with your tax professional before filing.
- Tally exports are generated in standard Tally XML/XLSX/CSV shapes but have not been import-tested against a live TallyPrime installation; validate before relying on them.
- Razorpay live flows have not been exercised against a real merchant account in this environment; verify in test mode first.
- AI insights are deterministic calculations; no external AI service is integrated despite reserved config keys.
- CSP inline allowances remain as noted above.
- `docs/guide.md` contains older single-owner/SQLite instructions; this document and `README.md` govern production PostgreSQL operation.
