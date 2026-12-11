from datetime import timedelta
from urllib.parse import parse_qs

import httpx
from sqlalchemy import func, select

from app.db.models import OAuthState, XeroConnection
from tests.fake_xero import TENANT_ID


def start_flow(client) -> httpx.URL:
    response = client.get("/xero/connect", follow_redirects=False)
    assert response.status_code == 302
    return httpx.URL(response.headers["location"])


def stored(sessions) -> XeroConnection | None:
    with sessions() as session:
        return session.get(XeroConnection, 1)


def expire_access_token(sessions) -> None:
    with sessions.begin() as session:
        session.get(XeroConnection, 1).expires_at -= timedelta(minutes=31)


def test_authorization_url_has_state_and_scopes(client, xero):
    url = start_flow(client)
    assert url.host == "login.xero.com"
    assert url.params["response_type"] == "code"
    assert url.params["redirect_uri"] == "http://testserver/xero/callback"
    assert set(url.params["scope"].split()) == {
        "offline_access",
        "accounting.contacts.read",
        "accounting.settings.read",
        "accounting.invoices",
    }
    assert len(url.params["state"]) >= 32
    assert start_flow(client).params["state"] != url.params["state"]


def test_first_connection_shows_the_organisation(connected):
    body = connected.get("/xero/status").json()
    assert body["connected"] is True
    assert body["tenant_id"] == TENANT_ID
    assert body["tenant_name"] == "Demo Company (Global)"
    assert "access-1" not in str(body)


def test_tokens_are_encrypted_at_rest(connected, sessions):
    row = stored(sessions)
    assert "access-1" not in row.access_token
    assert "refresh-1" not in row.refresh_token


def test_wrong_or_missing_state_stores_nothing(client, xero, sessions):
    start_flow(client)
    for params in ({"code": "c", "state": "forged"}, {"code": "c"}):
        response = client.get("/xero/callback", params=params)
        assert response.status_code == 400
    assert stored(sessions) is None
    assert not xero.token.called


def test_state_from_another_browser_is_refused(client, xero, sessions):
    state = start_flow(client).params["state"]
    client.cookies.clear()
    response = client.get("/xero/callback", params={"code": "c", "state": state})
    assert response.status_code == 400
    assert stored(sessions) is None


def test_state_works_only_once(client, xero, sessions):
    state = start_flow(client).params["state"]
    assert client.get("/xero/callback", params={"code": "c", "state": state}).status_code == 200
    client.cookies.set("xero_oauth_state", state)
    assert client.get("/xero/callback", params={"code": "c", "state": state}).status_code == 400
    assert xero.token.call_count == 1


def test_denied_consent_stores_nothing(client, xero, sessions):
    state = start_flow(client).params["state"]
    response = client.get("/xero/callback", params={"error": "access_denied", "state": state})
    assert response.status_code == 400
    assert stored(sessions) is None
    with sessions() as session:
        assert session.scalar(select(func.count()).select_from(OAuthState)) == 0


def test_expired_access_token_is_refreshed_silently(connected, xero, sessions, app):
    expire_access_token(sessions)
    assert connected.get("/xero/status").json()["connected"] is True
    form = parse_qs(xero.token.calls.last.request.content.decode())
    assert form == {"grant_type": ["refresh_token"], "refresh_token": ["refresh-1"]}
    cipher_text = stored(sessions).refresh_token
    expire_access_token(sessions)
    connected.get("/xero/status")
    # The rotated refresh token was saved and is the one used next time.
    assert stored(sessions).refresh_token != cipher_text
    assert b"refresh-2" in xero.token.calls.last.request.content


def test_app_removed_in_xero_shows_disconnected(connected, xero, sessions):
    xero.revoked = True
    expire_access_token(sessions)
    body = connected.get("/xero/status").json()
    assert body["connected"] is False
    assert "connect" in body["message"].lower()
    assert stored(sessions).refresh_token is None


def test_temporary_refresh_failure_keeps_the_connection(connected, xero, sessions):
    expire_access_token(sessions)
    xero.token.mock(return_value=httpx.Response(503))
    body = connected.get("/xero/status").json()
    assert body["connected"] is True
    assert "Could not refresh" in body["message"]
    assert stored(sessions).refresh_token is not None


def test_disconnect_removes_the_connection_in_xero(connected, xero, sessions):
    response = connected.post("/xero/disconnect")
    assert response.json()["connected"] is False
    assert xero.delete_connection.calls.last.request.url.path == "/connections/connection-1"
    assert xero.revocation.called
    row = stored(sessions)
    assert row.access_token is None and row.refresh_token is None


def test_disconnect_keeps_tokens_if_xero_is_down(connected, xero, sessions):
    xero.delete_connection.mock(return_value=httpx.Response(500))
    assert connected.post("/xero/disconnect").status_code == 502
    assert stored(sessions).refresh_token is not None
