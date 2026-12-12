# Precoro → Xero sync

A FastAPI + PostgreSQL app that connects to a Xero organisation (OAuth 2.0, written by hand on
`httpx`), imports suppliers and expense accounts, and sends Precoro invoices as Xero bills.

Python 3.12+, FastAPI, SQLAlchemy 2 (sync), Alembic, httpx, Pydantic v2. No Xero SDK or OAuth library.

## 1. Register the Xero app

1. Sign in at <https://developer.xero.com> and open **My Apps → New app**.
2. Integration type **Web app**. Company URL: anything. Redirect URI: `http://localhost:8000/xero/callback`
   (must match `XERO_REDIRECT_URI` exactly).
3. Copy the **Client ID**, then **Generate a secret** and copy it (shown once).
4. In Xero, open **Demo Company** (Xero's free sandbox; it expires after 28 days and can be reset).
   It is usually in USD or the region you chose; use that currency in the invoice.

## 2. Configure and run

```bash
docker compose up -d db                      # PostgreSQL 16 on localhost:5432 (or use your own)
python3.12 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt   # runtime only: requirements.txt
cp .env.example .env                         # then fill in the values below
alembic upgrade head                         # creates the tables
uvicorn app.main:create_app --factory --port 8000
```

`.env` (git-ignored; the same names work as environment variables):

| Variable | |
|---|---|
| `XERO_CLIENT_ID`, `XERO_CLIENT_SECRET` | from step 1 |
| `XERO_REDIRECT_URI` | `http://localhost:8000/xero/callback` |
| `DATABASE_URL` | `postgresql+psycopg://precoro:precoro@localhost:5432/precoro` |
| `TOKEN_ENCRYPTION_KEY` | optional Fernet key; if set, tokens are encrypted in the database. Generate: `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"` |

Interactive docs: <http://localhost:8000/docs>.

## 3. Try it

1. **Connect**: open <http://localhost:8000/xero/connect> in a browser, choose Demo Company, allow.
   You come back to `/xero/callback`, which shows the organisation. `GET /xero/status` shows it any time.
2. **Suppliers**: `GET /xero/contacts?page=1` (100 per page, `has_more` tells you to ask for the next),
   then `POST /suppliers/import` with `{"contact_ids": ["<ContactID>", ...]}`.
   `POST /suppliers/refresh` re-reads imported suppliers. `GET /suppliers` lists them with their local IDs.
3. **Accounts**: `POST /accounts/import`, then `GET /accounts`: the `id` of each is the `option_id` of custom field 12.
4. **Send**: edit `examples/invoice.json` (`supplier_id`, the two `option_id`s, `currency`), then
   `curl -X POST localhost:8000/invoices/send -H 'content-type: application/json' -d @examples/invoice.json`.
   Send it again after changing a quantity and the same bill is updated.
5. **Status**: `GET /invoices/73015/status`.
6. **Disconnect**: `POST /xero/disconnect` removes the connection in Xero.

## 4. Test

```bash
createdb precoro_test        # any database whose name ends in _test; its contents are wiped
TEST_DATABASE_URL=postgresql+psycopg://precoro:precoro@localhost:5432/precoro_test pytest
```

The tests use a real PostgreSQL (the locking and uniqueness rules are part of what is tested)
and a fake Xero (`respx`); a request that is not faked fails the test, so nothing reaches the network.
They cover every row of the scenario table in the task, plus retries, idempotency keys, token
encryption, log redaction, odd Xero answers, and races (parallel imports, parallel sends of one
invoice, parallel use of an expired token: only one refresh is made).

## 5. How it is built

```
app/clients/    http.py (429/5xx/Retry-After, Xero's error messages) · xero_oauth.py · xero_accounting.py
app/services/   token_service (connect, refresh, disconnect) · token_store · xero_gateway
                sync_service (suppliers, accounts) · bill_builder (Precoro → Xero, pure) · invoice_service
app/api/        deps.py (all wiring through Depends) · routes/ (thin)
app/db/         models.py · alembic/ for migrations
```

Nothing runtime-related is a module global: settings, the DB engine and the `httpx.Client` live on
`app.state`, and every service is built per request through `Depends`.

### Tables

`xero_connection` (one row: tenant, tokens, expiry) · `oauth_states` · `suppliers` · `expense_accounts`
(= options of field 12) · `bill_links` (Precoro invoice id ↔ Xero InvoiceID) · `send_attempts` ·
`import_runs`. Suppliers, accounts and links carry the `tenant_id` and are unique per
`(tenant_id, xero id)`, so reconnecting a different organisation never mixes up IDs.

## 6. Decisions and assumptions

**Connection**
- `state` is random (32 bytes), stored hashed, single use, valid 10 minutes, and also bound to the
  browser by an HttpOnly cookie. A missing, unknown, reused or cross-browser state is refused before
  anything is stored; the code is only exchanged after the state is accepted.
- Scopes: `offline_access accounting.contacts.read accounting.settings.read accounting.invoices`.
  Xero replaced the broad `accounting.transactions` with granular scopes for apps created from
  2 March 2026. Read-only scopes where the app only reads. Override with `XERO_SCOPES` for an older app.
- The organisation is picked from `GET /connections` by the `authEventId` of the authorisation just
  made. One organisation at a time; connecting again replaces it.
- Access token is refreshed when it expires within 2 minutes (Xero's lifetime is 30). The refresh is done
  under a row lock (`SELECT … FOR UPDATE`) and committed at once, because Xero rotates the refresh token on
  every use and two concurrent refreshes would break the connection.
- `invalid_grant` on refresh, or a 401 that survives a fresh token while the organisation is no longer in
  `/connections`, marks the app disconnected (tokens wiped, reason kept). Other failures (Xero down) leave
  the connection alone and are reported.
- Disconnect calls `DELETE /connections/{id}` and then the revocation endpoint, and only then clears
  the local tokens. If Xero cannot be reached the tokens stay and the call fails, so the user can retry.
- Tokens are encrypted with Fernet when `TOKEN_ENCRYPTION_KEY` is set (a warning is logged when not).
  Logs pass through a redacting formatter (also uvicorn's access log, which would print the OAuth `code`).

**Imports**
- `contact_ids` must be GUIDs (otherwise 422 before Xero is called). Every import, refresh and failed
  import is stored in `import_runs`.
- Suppliers: list is one page per call (Xero's 100). Import by `ContactID` is idempotent; archived or unknown
  contacts are reported, not imported. Refresh updates name, email, tax number and currency in place.
- Accounts: only `Class == EXPENSE` and `Status == ACTIVE`, matched on `AccountID`. An account that later
  disappears from that set is kept but marked inactive (the option id may be on old invoices), and sending
  with it fails the pre-flight with a clear message. Accounts without a code are skipped and reported,
  because bills reference accounts by code.

**Sending**
- Pre-flight collects *all* problems (missing supplier, every line whose option is missing or unknown) before
  anything is sent. A pre-flight failure is also an attempt in the history (status `failed`).
- Bill: `ACCPAY`, `AUTHORISED`, `LineAmountTypes: NoTax` with line `TaxType: NONE`. Line description is
  `name` + newline + `description`. Amounts are `Decimal` end to end and are written as exact JSON numbers.
- Xero's calculated `Total` is compared with Precoro's `sum`. A difference does not fail the send (the
  bill exists); it is flagged in the response, the attempt, and the status's `total_check`.
- Not mapped, because Xero's ACCPAY has no place for them: `note` (no field on bills; it could be added as
  bill history) and `net_sum` / `tax_sum` (taxes are out of scope, `net_sum` is only implied by lines).
- **Voided bill.** Xero refuses to edit a voided (or deleted) bill. The app checks the bill first and, by default,
  changes nothing, records a failed attempt that says so, and keeps the link. Silently creating a second bill
  would hide that someone voided the first on purpose. If they really want a new bill, `POST
  /invoices/send?replace_voided=true` creates one and re-links; the old bill's ID stays in the attempt history.
- If the linked bill no longer exists in Xero (404) it is handled like a voided one: nothing is changed,
  the failure is recorded, and `?replace_voided=true` creates a new bill.
- A line with two values for custom field 12 is refused in the pre-flight (it is ambiguous).
- Sends of the same invoice are serialised with a PostgreSQL advisory lock.
- HTTP status of `/invoices/send`: 200 sent; 422 pre-flight failed or Xero refused the data (Xero's own
  messages in `messages`); 409 not connected or bill voided; 502/503 Xero unavailable or rate limited.
  The body always has the status, bill id and attempts.

**Rate limits and errors**
- 429: waits `Retry-After` and retries up to 4 times. If Xero asks for more than 65 s (the daily limit),
  the app does not sleep through it; it reports the limit.
- 5xx and network errors: retried with exponential backoff, only for requests that are safe to repeat. Writes
  are, because each carries an `Idempotency-Key`, the same for every retry of one send. Authorization code
  exchange is never retried (single use).
- 400 and other 4xx: never retried; every `ValidationErrors[].Message` is passed on.
- Xero keeps an idempotency key for only about 6 minutes and caches errors under it, so it is not a
  durable guarantee (see the crash question).

## 7. What happens if the app crashes right after Xero creates the bill, before the link is saved?

Xero then holds a bill that the app knows nothing about, and the attempt is not recorded. If the invoice
is sent again, a naive app would create a second bill. This app does two things about it. A retry within one
send reuses the same Idempotency-Key, so Xero returns the first answer instead of creating another bill. That
protects only for a few minutes. So, before creating a bill for an invoice that has no link, it asks Xero
for bills of that supplier with the same invoice number; if one exists it links and updates it instead of
creating a duplicate (the attempt says so). The remaining gap is a supplier with two genuinely different
bills under one number. With more time, I would write the intent (the idempotency key and body) to the database before calling
Xero, and add a reconciliation job that finds unlinked bills, or tag the bill with the Precoro invoice id
(for example in the `Url`, which is already there) so it can be found exactly.

## 8. Questions I would have asked

- Is one Xero organisation per Precoro company enough? Should reconnecting a different one keep or drop the links?
- Where should `note` go in Xero, and should the bill's attachments (the PDF) be sent?
- Should a voided bill be replaced automatically, or is a manual decision what finance wants?
- Can two bills from one supplier share an invoice number? (This decides the crash-recovery match.)
- Which invoice currency applies when the supplier's default differs from the invoice's? Xero needs multi-currency enabled for the organisation.
- How are line-level discounts, taxes and rounding supposed to reach Xero when taxes are in scope?
- Should archived contacts or accounts block sends, or only warn?

## 9. Next steps

- Write the send intent to the database before calling Xero and reconcile unlinked bills (section 7).
- Background jobs for imports and refreshes of large organisations; paging of `/suppliers`.
- Real multi-tenant support (several organisations, auth on the endpoints). The app has no authentication of its own.
- Bill history note and attachments; tax handling.
- Move token refresh to an async client; metrics on rate-limit headers (`X-MinLimit-Remaining`).
- A small web page over the JSON endpoints.

## 10. Not included

Screenshots of the bill in your Demo Company (after the first send and after an update) need a real Xero
login, so they are not in this repository. Take them after step 3.4 and again after the second send.
The app has been run against a fake Xero only; it has not been run against Xero's live API.
