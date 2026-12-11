"""A small stateful stand-in for the parts of Xero the app uses."""

from urllib.parse import parse_qs

import httpx
import respx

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
