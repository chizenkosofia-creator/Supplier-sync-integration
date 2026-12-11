"""Xero Accounting API calls. Knows URLs and JSON shapes, nothing about our database."""

from typing import Any

import simplejson

from app.clients.http import XeroHTTP, parse_json
from app.services.token_service import Credentials

API = "https://api.xero.com/api.xro/2.0"
CONTACT_PAGE_SIZE = 100
IDS_PER_REQUEST = 40  # keeps the query string short


class XeroAccountingClient:
    def __init__(self, http: XeroHTTP) -> None:
        self._http = http

    def contacts_page(self, credentials: Credentials, page: int) -> list[dict[str, Any]]:
        """One page of active contacts (archived ones are excluded by default)."""
        return self._get(
            credentials,
            "Contacts",
            {"page": page, "pageSize": CONTACT_PAGE_SIZE, "order": "Name"},
        )["Contacts"]

    def contacts_by_ids(self, credentials: Credentials, ids: list[str]) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = []
        for start in range(0, len(ids), IDS_PER_REQUEST):
            chunk = ids[start : start + IDS_PER_REQUEST]
            found += self._get(
                credentials, "Contacts", {"IDs": ",".join(chunk), "includeArchived": "true"}
            )["Contacts"]
        return found

    def accounts(self, credentials: Credentials) -> list[dict[str, Any]]:
        return self._get(credentials, "Accounts", {})["Accounts"]

    def create_invoice(
        self, credentials: Credentials, invoice: dict[str, Any], idempotency_key: str
    ) -> dict[str, Any]:
        return self._write(credentials, "Invoices", invoice, idempotency_key)

    def update_invoice(
        self, credentials: Credentials, invoice_id: str, invoice: dict[str, Any], key: str
    ) -> dict[str, Any]:
        return self._write(credentials, f"Invoices/{invoice_id}", invoice, key)

    def find_bills(
        self, credentials: Credentials, invoice_number: str, contact_id: str
    ) -> list[dict[str, Any]]:
        """Bills of this supplier that carry this number (used to spot a bill we created
        but never linked)."""
        found = self._get(
            credentials,
            "Invoices",
            {"InvoiceNumbers": invoice_number, "ContactIDs": contact_id},
        )["Invoices"]
        return [i for i in found if i.get("Type") == "ACCPAY"]

    def get_invoice(self, credentials: Credentials, invoice_id: str) -> dict[str, Any]:
        return self._get(credentials, f"Invoices/{invoice_id}", {})["Invoices"][0]

    # --- plumbing ---

    def _get(self, credentials: Credentials, path: str, params: dict[str, Any]) -> dict[str, Any]:
        response = self._http.request(
            "GET",
            f"{API}/{path}",
            params=params,
            headers=_headers(credentials),
            safe_to_repeat=True,
        )
        return parse_json(response)

    def _write(
        self, credentials: Credentials, path: str, invoice: dict[str, Any], key: str
    ) -> dict[str, Any]:
        """A bill is written inside {"Invoices": [...]}. The Idempotency-Key lets the HTTP
        layer repeat the request after a 5xx or a dropped connection without a duplicate."""
        response = self._http.request(
            "POST",
            f"{API}/{path}",
            # Amounts go out as exact decimal numbers, never floats.
            content=simplejson.dumps({"Invoices": [invoice]}, use_decimal=True),
            params={"summarizeErrors": "false"},
            headers={
                **_headers(credentials),
                "Idempotency-Key": key,
                "Content-Type": "application/json",
            },
            safe_to_repeat=True,
        )
        return parse_json(response)["Invoices"][0]


def _headers(credentials: Credentials) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {credentials.access_token}",
        "Xero-Tenant-Id": credentials.tenant_id,
        "Accept": "application/json",
    }
