# Cash Payment Management & Read-Only AI Business Assistant

This document covers the two additive features added on branch `feature/cash-payments-ai-assistant`:

1. **Cash Payment Management** — recording cash received against invoices, cash book analytics and history.
2. **AI Business Assistant** — a read-only chat/voice panel that answers from real workspace data and guides staff through the app.

Neither feature adds a database migration, changes existing routes, alters GST/inventory calculations, or changes the UPI/Razorpay workflows.

---

## 1. Cash Payment Management

### What exists

| Where | What it does |
| --- | --- |
| `/sales/new` | `Payment received now` section with **Payment method** — Cash, UPI, Razorpay, Card/bank/other — and **Amount received now**. Cash received creates a real captured `CASH` payment in the same transaction as the sale; UPI/other is left unpaid and taken to invoice reconciliation; Razorpay is left unpaid and taken to the invoice Payments section. |
| `/payments/sales/<invoice_id>/cash` | Record cash against any unpaid or partly paid invoice. Supports full, partial and multiple cash receipts. Requires an explicit "I counted this cash and received it" confirmation. |
| `/payments` | Unpaid invoices list now shows a **Cash** action next to **Reconcile**; header links to the **Cash book**. |
| `/sales/<id>#payments` (and purchase/return detail pages) | Link to **Record cash payment** for outstanding invoices; cash rows show their `CASH-…` reference and can be refunded with a required cash refund reference. |
| `/payments/cash` | **Cash book & collections**: cash collected today, this week and this month; cash pending (always ₹0, because cash is only counted once physically recorded); open invoice balance across all methods; captured payments net of refunds broken down by cash / UPI-online / other card-bank; and a searchable, date-filterable, paginated cash transaction history. |
| Tally export (`/tally`) | Cash receipt vouchers debit the mapped **cash** ledger (`ledger` mapping for `cash`, default `Cash Account`); cash refund vouchers credit that same ledger. Digital receipts continue to use the bank ledger. |

### Financial rules enforced in the service layer

- Every cash receipt is stored as a `Payment` row with `provider="cash"`, `method="CASH"`, `status="captured"`, and a unique reference `CASH-<tenant_id>-<payment_id:06d>` in `provider_order_id`.
- Money is integer paise only. Amounts must be greater than zero and cannot exceed the invoice's outstanding balance. Future payment dates are rejected.
- Cash is applied only through the existing capture/recalculation path, so invoice `amount_paid_paise` and `payment_status` update atomically with the payment row.
- Retrying the same request key with the same details returns the original payment (`created=False`) — including when the first request fully settled the invoice. Reusing a key with different details is rejected. Duplicate full-payment and partial-payment submissions never create a second payment.
- Voiding an invoice that has recorded payments is refused ("Reverse or remove recorded payments before voiding this sale.").
- Refunds of cash payments follow the manual-refund path and require a manual refund reference; the refund method is recorded as `CASH`.
- Every cash payment writes an audit event (`cash.payment_recorded`) with invoice, amount, date, reference, staff member, outstanding before/after and note.
- Cash analytics and history come **only** from captured/partially-refunded/refunded payment rows on completed sales, in the workspace's timezone. Pending, failed, voided and created payment rows and voided invoices are excluded; refunded cash remains visible with the refunded amount and net figure.
- Permissions: viewing the cash book uses `payments.view`; recording cash uses `payments.manage`. All queries are tenant-scoped.

### Data model

No new table, column or migration. The existing `Payment` table holds cash payments. New constants `PAYMENT_METHOD_CASH = "CASH"`, `PAYMENT_METHOD_UPI = "UPI"` and `PAYMENT_METHODS` are exported from `app.models.payments`.

### Legacy behaviour preserved

If a caller creates a sale with no `payment_method` field, the previous behaviour is kept: the submitted `amount_paid` is stored directly on the invoice as before. The new method selector always sends a method (`cash` by default), so interactive users get recorded cash payments or explicitly unpaid digital invoices.

---

## 2. AI Business Assistant

### What exists

- A floating **Ask BizNova** button at the bottom-right of authorised workspace pages opens a compact chat/voice panel. It is not rendered on public/auth pages and is hidden for users without `assistant.view`.
- **Permissions:** `assistant.view` is granted to the owner (via `*`) and to manager, accountant, cashier and inventory-manager roles.
- Panel controls: quick-question chips, text input and send, microphone start/stop listening, spoken-answers toggle (persisted per browser), minimize/expand, close, and Escape-to-close with focus restored to the launcher.
- **Voice (zero-cost, updated):** uses the browser's Web Speech API (`SpeechRecognition` / `webkitSpeechRecognition`) for speech-to-text and `speechSynthesis` with dynamically detected device voices for spoken responses; voice input is available for English, Hindi, Marathi and Hinglish. Paid TTS/STT providers are disabled, and no paid credentials are read. Spoken text expands `₹`, percentages and numbers into Indian-numbering words (lakh/crore) for clearer pronunciation; `₹` is never sent raw to speech. Where the browser does not support voice, the microphone shows a clear message and text chat continues to work. Microphone errors (permission denied, no speech, no device, network, busy) each show specific guidance. No audio is recorded or stored by BizNova. Optional offline server TTS is available only when the owner installs Piper locally. See [`ZERO_COST_VOICE.md`](ZERO_COST_VOICE.md) for full design, settings and limitations.
- **Header:** `Permissions-Policy` is now `camera=(), microphone=(self), geolocation=()`, so only this origin may request the microphone. CSP stays strict (`script-src 'self'; style-src 'self'`), and all assistant responses are rendered with `textContent` only.

### Backend

| Endpoint | Method | Purpose |
| --- | --- | --- |
| `/assistant/status` | `GET` | Configuration status, quick questions. Never returns the API key, base URL or any secret. |
| `/assistant/chat` | `POST` | JSON `{"message": "..."}` (1–500 characters). Requires login, `assistant.view` permission and CSRF (`X-CSRFToken` from the page's `csrf-token` meta tag). |

- **Authentication:** unauthenticated requests get `401` JSON (`code: unauthenticated`); a role without `assistant.view` gets `403` (`code: forbidden`).
- **Rate limit:** per user + client IP (default 30 requests per 60 seconds, configurable). Exceeding it returns `429` with `Retry-After` and `code: rate_limited`.
- **Input validation:** malformed JSON / non-string / empty / over-500-character messages return `400` with a specific code. Nothing about the question text is logged.
- **No mutation path:** the assistant has no write functions. Requests such as "record a cash payment", "mark all invoices paid", "delete product", "void the sale", "update the price" are refused and answered with the real app route/steps for the user to do it themselves. Tests assert the database row counts and amounts are unchanged after these requests.

### How answers are produced

1. **App guide questions** ("How do I record a cash payment?", "How do I export to Tally?", etc.) are answered locally from a verified guide that cites real routes in the app map.
2. **Data questions** are answered locally by querying the workspace's own records through the same services/reports used by the UI. No provider is required for these. Supported areas include:
   - business summary, sales revenue, collections (actual captured payments net of refunds), cash summary, cash flow vs estimated operating surplus, purchases, expenses, estimated operating surplus/profit estimate, outstanding invoices;
   - stock status distinguishing **in stock** (above low-stock threshold), **low stock** (above zero, at or below threshold) and **out of stock** (current stock ≤ 0), plus lookup of a specific product by name/SKU;
   - top products (last 30 days), GST working estimate for the month, returns/credit notes in the last 30 days, and the workspace's own 7-day sales trend (explicitly labelled as recorded sales, not external market data).
   - Sales **revenue** (completed invoices incl. GST), **collections** (captured payments net of refunds by payment date), **purchases** (completed bills), **expenses** (active entries) and **estimated operating surplus** (revenue − purchases − expenses, not formal accounting profit) are kept distinct in answers.
3. **External market/competitor/trend questions** return a clear "external market data is unavailable here" answer with no invented numbers, sources or dates.
4. **Free-form questions** (e.g. "Tell me about my working capital position"): if `AI_API_KEY` is configured, BizNova sends the question plus a compact, **sanitised aggregate snapshot** to an OpenAI-compatible `/chat/completions` endpoint. The snapshot excludes customer names, GSTINs, phone numbers, invoice numbers, staff names and secrets. The system prompt forbids changing records, inventing numbers, and exposing configuration. If the provider errors or returns malformed data, the API returns `502` (`code: provider_unavailable`) with a safe message; the UI offers **Try again**, and local data/guide answers keep working. If no key is configured, the user sees a clear setup notice naming `AI_API_KEY` (never a key value) and local answers still work. If `AI_ASSISTANT_ENABLED=false`, `/assistant/chat` returns `503` and the panel shows a disabled notice.

### Optional AI provider configuration (owner-only)

Set these in the backend environment (for production, in the Railway `biznova` service variables). Never add them to templates, JavaScript or the `PUBLIC_` namespace.

| Variable | Required | Default | Notes |
| --- | --- | --- | --- |
| `AI_API_KEY` | for free-form AI | blank | Server-side bearer key for an OpenAI-compatible provider. Blank disables external calls and shows the configuration notice for free-form questions. |
| `AI_MODEL` | no | `gpt-4o-mini` | Model name passed in the request. |
| `AI_BASE_URL` | no | `https://api.openai.com/v1` | Base URL of an OpenAI-compatible API. The assistant calls `<base>/chat/completions`. |
| `AI_PROVIDER` | no | `openai-compatible` | Label shown in the configured status message. |
| `AI_ASSISTANT_ENABLED` | no | `true` | Set `false` to hide/disable the assistant entirely. |
| `AI_TIMEOUT_SECONDS` | no | `20` | Provider timeout (clamped 5–60 s). |
| `ASSISTANT_RATE_LIMIT` | no | `30` | Requests per user+IP per window. |
| `ASSISTANT_RATE_WINDOW_SECONDS` | no | `60` | Rate-limit window in seconds. |

Legacy `AI_PROVIDER_API_KEY` and `AI_PROVIDER_URL` are still read as fallbacks when the new variables are blank.

Example (OpenAI-compatible provider):

```sh
# In the Railway service variables (or local .env)
AI_ASSISTANT_ENABLED=true
AI_PROVIDER=openai-compatible
AI_API_KEY=<owner-supplied key>
AI_MODEL=gpt-4o-mini
AI_BASE_URL=https://api.openai.com/v1
```

No secret is returned by `/assistant/status`, embedded in pages/assets, or written to logs. Provider request/response failures are logged with generic event names only. The snapshot and prompt are built server-side; the assistant never asks the browser to call the provider directly.

---

## 3. Testing

- `tests/test_cash_payments.py` — 13 tests: sale-form cash full/partial capture, digital methods staying unpaid with correct redirects, legacy blank-method compatibility, full/partial/multiple cash receipts, idempotent retries (including replay of a payment that settled the invoice), key-reuse rejection, validation rules, cash dashboard analytics/history/refund/voided-sale exclusion/outstanding balance, history filters and CSP safety, RBAC, tenant isolation, Tally cash/bank ledger routing and XML.
- `tests/test_ai_assistant.py` — 20 tests: unauthenticated `401`, missing-permission `403` and hidden panel, panel assets only on authorised authenticated pages, CSRF requirement, strict CSP and `Permissions-Policy` header, status/missing-key/disabled behavior with no secret leakage, provider failure and malformed-response handling without logging questions, sanitised snapshot content, seeded DB analytics accuracy (sales vs collections vs cash vs purchases vs expenses vs surplus), stock in/low/out distinctions, product lookup, market unavailability, action refusal with unchanged database counts/amounts, real guide routes and UI labels, input validation, rate limit `429` with `Retry-After`, tenant isolation.
- `scripts`-based local browser QA (run outside the repo test suite, disposable SQLite DB): assistant launcher/panel open, text chat with real data, XSS-safe rendering, provider failure + retry, minimize/Escape/close behaviour, unsupported-voice fallback, fake Web Speech microphone flow (start/stop, transcript → answer → spoken response), TTS toggle persistence, microphone permission denial, mobile 390 px layout with no overflow, cash book/form flows, double-submit replay, and sale-form method selector. All checks passed with no uncaught page/console errors (aside from the intentionally injected `502` response).

Run the full suite locally:

```sh
.venv/bin/python -m pytest -q
```

Latest result: **244 passed** (2026-12-29).

### Compatibility

- Alembic head remains `e9a1c4d72b30`; no new revision was created. `flask --app run db upgrade` is a no-op for these features, and existing production data is untouched.
- Existing UPI reconciliation, Razorpay adapter/webhooks, GST, inventory, reports, Tally and auth suites continue to pass unchanged.
- `Permissions-Policy` changed only to allow microphone for the same origin (`microphone=(self)`); camera and geolocation stay disabled.

---

## 4. Deployment

1. Commit the changes on `feature/cash-payments-ai-assistant` (or merge to `main` through your normal review).
2. Optionally back up production first (Neon dump + volume snapshot as described in `docs/POSTGRES_BACKUP_SECURITY.md`).
3. Deploy from the repository root:

   ```sh
   export PATH="$HOME/.local/node-v22/bin:$PATH"
   railway up -p 1b6aced5-ec51-487e-859a-4492f476d8f1 -s biznova -e production -d
   ```

4. Optional: add `AI_API_KEY` (and optionally `AI_MODEL`, `AI_BASE_URL`, `AI_PROVIDER`) to the Railway `biznova` service variables to enable free-form AI answers. No key is required for the assistant panel to load, answer data/guide questions, or for cash management.
5. Verify:
   - `GET /healthz` and `GET /readyz` return `200`.
   - Sign in, open an invoice Payments section, record a small partial cash payment on a test invoice **only if you can safely do so on real data** (or verify with a disposable local/staging DB instead); confirm the cash book totals and history row, and confirm the invoice balance reduced.
   - Open the `Ask BizNova` panel, ask "Sales today" and "How do I record a cash payment?"; confirm answers and the configuration notice (when no key is set).
   - Existing UPI/Razorpay pages still load and existing invoices remain unchanged by the deploy.

### Rollback

- **Code rollback:** redeploy the previous working commit/release (Railway deployment rollback or `git revert` followed by deploy). Because there is no migration and no schema change, rollback is safe and needs no database restore.
- **Disable just the AI assistant:** set `AI_ASSISTANT_ENABLED=false` in Railway variables and redeploy/restart. Cash management and the rest of BizNova stay available.
- **Disable free-form AI only:** remove/blank `AI_API_KEY`. The panel keeps answering business data and guide questions with the configuration notice for free-form questions.
- Cash payment rows already written are ordinary `Payment` rows; rolling back the code does not corrupt them. If a rollback version shows cash rows in payment history, the reference appears as the stored `provider_order_id` / `CASH-…` value and amounts remain consistent.

---

## 5. Limitations / not included

- **No real-money AI provider is configured in production by this change.** Free-form AI answers were tested with a mocked provider; live provider behavior depends on the owner supplying their own key/plan. No paid provider or upgrade was purchased.
- **No external market/competitor/news/Google Trends data source** is integrated. Those questions are answered as unavailable by design.
- **No AI-initiated mutations.** The assistant is read-only; record actions require the user to use the normal screens (and the normal permission checks, validation, transactions and audit logs).
- **Voice support depends on the browser.** `SpeechRecognition` is not supported in every browser (for example, Firefox typically lacks it); the UI disables the mic with a fallback message and text chat remains available. Speech recognition/synthesis may require network access depending on browser. Microphone permission is requested by the browser on first use.
- **Cash pending is defined as ₹0** because physical cash has no settlement delay in BizNova's model: it is counted only when staff record it as received. Open invoice balances across all methods are shown separately.
- **No automatic gateway reconciliation** was added or claimed for Razorpay/UPI; existing manual UPI verification and Razorpay Test Mode/disabled status are unchanged.
- **Digit-only payments recorded through the legacy blank-method path** (existing API/import callers) remain settled invoice totals without a `Payment` row, exactly as before; they are intentionally excluded from collections/cash analytics.
- **Owner-only residuals unchanged:** Notebook-A4 product image re-upload, legacy Render resources cleanup, credential rotations and Razorpay KYC/live activation from earlier releases.
