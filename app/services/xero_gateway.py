"""Runs a Xero API operation with a valid token and notices when access was withdrawn."""

from collections.abc import Callable

from app.clients.xero_oauth import XeroOAuthClient
from app.core.errors import NotConnectedError, XeroUnauthorizedError
from app.services.token_service import REVOKED_REASON, Credentials, TokenService


class XeroGateway:
    def __init__(self, tokens: TokenService, oauth: XeroOAuthClient) -> None:
        self._tokens = tokens
        self._oauth = oauth

    def tenant_id(self) -> str:
        return self._tokens.credentials().tenant_id

    def run[T](self, tenant_id: str, operation: Callable[[Credentials], T]) -> T:
        """`tenant_id` pins a multi-call job to one organisation."""
        credentials = self._credentials_for(tenant_id)
        try:
            return operation(credentials)
        except XeroUnauthorizedError:
            credentials = self._credentials_for(tenant_id, rejected_token=credentials.access_token)
        try:
            return operation(credentials)
        except XeroUnauthorizedError:
            # A fresh token is refused too: has the organisation been removed from the app?
            connected = self._oauth.list_connections(credentials.access_token)
            if any(c.get("tenantId") == tenant_id for c in connected):
                raise  # still connected, so e.g. a missing scope: show Xero's message
            self._tokens.mark_disconnected()
            raise NotConnectedError(REVOKED_REASON) from None

    def _credentials_for(self, tenant_id: str, *, rejected_token: str | None = None) -> Credentials:
        credentials = self._tokens.credentials(rejected_token=rejected_token)
        if credentials.tenant_id != tenant_id:
            raise NotConnectedError("The connected Xero organisation changed during the request.")
        return credentials
