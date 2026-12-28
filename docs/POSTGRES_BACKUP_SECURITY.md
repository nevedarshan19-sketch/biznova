# PostgreSQL Backup, Restore and Security Notes (BizNova 2.0)

Current production is **Railway (web app + volume) + Neon PostgreSQL**. The earlier Render deployment
notes are kept in [`DEPLOYMENT_RENDER.md`](DEPLOYMENT_RENDER.md) as legacy reference. Local SQLite backup
(`python -m flask --app run backup <new-file.sqlite>`) remains available for SQLite installations.

---

## 1. What production stores

| Data | Location | Backup required |
| --- | --- | --- |
| Business data (workspaces, products, invoices, returns, payments, GST/Tally records, audit log, users) | Neon PostgreSQL `biznova_db` on branch `main` (project `frosty-scene-20333122`) | Yes — `pg_dump` (below) or Neon branch/restore features |
| Product image files and thumbnails | Railway persistent volume `biznova-volume` at `/var/data`, files under `/var/data/uploads` | Yes — separate from the database; requires volume export |
| Configuration and secrets | Railway service variables (`SECRET_KEY`, `CREDENTIAL_ENCRYPTION_KEY`, `DATABASE_URL`, …) | Store copies in the owner's password manager; Railway encrypts variables at rest |
| Fictional demo snapshot | Not used by production; `deploy/biznova_demo.sqlite` was removed from the release tree | N/A |

Database rows reference image files by `storage_key` / `thumbnail_key`. Back up the database and the
uploads volume as a matched pair: restoring one without the other yields missing images or orphaned files.

---

## 2. Backups

### 2.1 Neon managed features

Neon provides point-in-time restore/branching depending on plan and retention settings (check the Neon
dashboard for the current project). Do **not** rely on managed restore alone: keep your own periodic
`pg_dump` copies on the owner's machine or encrypted storage.

### 2.2 Manual `pg_dump` (recommended before every deploy and on a schedule)

Requirements: PostgreSQL client tools (`pg_dump`, `pg_restore`, `psql`) installed locally. Use the Neon
connection string with TLS (`sslmode=require&channel_binding=require`). Keep the URI in a mode-600 file
(`~/.config/biznova/neon/main_uri.txt`) or a password manager; never paste it into tickets, chat or commits.

```sh
# Never echo or print the URI; feed it from the protected file.
export BIZNOVA_DB_URL="$(cat "$HOME/.config/biznova/neon/main_uri.txt")"

STAMP="$(date +%Y%m%d-%H%M%S)"
OUT="$HOME/Backups/biznova/prod-$STAMP"
mkdir -p "$OUT" && chmod 700 "$OUT"
pg_dump "$BIZNOVA_DB_URL" --format=custom --no-owner --no-privileges --file "$OUT/biznova_prod.dump"
shasum -a 256 "$OUT/biznova_prod.dump" > "$OUT/biznova_prod.dump.sha256"
pg_restore --list "$OUT/biznova_prod.dump" > "$OUT/pg_restore.list"
test -s "$OUT/biznova_prod.dump" && test -s "$OUT/pg_restore.list"
```

- Store dumps encrypted (age, GPG or an encrypted disk) in at least two places (e.g. encrypted cloud
  storage + offline copy).
- Restrict permissions (`chmod 600`), and delete old dumps according to your retention policy.
- Test a restore at least monthly; an untested backup is not a backup.
- Verified backup from the 2026-12-28 production audit:
  `~/Backups/biznova/final-audit-20261228-170142` (`biznova_prod.dump` 130,312 bytes, matching
  `.sha256`, `pg_restore.list` with 319 entries). A `latest` symlink points at the newest backup.

### 2.3 Product image files (Railway volume)

The volume is attached to the single `biznova` service at `/var/data`; uploads live in
`/var/data/uploads`. Archive it and transfer over an encrypted channel periodically, and always right
after a database dump:

```sh
railway ssh          # requires the owner to register an SSH key with Railway first
tar -C /var/data -czf /tmp/biznova-uploads-$(date +%Y%m%d-%H%M%S).tgz uploads
```

Without SSH access, download the original images through the authenticated product/API UI or use the
Railway dashboard's volume browser/logs if available. As of the 2026-12-28 audit, `railway ssh` returned
`signup_required` (owner-only step), so the volume was not inspected directly.

> Missing image note: database row `product_images.id=2` (tenant 3, product 1 `Notebook-A4`, storage key
> `3/107057ad9bb68c96e16dfd09908b9841.jpg`, original filename `Screenshot 2026-12-20 104647.png`,
> 60,912 bytes, 576×556, SHA-256 `b29f74bb5c1a508f2090ba8ff0ada6d3fd292feb827e4b5ce4360a02fdf8ba95`)
> points to a file that was lost when the earlier Render instance used an ephemeral disk. No original
> exists in the repository, git history, local backups, or home-directory searches. Restore only by
> re-uploading the original from the owner's device; never substitute or fabricate an image.

### 2.4 PostgreSQL integrity/maintenance checks

SQLite-only commands (`backup`, `reconcile-stock`, `seed-demo`, `reset-demo`) refuse or do not apply to
PostgreSQL. Use read-only PostgreSQL queries instead:

```sh
psql "$BIZNOVA_DB_URL" -X -c "SELECT version();"
psql "$BIZNOVA_DB_URL" -X -c "SELECT version_num FROM alembic_version;"
psql "$BIZNOVA_DB_URL" -X -c "SELECT count(*) AS tables FROM information_schema.tables WHERE table_schema='public';"
# Stock ledger reconciliation query (tenant-scoped totals vs movement sums)
psql "$BIZNOVA_DB_URL" -X -c "
SELECT p.tenant_id, p.id AS product_id, p.current_stock, COALESCE(SUM(m.quantity_change), 0) AS ledger_sum
FROM products p LEFT JOIN stock_movements m ON m.product_id = p.id
GROUP BY p.tenant_id, p.id, p.current_stock
HAVING p.current_stock <> COALESCE(SUM(m.quantity_change), 0);"
```

An empty result for the reconciliation query means product totals match the movement ledger. Observed on
2026-12-28: PostgreSQL 18.7, Alembic `b2d717e3d155`, 27 public tables, working tree clean of unintended data.

---

## 3. Restore procedures

### 3.1 Restore into a new database/branch (recommended)

Never overwrite the live database during testing. Create a fresh Neon branch (or disposable PostgreSQL
database/container) and restore there first.

```sh
# Example: a disposable local PostgreSQL container or a new Neon branch database
createdb -h <host> -U <user> biznova_restore_test
pg_restore --no-owner --no-privileges --dbname "postgresql://<user>:<password>@<host>:5432/biznova_restore_test" \
  "$HOME/Backups/biznova/<backup>/biznova_prod.dump"
```

Then point a staging app instance at the restored database (`DATABASE_URL=...`) and run:

```sh
flask --app run db upgrade   # no-op if the dump is current; applies newer migrations otherwise
```

Verify: login, workspace isolation, product images (with the matching uploads copy), invoice totals,
payments, Tally/GST exports. Only then consider promoting the restored database (update Railway
`DATABASE_URL` and redeploy) and, if applicable, restore the matching `/var/data/uploads` copy.

### 3.2 Full disaster recovery (new Railway service/Neon project)

1. Create a new Neon project/database (or branch) and restore the latest dump into it.
2. Create/restore the Railway service with the same variables (`SECRET_KEY`, `CREDENTIAL_ENCRYPTION_KEY`,
   `ALLOW_SIGNUP`, `PROXY_FIX_HOPS=1`, `CLIENT_IP_HEADER=X-Real-IP`, `SESSION_COOKIE_SECURE=true`,
   `DEMO_MODE=false`, `UPLOAD_DIR=/var/data/uploads`), attach a volume at `/var/data`, and restore the
   matching `uploads/` archive.
3. Point `DATABASE_URL` at the restored database; deploy and check `/healthz` and `/readyz`.
4. **Keep the same `SECRET_KEY` and `CREDENTIAL_ENCRYPTION_KEY`** with the restored database, otherwise
   sessions are invalid and encrypted provider/MFA secrets stored in the database cannot be decrypted.
5. Verify a product image loads and a test login works; update the Razorpay webhook URL if the hostname
   changed.

### 3.3 Restoring local SQLite (for reference)

SQLite-only, unaffected by production:

```sh
# Stop the app writing to the database first; use a NEW destination for backup
python -m flask --app run backup backups/biznova-backup.sqlite
# Restore = copy the verified backup over the old file while the app is stopped, then:
python -m flask --app run reconcile-stock
```

Backups contain password hashes and business data. Keep them private. Do not rename a real database to
`biznova_demo.sqlite`.

---

## 4. Security hardening checklist

### Secrets and encryption

- [ ] `SECRET_KEY` is a random 32-byte hex value (`secrets.token_hex(32)`); `replace-with…` placeholders
      are rejected at startup. Keep a copy in the password manager.
- [ ] `CREDENTIAL_ENCRYPTION_KEY` is a Fernet key. It encrypts stored Razorpay key/webhook secrets, TOTP
      secrets and recovery codes. Keep it in the password manager.
- [ ] Changing `CREDENTIAL_ENCRYPTION_KEY` (or `SECRET_KEY` when `CREDENTIAL_ENCRYPTION_KEY` is blank)
      makes existing encrypted secrets unreadable; users must re-enter Razorpay credentials and MFA may
      need to be re-enrolled.
- [ ] Never commit `.env`, dumps, uploads, keys, or `~/.config/biznova/` files. `.gitignore` excludes
      `.env`, `instance/`, `artifacts/` and temporary files; review `git diff --cached` before every push.
- [ ] Rotate any credential that was ever exposed (legacy Render API key, Gmail password/2FA) and remove
      unused legacy services/keys. Rotate Razorpay keys/webhook secret if ever exposed.

### Application controls verified in this release

- [ ] **Webhook tenant isolation:** a tenant's Razorpay webhook secret can only sign events that
      reference that tenant's payment/refund (or the deployment-level `RAZORPAY_WEBHOOK_SECRET`). Another
      workspace's secret is rejected with 401 before any state changes.
- [ ] **Capture idempotency:** `captured`, `partially_refunded` and `refunded` payments are terminal;
      replayed capture webhooks (even with new event IDs) and repeated checkout verification cannot
      re-credit a refunded invoice.
- [ ] **Webhook locking:** PostgreSQL advisory lock is taken on the tenant that owns the referenced
      payment, so webhook capture serializes with checkout verification, refunds and manual reconciliation.
- [ ] **MFA hardening:** pending MFA challenges expire after `MFA_PENDING_SECONDS` (default 300 s) and
      code attempts are rate-limited per client IP + user (`MFA_MAX_ATTEMPTS`, default 5 per 300 s);
      repeated failures clear the pending challenge.
- [ ] **Login throttling:** per-IP bucket (`LOGIN_MAX_ATTEMPTS`, default 5/10 min) plus per-username
      bucket (`LOGIN_ACCOUNT_MAX_ATTEMPTS`, default 10/10 min) slow distributed guessing. Successful
      signup does not clear the IP login bucket. Successful login clears both buckets for that
      user/IP.
- [ ] **Service-layer RBAC:** team, branch and payment service functions enforce `team.manage`,
      `branches.manage`, `payments.manage` and `payments.refund` even if a route forgets its decorator.
- [ ] **Headers & CSP:** strict `script-src 'self'; style-src 'self'`, `nosniff`, `X-Frame-Options: DENY`,
      `Referrer-Policy: same-origin`, `Permissions-Policy`, HSTS in secure-cookie deployments,
      `Cache-Control: no-store` on every non-static response (including authenticated product media).
- [ ] **CSRF & uploads:** global CSRF protection (only the HMAC-verified Razorpay webhook is exempt);
      uploads are byte-validated, re-encoded to JPEG, capped, stored under random tenant-scoped keys and
      served only after login + `catalog.view` + tenant check.
- [ ] **Open redirects:** `next` and `Referer` based redirects are constrained to same-origin paths.
- [ ] **Password policy:** signup, team creation and password change all require 12–128 characters with
      upper, lower, digit and symbol.
- [ ] **Secrets:** no hardcoded secrets in config; startup refuses empty/placeholder `SECRET_KEY`;
      `DEBUG=False`; generic error pages; secrets stored Fernet-encrypted and never echoed to templates.

### Rate limiting / client IP notes

- Production uses `RATE_LIMIT_BACKEND=db` (shared through SQL) and `CLIENT_IP_HEADER=X-Real-IP` with
  `PROXY_FIX_HOPS=1`. Live testing confirmed clients cannot spoof `X-Real-IP`/`X-Forwarded-For` through
  the Railway edge: the recorded throttle key was the real egress IP.
- `login_attempts` rows are stored per bucket in the database and pruned opportunistically as older rows
  expire; keep the table within Neon free storage by not lowering `*_WINDOW_SECONDS` to extreme values.

### Backups & operations

- [ ] Schedule regular Neon dumps (and uploads volume archives) and test a restore into a disposable
      branch/database at least monthly.
- [ ] Keep at least one verified backup off the Railway/Neon accounts (encrypted local or encrypted cloud).
- [ ] Monitor `/healthz`/`/readyz`; `{"status":"degraded","database":"unavailable"}` with 503 indicates a
      database connectivity problem.
- [ ] Review Railway/Neon logs after deploys for errors, 5xx responses or unexpected auth failures.
- [ ] Keep free-tier usage under limits; do not enable paid upgrades without owner approval.
- [ ] Owner-only pending actions are listed in
      [`DEPLOYMENT_RAILWAY_NEON.md`](DEPLOYMENT_RAILWAY_NEON.md#7-owner-only-actions-not-performed-autonomously).
