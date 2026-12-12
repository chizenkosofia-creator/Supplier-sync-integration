"""A small stateful stand-in for the parts of Xero the app uses."""

import json
import time
import uuid
from decimal import Decimal
from urllib.parse import parse_qs

import httpx
import respx
import simplejson

API = "https://api.xero.com/api.xro/2.0"
TENANT_ID = "tenant-1"
PAGE_SIZE = 100


class FakeXero:
    def __init__(self, router: respx.MockRouter) -> None:
        self.router = router
        self.token_number = 0
        self.revoked = False  # the user removed the app in Xero
        self.tenant_id = TENANT_ID
        self.connections = True
        self.contacts: dict[str, dict] = {}
        self.accounts: dict[str, dict] = {}
        self.bills: dict[str, dict] = {}
        self.idempotent: dict[str, httpx.Response] = {}
        self.failures = []
        self.delay = 0.0  # seconds; widens the window for race conditions
        self.sent = []
        self.total_offset = Decimal("0")
        self.refusal = None

        self.token = router.post("https://identity.xero.com/connect/token").mock(
            side_effect=self._token
        )
        self.revocation = router.post("https://identity.xero.com/connect/revocation").respond(200)
        self.list_connections = router.get("https://api.xero.com/connections").mock(
            side_effect=self._connections
        )
        self.delete_connection = router.delete(
            url__regex=r"https://api\.xero\.com/connections/.+"
        ).mock(side_effect=self._delete_connection)

    # --- OAuth ---

    def _token(self, request: httpx.Request) -> httpx.Response:
        time.sleep(self.delay)
        form = parse_qs(request.content.decode())
        if self.revoked and form["grant_type"] == ["refresh_token"]:
            return httpx.Response(400, json={"error": "invalid_grant"})
        self.token_number += 1
        return httpx.Response(
            200,
            json={
                "access_token": f"access-{self.token_number}",
                "refresh_token": f"refresh-{self.token_number}",
                "expires_in": 1800,
            },
        )

    def _connections(self, request: httpx.Request) -> httpx.Response:
        connection = {
            "id": "connection-1",
            "tenantId": self.tenant_id,
            "tenantName": "Demo Company (Global)",
            "tenantType": "ORGANISATION",
        }
        return httpx.Response(200, json=[connection] if self.connections else [])

    def _delete_connection(self, request: httpx.Request) -> httpx.Response:
        self.connections = False
        return httpx.Response(204)

    # --- Accounting data ---

    def add_contact(self, name: str, status: str = "ACTIVE", **extra) -> str:
        contact_id = str(uuid.uuid4())
        self.contacts[contact_id] = {
            "ContactID": contact_id,
            "Name": name,
            "ContactStatus": status,
            **extra,
        }
        return contact_id

    def add_account(self, code: str, name: str, cls="EXPENSE", status="ACTIVE") -> str:
        account_id = str(uuid.uuid4())
        self.accounts[account_id] = {
            "AccountID": account_id,
            "Code": code,
            "Name": name,
            "Class": cls,
            "Status": status,
        }
        return account_id

    def serve_accounting(self) -> None:
        self.router.get(f"{API}/Contacts").mock(side_effect=self._contacts)
        self.router.get(f"{API}/Accounts").mock(side_effect=self._accounts)

    def _contacts(self, request: httpx.Request) -> httpx.Response:
        time.sleep(self.delay)
        params = request.url.params
        contacts = list(self.contacts.values())
        if "IDs" in params:
            ids = params["IDs"].split(",")
            contacts = [c for c in contacts if c["ContactID"] in ids]
        else:
            contacts = [c for c in contacts if c["ContactStatus"] == "ACTIVE"]
            page = int(params.get("page", 1))
            size = int(params.get("pageSize", PAGE_SIZE))
            contacts = contacts[(page - 1) * size : page * size]
        return httpx.Response(200, json={"Contacts": contacts})

    def _accounts(self, request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"Accounts": list(self.accounts.values())})

    # --- Invoices (bills) ---

    def serve_invoices(self) -> None:
        self.router.get(f"{API}/Invoices").mock(side_effect=self._find_bills)
        self.router.get(url__regex=rf"{API}/Invoices/[^/]+$").mock(side_effect=self._get_bill)
        self.create_bill = self.router.post(f"{API}/Invoices").mock(side_effect=self._write_bill)
        self.update_bill = self.router.post(url__regex=rf"{API}/Invoices/[^/]+$").mock(
            side_effect=self._write_bill
        )

    def void(self, invoice_id: str) -> None:
        self.bills[invoice_id]["Status"] = "VOIDED"

    def refuse_next(self, *messages: str) -> None:
        """The next write is refused with a 400, as Xero does for invalid data."""
        self.refusal = list(messages)

    def _find_bills(self, request: httpx.Request) -> httpx.Response:
        params = request.url.params
        found = [
            b
            for b in self.bills.values()
            if b["InvoiceNumber"] == params.get("InvoiceNumbers")
            and b["Contact"]["ContactID"] == params.get("ContactIDs")
        ]
        return _json({"Invoices": found})

    def _get_bill(self, request: httpx.Request) -> httpx.Response:
        bill = self.bills.get(request.url.path.rsplit("/", 1)[1])
        if bill is None:
            return httpx.Response(
                404, json={"Message": "The resource you're looking for cannot be found"}
            )
        return _json({"Invoices": [bill]})

    def _write_bill(self, request: httpx.Request) -> httpx.Response:
        key = request.headers.get("Idempotency-Key")
        if key in self.idempotent:
            return self.idempotent[key]
        if self.failures:
            return self.failures.pop(0)
        body = json.loads(request.content, parse_float=Decimal)["Invoices"][0]
        if self.refusal:
            messages, self.refusal = self.refusal, None
            return httpx.Response(
                400,
                json={
                    "ErrorNumber": 10,
                    "Type": "ValidationException",
                    "Message": "A validation exception occurred",
                    "Elements": [{"ValidationErrors": [{"Message": m} for m in messages]}],
                },
            )
        is_update = request.url.path.rsplit("/", 1)[1] != "Invoices"
        invoice_id = request.url.path.rsplit("/", 1)[1] if is_update else str(uuid.uuid4())
        if is_update and self.bills[invoice_id]["Status"] == "VOIDED":
            return httpx.Response(
                400,
                json={
                    "Elements": [
                        {"ValidationErrors": [{"Message": "Voided invoices cannot be edited"}]}
                    ]
                },
            )
        total = sum(
            (Decimal(str(i["Quantity"])) * Decimal(str(i["UnitAmount"]))).quantize(Decimal("0.01"))
            for i in body["LineItems"]
        )
        bill = {**body, "InvoiceID": invoice_id, "Total": total + self.total_offset}
        self.bills[invoice_id] = bill
        self.sent.append(body)
        response = _json({"Invoices": [bill]})
        if key:
            self.idempotent[key] = response
        return response


def _json(body: dict) -> httpx.Response:
    """Xero sends amounts as JSON numbers."""
    return httpx.Response(
        200,
        content=simplejson.dumps(body, use_decimal=True),
        headers={"Content-Type": "application/json"},
    )
