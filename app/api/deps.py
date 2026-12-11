"""The wiring: everything an endpoint needs arrives through Depends. Long-lived objects
(settings, engine, HTTP client) are created once per app and kept on `app.state`."""

import time
from collections.abc import Callable, Iterator

import httpx
from fastapi import Depends, Request
from sqlalchemy.orm import Session, sessionmaker

from app.clients.http import XeroHTTP
from app.clients.xero_accounting import XeroAccountingClient
from app.clients.xero_oauth import XeroOAuthClient
from app.core.config import Settings
from app.core.crypto import TokenCipher
from app.services.invoice_service import InvoiceService
from app.services.sync_service import SyncService
from app.services.token_service import TokenService
from app.services.token_store import TokenStore
from app.services.xero_gateway import XeroGateway


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_session_factory(request: Request) -> sessionmaker[Session]:
    return request.app.state.sessions


def get_session(
    sessions: sessionmaker[Session] = Depends(get_session_factory),
) -> Iterator[Session]:
    with sessions() as session:
        yield session


def get_http_client(request: Request) -> httpx.Client:
    return request.app.state.http


def get_sleep() -> Callable[[float], None]:
    return time.sleep


def get_xero_http(
    client: httpx.Client = Depends(get_http_client),
    settings: Settings = Depends(get_settings),
    sleep: Callable[[float], None] = Depends(get_sleep),
) -> XeroHTTP:
    return XeroHTTP(
        client,
        max_retries=settings.xero_max_retries,
        max_wait=settings.xero_max_retry_wait_seconds,
        retry_budget=settings.xero_retry_budget_seconds,
        sleep=sleep,
    )


def get_oauth_client(
    http: XeroHTTP = Depends(get_xero_http), settings: Settings = Depends(get_settings)
) -> XeroOAuthClient:
    return XeroOAuthClient(http, settings)


def get_token_store(
    sessions: sessionmaker[Session] = Depends(get_session_factory),
    settings: Settings = Depends(get_settings),
) -> TokenStore:
    return TokenStore(sessions, TokenCipher(settings.token_encryption_key))


def get_token_service(
    store: TokenStore = Depends(get_token_store),
    oauth: XeroOAuthClient = Depends(get_oauth_client),
) -> TokenService:
    return TokenService(store, oauth)


def get_gateway(
    tokens: TokenService = Depends(get_token_service),
    oauth: XeroOAuthClient = Depends(get_oauth_client),
) -> XeroGateway:
    return XeroGateway(tokens, oauth)


def get_accounting_client(http: XeroHTTP = Depends(get_xero_http)) -> XeroAccountingClient:
    return XeroAccountingClient(http)


def get_sync_service(
    session: Session = Depends(get_session),
    gateway: XeroGateway = Depends(get_gateway),
    client: XeroAccountingClient = Depends(get_accounting_client),
) -> SyncService:
    return SyncService(session, gateway, client)


def get_invoice_service(
    session: Session = Depends(get_session),
    gateway: XeroGateway = Depends(get_gateway),
    client: XeroAccountingClient = Depends(get_accounting_client),
) -> InvoiceService:
    return InvoiceService(session, gateway, client)
