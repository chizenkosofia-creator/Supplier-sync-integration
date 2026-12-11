"""The connection's life cycle: connect, refresh, disconnect."""

import base64
import json
import logging
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from cryptography.fernet import InvalidToken

from app.clients.xero_oauth import TokenSet, XeroOAuthClient
from app.core.errors import (
    InvalidGrantError,
    NotConnectedError,
    OAuthError,
    XeroError,
    XeroNotFoundError,
    XeroUnauthorizedError,
)
from app.db.models import XeroConnection
from app.services.token_store import TokenStore

logger = logging.getLogger(__name__)

STATE_LIFETIME = timedelta(minutes=10)
EXPIRY_MARGIN = timedelta(minutes=2)
REVOKED_REASON = "Xero no longer accepts the app's tokens."


@dataclass(frozen=True)
class Credentials:
    access_token: str
    tenant_id: str

    def __repr__(self) -> str:
        return f"Credentials(tenant_id={self.tenant_id!r})"


def utcnow() -> datetime:
    return datetime.now(UTC)


class TokenService:
    def __init__(
        self,
        store: TokenStore,
        oauth: XeroOAuthClient,
        now: Callable[[], datetime] = utcnow,
    ) -> None:
        self._store = store
        self._oauth = oauth
        self._now = now

    # --- connecting ---

    def start_authorization(self) -> tuple[str, str]:
        """Return (authorization URL, state)."""
        state = secrets.token_urlsafe(32)
        self._store.save_state(state, self._now() + STATE_LIFETIME, self._now())
        return self._oauth.authorization_url(state), state

    def complete_authorization(
        self, code: str | None, state: str | None, error: str | None
    ) -> None:
        """Nothing is stored unless every step succeeds."""
        if not state or not self._store.consume_state(state, self._now()):
            raise OAuthError(
                "Unknown, expired or reused OAuth state. Start again at /xero/connect."
            )
        if error or not code:
            raise OAuthError(f"Xero did not authorise the app: {error or 'no code returned'}.")
        try:
            tokens = self._oauth.exchange_code(code)
        except InvalidGrantError as exc:
            raise OAuthError("The authorization code was refused or has expired.") from exc
        tenant = _pick_organisation(
            self._oauth.list_connections(tokens.access_token), tokens.access_token
        )
        connection = XeroConnection(
            id=1,
            tenant_id=tenant["tenantId"],
            tenant_name=tenant.get("tenantName") or tenant["tenantId"],
            connection_id=tenant["id"],
        )
        self._apply(connection, tokens)
        self._store.replace(connection)
        logger.info("Connected to Xero organisation %s", connection.tenant_id)

    # --- using ---

    def credentials(self, *, rejected_token: str | None = None) -> Credentials:
        """A usable access token, refreshing it if it is (nearly) expired.

        `rejected_token` forces a refresh unless someone else has already replaced it.
        """
        problem: str | None = None
        with self._store.locked() as connection:
            if connection is None or connection.refresh_token is None:
                raise NotConnectedError(
                    connection.disconnect_reason
                    if connection and connection.disconnect_reason
                    else "The app is not connected to Xero."
                )
            try:
                access_token = self._store.cipher.decrypt(connection.access_token)
                stale = (
                    connection.expires_at <= self._now() + EXPIRY_MARGIN
                    or access_token == rejected_token
                )
                if stale:
                    tokens = self._oauth.refresh(
                        self._store.cipher.decrypt(connection.refresh_token)
                    )
                    self._apply(connection, tokens)
                    access_token = tokens.access_token
                return Credentials(access_token, connection.tenant_id)
            except InvalidGrantError:
                problem = REVOKED_REASON
            except InvalidToken:
                problem = "Stored tokens cannot be decrypted (was the encryption key changed?)."
            self._forget(connection, problem)
        # Raised after the block, so that the disconnection above is committed.
        raise NotConnectedError(problem)

    def current(self) -> XeroConnection | None:
        """The connection row as stored; it may be a disconnected one."""
        return self._store.get()

    def mark_disconnected(self, reason: str = REVOKED_REASON) -> None:
        with self._store.locked() as connection:
            if connection is not None:
                self._forget(connection, reason)

    # --- disconnecting ---

    def disconnect(self) -> None:
        """Remove the connection in Xero, then locally. If Xero cannot be reached the
        local connection is kept and the error is raised, so the user can try again."""
        try:
            credentials = self.credentials()
        except NotConnectedError:
            return  # already disconnected, or Xero had already revoked us
        with self._store.locked() as connection:
            if connection is None or connection.refresh_token is None:
                return
            try:
                self._oauth.delete_connection(credentials.access_token, connection.connection_id)
            except (XeroNotFoundError, XeroUnauthorizedError):
                logger.info("Xero had already removed the connection")
            try:
                self._oauth.revoke(self._store.cipher.decrypt(connection.refresh_token))
            except XeroError as exc:
                # The connection is gone; an unrevoked token has no organisation to reach.
                logger.warning("Could not revoke the refresh token: %s", exc.code)
            self._forget(connection, "Disconnected by the user.")

    # --- helpers ---

    def _apply(self, connection: XeroConnection, tokens: TokenSet) -> None:
        connection.access_token = self._store.cipher.encrypt(tokens.access_token)
        connection.refresh_token = self._store.cipher.encrypt(tokens.refresh_token)
        connection.expires_at = self._now() + timedelta(seconds=tokens.expires_in)

    def _forget(self, connection: XeroConnection, reason: str) -> None:
        connection.access_token = None
        connection.refresh_token = None
        connection.expires_at = None
        connection.disconnected_at = self._now()
        connection.disconnect_reason = reason


def _pick_organisation(connections: list[dict[str, Any]], access_token: str) -> dict[str, Any]:
    """Prefer the organisation authorised just now; Xero also lists earlier ones."""
    organisations = [c for c in connections if c.get("tenantType") == "ORGANISATION"]
    if not organisations:
        raise OAuthError("Xero returned no organisation for this authorisation.")
    event_id = _authentication_event_id(access_token)
    just_authorised = [c for c in organisations if event_id and c.get("authEventId") == event_id]
    return max(just_authorised or organisations, key=lambda c: c.get("updatedDateUtc", ""))


def _authentication_event_id(access_token: str) -> str | None:
    """Read a claim from the JWT. Not verified: we got it straight from Xero over TLS and
    only use it to choose between our own connections."""
    try:
        payload = access_token.split(".")[1]
        padded = payload + "=" * (-len(payload) % 4)
        return json.loads(base64.urlsafe_b64decode(padded)).get("authentication_event_id")
    except (IndexError, ValueError, AttributeError):
        return None
