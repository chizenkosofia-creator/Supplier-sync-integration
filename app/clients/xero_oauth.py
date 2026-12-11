"""The OAuth 2.0 authorization code flow and the connections endpoint."""

from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

from app.clients.http import XeroHTTP, parse_json
from app.core.config import Settings

AUTHORIZE_URL = "https://login.xero.com/identity/connect/authorize"
TOKEN_URL = "https://identity.xero.com/connect/token"
REVOCATION_URL = "https://identity.xero.com/connect/revocation"
CONNECTIONS_URL = "https://api.xero.com/connections"


@dataclass(frozen=True)
class TokenSet:
    access_token: str
    refresh_token: str
    expires_in: int

    def __repr__(self) -> str:  # never print the tokens
        return f"TokenSet(expires_in={self.expires_in})"


class XeroOAuthClient:
    def __init__(self, http: XeroHTTP, settings: Settings) -> None:
        self._http = http
        self._settings = settings

    def authorization_url(self, state: str) -> str:
        query = urlencode(
            {
                "response_type": "code",
                "client_id": self._settings.xero_client_id,
                "redirect_uri": self._settings.xero_redirect_uri,
                "scope": self._settings.xero_scopes,
                "state": state,
            }
        )
        return f"{AUTHORIZE_URL}?{query}"

    def exchange_code(self, code: str) -> TokenSet:
        # A code is single use, so a failed exchange is not repeated.
        return self._token_request(
            {
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": self._settings.xero_redirect_uri,
            },
            safe_to_repeat=False,
        )

    def refresh(self, refresh_token: str) -> TokenSet:
        # Xero accepts the old refresh token again for 30 minutes if we missed its answer.
        return self._token_request(
            {"grant_type": "refresh_token", "refresh_token": refresh_token}, safe_to_repeat=True
        )

    def revoke(self, refresh_token: str) -> None:
        self._http.request(
            "POST",
            REVOCATION_URL,
            data={"token": refresh_token},
            auth=self._client_auth(),
            safe_to_repeat=True,
        )

    def list_connections(self, access_token: str) -> list[dict[str, Any]]:
        response = self._http.request(
            "GET", CONNECTIONS_URL, headers=_bearer(access_token), safe_to_repeat=True
        )
        return parse_json(response)

    def delete_connection(self, access_token: str, connection_id: str) -> None:
        self._http.request(
            "DELETE",
            f"{CONNECTIONS_URL}/{connection_id}",
            headers=_bearer(access_token),
            safe_to_repeat=True,
        )

    def _token_request(self, data: dict[str, str], *, safe_to_repeat: bool) -> TokenSet:
        response = self._http.request(
            "POST", TOKEN_URL, data=data, auth=self._client_auth(), safe_to_repeat=safe_to_repeat
        )
        body = parse_json(response)
        return TokenSet(body["access_token"], body["refresh_token"], int(body["expires_in"]))

    def _client_auth(self) -> tuple[str, str]:
        return (
            self._settings.xero_client_id,
            self._settings.xero_client_secret.get_secret_value(),
        )


def _bearer(access_token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {access_token}"}
