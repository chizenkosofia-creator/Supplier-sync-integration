"""Persistence of the connection, its tokens and pending OAuth states.

Uses its own short sessions: a rotated refresh token must be committed at once, whatever
happens to the request that triggered the refresh."""

import hashlib
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime

from sqlalchemy import delete, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.crypto import TokenCipher
from app.db.models import OAuthState, XeroConnection


class TokenStore:
    def __init__(self, sessions: sessionmaker[Session], cipher: TokenCipher) -> None:
        self._sessions = sessions
        self.cipher = cipher

    def save_state(self, state: str, expires_at: datetime, now: datetime) -> None:
        with self._sessions.begin() as session:
            session.execute(delete(OAuthState).where(OAuthState.expires_at < now))
            session.add(OAuthState(state_hash=_hash(state), expires_at=expires_at))

    def consume_state(self, state: str, now: datetime) -> bool:
        """True exactly once for a state that was issued and has not expired."""
        with self._sessions.begin() as session:
            expires_at = session.scalar(
                delete(OAuthState)
                .where(OAuthState.state_hash == _hash(state))
                .returning(OAuthState.expires_at)
            )
        return expires_at is not None and expires_at > now

    def get(self) -> XeroConnection | None:
        with self._sessions() as session:
            return session.get(XeroConnection, 1)

    @contextmanager
    def locked(self) -> Iterator[XeroConnection | None]:
        """The connection row under FOR UPDATE; changes are committed on normal exit.
        Two requests can therefore never spend the same refresh token concurrently."""
        with self._sessions.begin() as session:
            yield session.scalar(
                select(XeroConnection).where(XeroConnection.id == 1).with_for_update()
            )

    def replace(self, connection: XeroConnection) -> None:
        with self._sessions.begin() as session:
            session.execute(delete(XeroConnection))
            session.add(connection)


def _hash(state: str) -> str:
    return hashlib.sha256(state.encode()).hexdigest()
