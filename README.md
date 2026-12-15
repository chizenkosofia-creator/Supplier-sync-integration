# Supplier sync integration

A FastAPI and PostgreSQL service that connects to a Xero organisation using custom OAuth 2.0 logic over `httpx`, imports suppliers and expense accounts, and sends Precoro invoices as Xero bills.

Built with Python 3.12+, FastAPI, SQLAlchemy 2, Alembic, httpx, and Pydantic.

---

## Registering the Xero App, Setup, Running, and Testing

### Registering the Xero App

Sign in at [developer.xero.com](https://developer.xero.com) and create a new **Web app** under **My Apps**. Use any valid company URL and set the redirect URI to `http://localhost:8000/xero/callback` so it matches `XERO_REDIRECT_URI` exactly.

Copy the **Client ID** and generate a **Client secret** right away because the secret is shown only once. Open **Demo Company** in Xero.

### Configuration and Startup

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
docker compose exec -T db psql -U precoro -d postgres -c "CREATE DATABASE precoro_test TEMPLATE template0 LOCALE 'C.UTF-8';"
# Linux / macOS / Git Bash
export TEST_DATABASE_URL=postgresql+psycopg://precoro:precoro@localhost:5432/precoro_test
pytest

# Windows PowerShell
$env:TEST_DATABASE_URL="postgresql+psycopg://precoro:precoro@localhost:5432/precoro_test"
pytest
```

---

## Steps With More Time

* Support taxes, attachments, bill history notes
* Move token refresh to an async client
* Add web page 

---
### Key Decisions & Assumptions

- ** Instead of using the official Xero SDK, I built the OAuth flow, token refresh, and API requests directly on top of `httpx`. This keeps token storage, retries, and error handling transparent and easy to debug.
- ** Each line item maps `option_id` from custom field `12` to an active `EXPENSE` account imported from Xero. All bills are sent with `LineAmountTypes: "NoTax"` and `TaxType: "NONE"`.
- ** If `invoice_number` is present, it goes straight to Xero's `InvoiceNumber`. If it's missing or blank, the service falls back to `idn`.
- ** Once a `precoro_invoice_id` is linked to a Xero `InvoiceID`, any subsequent send updates that same `ACCPAY` (`AUTHORISED`) bill instead of creating a new one. If the bill was already `VOIDED` in Xero, the update is blocked cleanly instead of silently creating a duplicate.
- ** Xero's returned `Total` is compared against the incoming `sum` using `Decimal` values so rounding or line-item discrepancies get caught right away.

### Questions I Would Clarify for Production

- **Since Xero bills don't have a top-level note field matching Precoro's `note`, should we keep `note` local-only or append it to line item descriptions?

---

## What Happens If the App Crashes Right After Xero Creates a Bill Before Saving the Link?

If the process crashes right after Xero creates the bill—before the local link row is committed to Postgres—Xero has a bill that our database doesn't know about yet, so a simple retry could create a duplicate.
To reduce that risk, retries within the same request reuse the `Idempotency-Key`. Before creating a new bill when no local link exists, the service also checks Xero for existing bills from that supplier with the same invoice number so it can link and update the existing bill instead of duplicating it.
The remaining edge case is when the same supplier legitimately has two different bills with the exact same invoice number. In production, I'd close that gap by saving a "send intent" record before calling Xero, storing the Precoro invoice ID in the bill's `Url` field for exact lookups, and running a background reconciliation job to match any unlinked bills.

## Screenshots

The requested screenshots demonstrating the bill creation in Xero Demo Company are attached in the GitHub repository / pull request.