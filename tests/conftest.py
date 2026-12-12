"""Tests use a real PostgreSQL database and a fake Xero (respx). No network calls."""

import os
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
import respx
from alembic.config import Config
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import make_url, text

from alembic import command
from app.api.deps import get_sleep
from app.core.config import Settings
from app.db.base import Base
from app.db.session import build_engine, build_session_factory
from app.main import create_app
from tests.fake_xero import FakeXero

TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+psycopg://precoro:precoro@localhost:5432/precoro_test"
)


@pytest.fixture(scope="session")
def database_url() -> str:
    # The tests wipe their database, so insist on one that is obviously for tests.
    if not (make_url(TEST_DATABASE_URL).database or "").endswith("_test"):
        pytest.exit("TEST_DATABASE_URL must point to a database whose name ends in _test")
    engine = build_engine(TEST_DATABASE_URL)
    with engine.begin() as connection:
        connection.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public"))
    engine.dispose()
    config = Config(str(Path(__file__).parent.parent / "alembic.ini"))
    config.attributes["database_url"] = TEST_DATABASE_URL
    command.upgrade(config, "head")
    return TEST_DATABASE_URL


@pytest.fixture
def sessions(database_url):
    engine = build_engine(database_url)
    tables = ", ".join(table.name for table in Base.metadata.sorted_tables)
    with engine.begin() as connection:
        connection.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
    yield build_session_factory(engine)
    engine.dispose()


@pytest.fixture
def settings(database_url) -> Settings:
    return Settings(
        _env_file=None,
        xero_client_id="test-client",
        xero_client_secret="test-secret",
        xero_redirect_uri="http://testserver/xero/callback",
        database_url=database_url,
        token_encryption_key=Fernet.generate_key().decode(),
    )


@pytest.fixture
def xero() -> Iterator[FakeXero]:
    # Any request that is not faked fails the test instead of reaching the network.
    with respx.mock(assert_all_called=False) as router:
        yield FakeXero(router)


@pytest.fixture
def sleeps() -> list[float]:
    return []


@pytest.fixture
def app(settings, sessions, sleeps):
    application = create_app(settings)
    application.dependency_overrides[get_sleep] = lambda: sleeps.append
    return application


@pytest.fixture
def client(app) -> Iterator[TestClient]:
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def connected(client: TestClient, xero: FakeXero) -> TestClient:
    start = client.get("/xero/connect", follow_redirects=False)
    state = httpx.URL(start.headers["location"]).params["state"]
    response = client.get("/xero/callback", params={"code": "auth-code", "state": state})
    assert response.status_code == 200, response.text
    return client


@pytest.fixture
def ready(connected, xero):
    """Connected, with supplier 1 and account options 1 and 2 imported."""
    contact = xero.add_contact("Acme Ltd")
    xero.add_account("400", "Advertising")
    xero.add_account("420", "Travel")
    xero.serve_accounting()
    xero.serve_invoices()
    connected.post("/suppliers/import", json={"contact_ids": [contact]})
    connected.post("/accounts/import")
    xero.contact_id = contact
    return connected
