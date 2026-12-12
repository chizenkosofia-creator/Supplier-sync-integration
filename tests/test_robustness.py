"""Failure modes and races: what happens when Xero answers oddly, or two requests collide."""

import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from urllib.parse import parse_qs

import httpx
from sqlalchemy import select

from app.db.models import ImportRun, SendAttempt, XeroConnection
from tests.fake_xero import API
from tests.helpers import INVOICE, send, status


def test_failed_import_is_recorded(connected, xero, sessions):
    xero.router.get(f"{API}/Accounts").respond(
        400, json={"Elements": [{"ValidationErrors": [{"Message": "Bad request from Xero"}]}]}
    )
    response = connected.post("/accounts/import")
    assert response.status_code == 422
    assert response.json()["details"] == ["Bad request from Xero"]
    with sessions() as session:
        run = session.scalars(select(ImportRun)).one()
    assert (run.kind, run.outcome) == ("accounts.import", "failed")
    assert run.details["messages"] == ["Bad request from Xero"]


def test_successful_import_is_recorded(connected, xero, sessions):
    xero.add_account("400", "Advertising")
    xero.serve_accounting()
    connected.post("/accounts/import")
    with sessions() as session:
        run = session.scalars(select(ImportRun)).one()
    assert (run.kind, run.outcome, run.details["created"]) == ("accounts.import", "success", 1)


def test_import_ids_must_be_guids(connected):
    response = connected.post("/suppliers/import", json={"contact_ids": ["not-a-guid"]})
    assert response.status_code == 422


def test_unexpected_xero_answer_is_reported_not_a_crash(connected, xero):
    xero.router.get(f"{API}/Contacts").respond(200, json={"Surprise": []})
    response = connected.get("/xero/contacts")
    assert response.status_code == 502 and "did not contain" in response.json()["message"]


def test_unexpected_answer_to_a_write_is_a_failed_attempt(ready, xero):
    xero.create_bill.mock(return_value=httpx.Response(200, json={}))
    response = send(ready)
    assert response.status_code == 502
    assert status(ready)["status"] == "failed"


def test_bill_removed_in_xero_is_explained_and_can_be_replaced(ready, xero):
    old = send(ready).json()["xero_invoice_id"]
    del xero.bills[old]
    response = send(ready)
    assert response.status_code == 409 and "no longer exists" in response.json()["messages"][0]
    assert status(ready)["xero_invoice_id"] == old
    replaced = send(ready, replace_voided="true")
    assert replaced.status_code == 200 and replaced.json()["xero_invoice_id"] != old


def test_two_values_for_field_12_on_one_line_are_refused(ready, xero):
    invoice = {**INVOICE, "items": [dict(INVOICE["items"][0])] + INVOICE["items"][1:]}
    invoice["items"][0]["custom_fields"] = [
        {"custom_field_id": 12, "option_id": 1},
        {"custom_field_id": 12, "option_id": 2},
    ]
    response = send(ready, invoice)
    assert response.status_code == 422 and "several values" in response.json()["messages"][0]
    assert not xero.create_bill.called


def test_missing_scope_shows_xeros_message_and_stays_connected(ready, xero):
    xero.failures += [httpx.Response(403, json={"Detail": "AuthorizationUnsuccessful"})] * 2
    response = send(ready)
    assert response.status_code == 502
    assert "AuthorizationUnsuccessful" in response.json()["messages"][0]
    assert ready.get("/xero/status").json()["connected"] is True


# --- races ---


def test_parallel_imports_of_one_contact_make_one_supplier(connected, xero):
    contact = xero.add_contact("Acme")
    xero.serve_accounting()
    xero.delay = 0.2
    with ThreadPoolExecutor(4) as pool:
        responses = list(
            pool.map(
                lambda _: connected.post("/suppliers/import", json={"contact_ids": [contact]}),
                range(4),
            )
        )
    assert all(r.status_code == 200 for r in responses)
    results = sorted(r.json()["items"][0]["result"] for r in responses)
    assert results == ["already_imported"] * 3 + ["imported"]
    assert len(connected.get("/suppliers").json()) == 1


def test_parallel_requests_refresh_an_expired_token_only_once(connected, xero, sessions):
    with sessions.begin() as session:
        session.get(XeroConnection, 1).expires_at -= timedelta(minutes=31)
    xero.delay = 0.2
    with ThreadPoolExecutor(4) as pool:
        bodies = list(pool.map(lambda _: connected.get("/xero/status").json(), range(4)))
    assert all(b["connected"] for b in bodies)
    refreshes = [
        c
        for c in xero.token.calls
        if parse_qs(c.request.content.decode())["grant_type"] == ["refresh_token"]
    ]
    assert len(refreshes) == 1  # a second refresh would spend an already rotated token


def test_parallel_sends_of_one_invoice_make_one_bill(ready, xero):
    with ThreadPoolExecutor(3) as pool:
        responses = list(pool.map(lambda _: send(ready), range(3)))
    assert all(r.status_code == 200 for r in responses)
    assert len(xero.bills) == 1 and xero.create_bill.call_count == 1
    assert xero.update_bill.call_count == 2


def test_history_survives_a_restart(ready, xero, settings, sessions):
    """Everything is in PostgreSQL: a new app instance sees the same status."""
    from fastapi.testclient import TestClient

    from app.main import create_app

    bill = send(ready).json()["xero_invoice_id"]
    with TestClient(create_app(settings)) as fresh:
        body = fresh.get("/invoices/73015/status").json()
        assert body["status"] == "integrated" and body["xero_invoice_id"] == bill
        assert fresh.get("/xero/status").json()["connected"] is True
    with sessions() as session:
        assert session.scalars(select(SendAttempt)).one().action == "create"
    assert uuid.UUID(bill)
