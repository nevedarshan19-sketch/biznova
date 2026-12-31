# BizNova Commercial 1.0 — trials, plans, SaaS billing and platform console

This document describes the commercial layer added on top of the existing BizNova
multi-workspace ledger. It is additive: all existing tenant data, customer invoice
payments, GST, returns, Tally, shop and assistant features were preserved.

## 1. What is implemented

| Area | Implementation |
| --- | --- |
| Tenant trial | 60-day default trial stored in UTC on the `tenants` row (`trial_started_at`, `trial_ends_at`). Starts once at workspace signup; never resets on login, new users or new sessions. Configured by `TRIAL_DAYS` (1–60) or the platform console setting for **new** workspaces only. |
| Existing tenants | Migration `a7c4d9e2b6f1` marks every existing tenant `is_grandfathered = true`. Grandfathered workspaces stay legacy-active with every feature and unlimited users/branches. A tenant with no trial timestamps, no plan code and no plan expiry is also treated as legacy (covers the default workspace in tests/local installs). |
| Trial extensions | Platform-admin only, on `/platform`, with a mandatory reason. Each extension is 1–60 days, total extension budget is capped at 60 days per tenant, and every extension is audited (`trial.extended`). Active paid plans and legacy/grandfathered workspaces cannot be extended. |
| Trial notifications | Persistent in-app notifications at 30, 15, 7, 3, 2 and 1 days left, plus expiry, trial-extension and billing-payment notifications. Deduplicated per tenant + key, with mark-read and mark-all-read. |
| Expiry enforcement | Backend guards block new business writes and paid features after trial/plan expiry, returning a locked/upgrade page (`402`) or JSON (`402`, `code: trial_expired`) for assistant/API endpoints. Login, billing, account security, read-only records and exports stay available. |
| Plan entitlements | Configurable per plan in the `plans` table and editable in the platform console. Enforced server-side per route and for team/branch creation. Locked features show available upgrade plans. |
| Business types | 14 business types selected at signup drive product defaults (unit, GST rate, category), terminology, dashboard onboarding and modules. `salon`, `services` and `wholesale` disable the digital-shop module (routes return `404` and UI links are hidden). Only existing BizNova capabilities are listed; no batch/expiry/prescription/table/job-card features are claimed. |
| SaaS billing | Separate from customer invoice payments. Dedicated `BILLING_RAZORPAY_*` credentials, own `billing_orders` and `billing_webhook_events` tables, server-created Razorpay orders, server-side checkout signature verification plus provider payment lookup, HMAC-verified webhook endpoint `/billing/webhooks/razorpay`, idempotent webhook delivery, duplicate-payment rejection, pending-order reuse/cancel and 30-day period tracking. |
| Platform console | Separate `PlatformAdmin` table and session keys, `/platform/login` and `/platform`. Workspace sessions cannot open it and platform sessions do not authenticate tenant routes. CSRF-protected forms, login rate limiting, dummy-hash timing equalisation, audited actions. |

### Plan catalogue (defaults)

| Plan | Price | Features | Limits |
| --- | --- | --- | --- |
| Starter | ₹199/month | `core`, `reports`, `exports`, `shop` | 3 users, 1 branch |
| Professional | ₹399/month | Starter + `gst`, `returns`, `insights`, `assistant` | 10 users, 3 branches |
| Business | ₹799/month | Professional + `tally` | 50 users, 10 branches |
| Free trial | ₹0 | All features | 10 users, 3 branches |
| Expired | — | None; read-only + exports only | 0 users, 0 branches |
| Legacy/grandfathered | ₹0 | All features | Unlimited |

`core` cannot be removed from a plan in the platform console. Limits may be left
blank for unlimited. Plans are seeded from code defaults and persisted to the
`plans` table the first time the console saves them or `flask --app run seed-plans`
is run.

### Feature → route enforcement (summary)

- `core`: products/catalog writes, sales, purchases, expenses, cash/payment recording (all block on expiry via `active_required`).
- `shop`: `/shop/*` routes require both the business-type module and the `shop` feature; writes require an active trial/plan.
- `gst`: `/gst` and exports require `gst`; read/export endpoints allow expired workspaces.
- `returns`: `/returns` and create/detail require `returns`; creation also requires an active trial/plan.
- `insights`: `/insights` requires `insights`.
- `assistant`: all assistant endpoints require `assistant`, with JSON `403`/`402` for API calls and locked page for UI routes.
- `tally`: `/tally` preview and mapping writes require `tally`; `/tally/export` allows expired workspaces (data export) but still requires the feature on non-expired plans.
- `reports`/`exports`: `/reports` and CSV exports require `reports` and allow expired workspaces.

## 2. Billing flow and CSP constraint

BizNova keeps a strict Content Security Policy (`script-src 'self'; style-src 'self'`,
no inline scripts/styles/handlers). Razorpay's hosted `checkout.js` is an external
script and is therefore **not** loaded or allowed.

The implemented subscription flow is:

1. Workspace owner selects a plan on `/billing` → `POST /billing/checkout`.
2. Server creates a Razorpay order via `POST {BILLING_RAZORPAY_API_BASE}/orders` with
   amount in paise, currency `INR`, a unique receipt, and notes identifying
   `tenant_id`, `plan_code` and `product=biznova_saas`. The provider response is
   validated (amount/currency/id) before a `billing_orders` row is stored.
3. The owner completes payment through Razorpay's own flow (or a future server-side
   hosted payment page) and submits the provider identifiers
   (`razorpay_order_id`, `razorpay_payment_id`, `razorpay_signature`) on
   `/billing/checkout/<order_id>`.
4. The server verifies the HMAC-SHA256 signature with `BILLING_RAZORPAY_KEY_SECRET`,
   then performs a provider `GET /payments/<id>` check confirming the payment id,
   order id, `captured`/`paid` status, amount and currency before activating the plan.
5. Webhooks posted to `/billing/webhooks/razorpay` are verified with
   `BILLING_RAZORPAY_WEBHOOK_SECRET` over the raw body. Supported events:
   `payment.captured`, `order.paid`, `payment.failed`. Event IDs are taken from
   `X-Razorpay-Event-Id`, the payload `id`, or a body hash; re-delivery is idempotent.
   Amount/currency mismatch, unknown orders, unpaid events and duplicate provider
   payment IDs never activate a plan.

A payment captured by webhook and later verified in the checkout form (or vice
versa) activates exactly once. A 30-day period is granted from payment time, or from
the current period end when renewing the same plan within the 7-day renewal window.
A pending order for the same plan is reused; a different plan is refused until the
pending order is paid or cancelled. Only the workspace owner (`settings.manage`) can
create, verify, cancel orders or export billing history.

**Limitation:** because `checkout.js` is blocked by CSP, the checkout page does not
render an embedded card/UPI form. Completing the payment requires a Razorpay-side
payment flow that yields the order/payment/signature identifiers. Do not weaken the
CSP to embed the script.

## 3. Configuration

Add to `.env` / Railway variables (see `.env.example`):

| Variable | Purpose |
| --- | --- |
| `TRIAL_DAYS` | Default trial length for new signups (1–60, default `60`). Platform console setting overrides once saved. |
| `BILLING_RAZORPAY_KEY_ID` | Dedicated Razorpay key id for SaaS subscription billing (public; shown on checkout). Test mode only until owner KYC/approval. |
| `BILLING_RAZORPAY_KEY_SECRET` | Dedicated Razorpay key secret (server-side only). |
| `BILLING_RAZORPAY_WEBHOOK_SECRET` | Secret configured for the billing webhook endpoint. |
| `BILLING_RAZORPAY_API_BASE` | API base, default `https://api.razorpay.com/v1`. |

These are intentionally separate from `RAZORPAY_*`, which are used for customer
invoice payments only. Leaving billing credentials blank keeps online subscription
billing disabled; workspaces can still use the trial and owners see a clear
"not configured" message.

### Razorpay webhook setup (test mode)

- URL: `https://<your-host>/billing/webhooks/razorpay`
- Events: `payment.captured`, `order.paid`, `payment.failed`
- Secret: same value as `BILLING_RAZORPAY_WEBHOOK_SECRET`
- Keep the customer-payment webhook URL `/webhooks/razorpay` separate.

## 4. Platform console operations

Create the first operator (separate password policy: 12–128 chars, upper/lower/digit/symbol):

```sh
flask --app run create-platform-admin
flask --app run seed-plans
```

- Login: `/platform/login` (rate limited per client IP).
- `/platform`: tenant list with status/trial end/extension days, default trial-days
  form, per-tenant trial extension form (reason required), and per-plan feature/limit
  editor.
- Every mutation is audited in `audit_events` (`platform.admin_created`,
  `platform.login`, `platform.logout`, `platform.trial_days_updated`,
  `platform.plan_updated`, `trial.extended`, `billing.*`).
- The console session keys (`platform_admin_id`, `platform_admin_stamp`) are separate
  from tenant session keys and are not accepted by tenant authentication.

## 5. Migration

- Revision: `a7c4d9e2b6f1_commercial_v1_trials_plans_billing.py`
- Down revision: `f3b8c2a1d4e9` (Universal AI 3.0 tables migration present in this
  working branch but **not yet committed** with the commercial files).
- Additive changes: `tenants` columns `business_type`, `trial_started_at`,
  `trial_ends_at`, `trial_extended_days`, `is_grandfathered`, `plan_code`,
  `plan_started_at`, `plan_expires_at`; new tables `platform_admins`,
  `platform_settings`, `plans`, `billing_orders`, `billing_webhook_events`,
  `tenant_notifications` with indexes/constraints.
- Existing tenants are updated to `is_grandfathered = true` during upgrade.
- Downgrade removes the new tables and tenant columns; verified on SQLite with
  pre-existing tenant rows (rows preserved, legacy entitlements remain after
  re-upgrade).

**Deployment dependency:** because the commercial migration revises
`f3b8c2a1d4e9`, deploying the commercial migration alone (without that revision in
the repository) will fail Alembic resolution. Deploy the pending Universal AI 3.0
migration together with Commercial 1.0, or rebase the commercial migration onto the
currently deployed head before deploying. Never run `flask db downgrade` against
production data.

## 6. Notifications and limitations

- Notifications are in-app only (`tenant_notifications`). No email/SMS provider is
  implemented, so email delivery of trial warnings is not available.
- There is no recurring auto-charge / Razorpay subscription mandate; each monthly
  payment is a fresh server-created order and renewal reminder. Renewal requires the
  owner to complete payment within the 7-day window; after expiry the workspace is
  read-only until payment.
- No Razorpay Checkout JS in-app due to strict CSP (see §2).
- Business-type industry features not implemented (batch/expiry tracking,
  prescriptions, restaurant tables/KOT, job cards) are deliberately not claimed.
- The platform console has no separate admin MFA yet; use a strong unique password
  and restrict access at the network/proxy layer if needed.
- `TRIAL_DAYS` and the platform console setting affect only new workspaces; changing
  them never alters or resets an existing workspace's trial end.

## 7. Tests

Commercial coverage lives in `tests/test_commercial_v1.py` (22 tests): trial start
and non-reset, configurable duration bounds, grandfathering/migration rule, expiry
read/write/export behaviour, plan feature gates and upgrade pages, milestone
notifications/dedupe/read/tenant isolation, team and branch limits, platform auth
separation/CSRF/rate limiting, audited trial extensions and plan configuration,
billing order creation/validation/reuse, checkout signature+provider verification,
webhook signature/idempotency/failure/duplicate-payment handling, renewal window,
order cancel/export scoping, business-type catalogue/signup redirects/UI, and strict
CSP on all new pages.
