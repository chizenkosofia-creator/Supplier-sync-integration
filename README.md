# Precoro to Xero Sync

A FastAPI and PostgreSQL service that connects to a Xero organisation using custom OAuth 2.0 logic over `httpx`, imports suppliers and expense accounts, and sends Precoro invoices as Xero bills.

Built with Python 3.12+, FastAPI, SQLAlchemy 2, Alembic, httpx, and Pydantic v2 without Xero SDKs or third-party OAuth wrappers.

---

## Registering the Xero App, Setup, Running, and Testing

### Registering the Xero App

Sign in at [developer.xero.com](https://developer.xero.com) and create a new **Web app** under **My Apps**. Use any valid company URL and set the redirect URI to `http://localhost:8000/xero/callback` so it matches `XERO_REDIRECT_URI` exactly.

Copy the **Client ID** and generate a **Client secret** right away because the secret is shown only once. Open **Demo Company** in Xero (its free sandbox environment, which lasts 28 days and can be reset) and note its currency, usually `USD` or your selected region, so your test invoices match it.

### Configuration and Startup

Start PostgreSQL (for example via Docker Compose or a local PostgreSQL 16 instance), create and activate a virtual environment, install dependencies, run migrations, and start the API server:

```bash
docker compose up -d db
python -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env
alembic upgrade head
uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8000 --reload

```

Set these values in `.env` (or as environment variables):

| Variable | Purpose |
| --- | --- |
| `XERO_CLIENT_ID` | Client ID from the Xero app |
| `XERO_CLIENT_SECRET` | Client secret generated in Xero |
| `XERO_REDIRECT_URI` | `http://localhost:8000/xero/callback` |
| `DATABASE_URL` | PostgreSQL connection string, such as `postgresql+psycopg://precoro:precoro@localhost:5432/precoro` |
| `TOKEN_ENCRYPTION_KEY` | Optional Fernet key to encrypt stored tokens. Generate one with `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"` |

Open `http://localhost:8000/docs` in a browser to inspect the interactive API endpoints.

### Manual Workflow Check

* **Connect to Xero:** Open `http://localhost:8000/xero/connect`, choose **Demo Company**, and approve access. After returning to `/xero/callback`, check connection health anytime via `GET /xero/status`.
* **Import suppliers:** Fetch contacts with `GET /xero/contacts?page=1` (100 contacts per page; use `has_more` to paginate), then import selected ones via `POST /suppliers/import` with `{"contact_ids": ["<ContactID>", ...]}`. Use `POST /suppliers/refresh` to sync updates and `GET /suppliers` to inspect local supplier IDs.
* **Import expense accounts:** Call `POST /accounts/import`, then `GET /accounts`. Each imported account's local `id` serves as `option_id` for custom field `12` (Chart of accounts).
* **Send and update a bill:** Send an invoice payload matching `PrecoroInvoice` to `POST /invoices/send`, including `supplier_id`, currency, amounts, and `custom_fields` on each item pointing to `custom_field_id: 12` and its `option_id`. Edit a line quantity and send again to update the existing Xero bill.
* **Check status and disconnect:** Query `GET /invoices/{precoro_invoice_id}/status` to inspect sync status and attempt history, or call `POST /xero/disconnect` to remove the Xero connection.

### Running the Test Suite

Tests run against a **real PostgreSQL database** (to verify locking, uniqueness constraints, and transactions) and a **mocked Xero API** via `respx` so no live network calls escape during tests.

Create a test database whose name ends with `_test` (its contents are wiped before test runs), then run `pytest`:

```bash
createdb precoro_test
TEST_DATABASE_URL=postgresql+psycopg://precoro:precoro@localhost:5432/precoro_test pytest

```

---

## Decisions, Assumptions, and Open Questions

### Key Decisions and Assumptions

* **OAuth state and token refresh:** State values are 32 random bytes stored hashed in the database, single-use, valid for 10 minutes, and bound to an `HttpOnly` cookie. Because Xero rotates refresh tokens on every refresh, token refreshes run under a row lock (`SELECT ... FOR UPDATE`) and commit immediately to prevent concurrent refreshes from invalidating the token chain.
* **Tenant isolation:** Suppliers, expense accounts, and invoice links are scoped by `tenant_id` and unique on `(tenant_id, xero_id)` so reconnecting a different organisation does not mix records across tenants.
* **Account filtering and pre-flight validation:** Only active expense accounts (`Class == EXPENSE`, `Status == ACTIVE`) with an account code are imported. If an account later becomes inactive in Xero, it is marked inactive locally and fails pre-flight validation with a clear message rather than silently breaking a send.
* **Bill totals and voided bills:** Bills are sent as `ACCPAY` with `AUTHORISED` status and `LineAmountTypes: NoTax` (`TaxType: NONE`), using `Decimal` arithmetic end to end. Xero's `Total` is compared against Precoro's `sum` in `total_check`. If a linked bill in Xero is voided, deleted, or missing (`404`), the service does not silently create a replacement bill unless `?replace_voided=true` is explicitly requested.
* **Retries, logging, and unmapped fields:** Rate limits (`429` with reasonable `Retry-After`) and transient `5xx`/network errors retry with backoff on safe/idempotent write operations (`Idempotency-Key`), while log formatters redact sensitive values and OAuth codes. Fields with no matching target on Xero `ACCPAY` bills under current scope (such as `note` or standalone `net_sum` / `tax_sum`) are intentionally left unmapped.

---

## Next Steps With More Time

* Persist send intent (`idempotency_key` and payload) before calling Xero, paired with a reconciliation job to detect and link unlinked bills.
* Move bulk imports and refreshes to background workers, and add pagination to `GET /suppliers`.
* Add full multi-organisation support, endpoint authentication, and role-based access control.
* Support taxes, attachments, bill history notes, and metrics around Xero rate-limit headers (`X-MinLimit-Remaining`).
* Move token refresh to an async client and add a lightweight web UI over the API.

---

## What Happens If the App Crashes Right After Xero Creates a Bill Before Saving the Link?

If the process crashes after Xero creates the bill but before the local link row is committed, Xero holds a bill that the local database has not linked yet, so a naive retry could create a duplicate. Retries within the same send reuse the `Idempotency-Key` (though Xero only retains idempotency entries for a few minutes), and before creating a bill without a link, the service checks Xero for existing bills from that supplier with the same invoice number so it can link and update a matching bill instead of duplicating it. The remaining edge case is a supplier with two different bills sharing the same invoice number, which is best closed by writing the send intent before calling Xero, running a reconciliation job for unlinked bills, and storing the Precoro invoice ID in a field such as Xero's bill `Url` for exact lookup.