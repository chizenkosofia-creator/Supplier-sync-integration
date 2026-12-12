import copy
from decimal import Decimal

import httpx

from tests.helpers import INVOICE, send, status


def test_never_sent_invoice_is_not_integrated(client):
    body = client.get("/invoices/999/status").json()
    assert body == {
        "precoro_invoice_id": 999, "status": "not_integrated", "xero_invoice_id": None,
        "total_check": None, "attempts": [],
    }  # fmt: skip


def test_valid_invoice_becomes_an_authorised_bill(ready, xero):
    response = send(ready)
    assert response.status_code == 200, response.text
    sent = xero.sent[0]
    assert sent["Type"] == "ACCPAY"
    assert sent["Contact"] == {"ContactID": xero.contact_id}
    assert sent["InvoiceNumber"] == "PD-88213"
    assert (sent["CurrencyCode"], sent["Date"], sent["DueDate"]) == (
        "USD",
        "2026-12-01",
        "2026-12-31",
    )
    assert sent["Url"] == "https://precoro.example/invoices/73015"
    assert sent["Status"] == "AUTHORISED" and sent["LineAmountTypes"] == "NoTax"
    assert [(ln["AccountCode"], ln["Quantity"], ln["UnitAmount"]) for ln in sent["LineItems"]] == [
        ("400", Decimal("5"), Decimal("189.90")),
        ("420", Decimal("8"), Decimal("32.25")),
        ("400", Decimal("2.5"), Decimal("32.00")),
    ]
    assert sent["LineItems"][0]["Description"] == "Ergonomic office chair\nModel K2, black"
    assert sent["LineItems"][2]["Description"] == "Delivery and assembly"
    body = response.json()
    assert body["status"] == "integrated"
    assert body["xero_invoice_id"] in xero.bills
    assert body["total_check"] == {
        "precoro_sum": "1287.50", "xero_total": "1287.50", "matches": True, "difference": "0.00",
    }  # fmt: skip
    assert [a["action"] for a in status(ready)["attempts"]] == ["create"]


def test_amounts_are_sent_exactly(ready, xero):
    invoice = copy.deepcopy(INVOICE)
    invoice["items"][0]["price"] = "0.1"
    send(ready, invoice)
    raw = xero.create_bill.calls.last.request.content.decode()
    assert '"UnitAmount": 0.1,' in raw and '"UnitAmount": 32.25,' in raw


def test_invoice_number_falls_back_to_idn(ready, xero):
    for number, empty in enumerate((None, "", "  ")):
        invoice = copy.deepcopy(INVOICE) | {"invoice_number": empty, "id": 1000 + number}
        assert send(ready, invoice).status_code == 200
        assert xero.sent[-1]["InvoiceNumber"] == "INV-2026-0042"
        xero.bills.clear()


def test_missing_supplier_sends_nothing_and_names_it(ready, xero):
    response = send(ready, INVOICE | {"supplier_id": 99})
    assert response.status_code == 422
    assert "Supplier 99 is not imported" in response.json()["messages"][0]
    assert not xero.create_bill.called
    attempt = status(ready)["attempts"][0]
    assert attempt["outcome"] == "failed" and "Supplier 99" in attempt["messages"][0]


def test_missing_account_names_line_and_option(ready, xero):
    invoice = copy.deepcopy(INVOICE)
    invoice["items"][1]["custom_fields"][0]["option_id"] = 77
    invoice["items"][2]["custom_fields"] = []
    response = send(ready, invoice)
    messages = response.json()["messages"]
    assert response.status_code == 422 and len(messages) == 2
    assert "Line 2 (item 502" in messages[0] and "option 77" in messages[0]
    assert "Line 3" in messages[1] and "no Chart of accounts" in messages[1]
    assert not xero.create_bill.called
    assert status(ready)["status"] == "failed"


def test_archived_account_is_not_usable(ready, xero):
    for account in xero.accounts.values():
        account["Status"] = "ARCHIVED"
    ready.post("/accounts/import")
    response = send(ready)
    assert response.status_code == 422 and "no longer an active" in response.json()["messages"][0]
    assert not xero.create_bill.called


def test_sending_again_updates_the_same_bill(ready, xero):
    first = send(ready).json()["xero_invoice_id"]
    changed = copy.deepcopy(INVOICE)
    changed["items"][0]["quantity"] = "4"
    changed["sum"] = "1097.60"
    second = send(ready, changed)
    assert second.status_code == 200
    assert second.json()["xero_invoice_id"] == first and len(xero.bills) == 1
    assert xero.create_bill.call_count == 1 and xero.update_bill.call_count == 1
    assert xero.update_bill.calls.last.request.url.path.endswith(first)
    assert [a["action"] for a in status(ready)["attempts"]] == ["update", "create"]


def test_total_difference_is_reported(ready, xero):
    from decimal import Decimal

    xero.total_offset = Decimal("0.02")
    body = send(ready).json()
    assert body["status"] == "integrated"
    assert body["total_check"]["matches"] is False and body["total_check"]["difference"] == "0.02"
    assert "difference 0.02" in body["messages"][0]


def test_xero_400_shows_xero_messages(ready, xero):
    xero.refuse_next("Account code '400' is not a valid code for this document.")
    response = send(ready)
    assert response.status_code == 422
    assert response.json()["messages"] == [
        "Account code '400' is not a valid code for this document."
    ]
    assert xero.create_bill.call_count == 1  # a refusal is not retried
    body = status(ready)
    assert body["status"] == "failed" and body["xero_invoice_id"] is None
    assert body["attempts"][0]["messages"] == response.json()["messages"]


def test_failed_invoice_sent_again_is_integrated_and_both_attempts_kept(ready, xero):
    xero.refuse_next("Bad data")
    send(ready)
    assert send(ready).status_code == 200
    body = status(ready)
    assert body["status"] == "integrated" and body["xero_invoice_id"] in xero.bills
    assert [(a["action"], a["outcome"]) for a in body["attempts"]] == [
        ("create", "success"), ("create", "failed"),
    ]  # fmt: skip


def test_failed_update_keeps_the_bill_id_and_next_send_updates_it(ready, xero):
    bill_id = send(ready).json()["xero_invoice_id"]
    xero.refuse_next("Cannot change a paid bill")
    assert send(ready).status_code == 422
    body = status(ready)
    assert body["status"] == "failed" and body["xero_invoice_id"] == bill_id
    assert body["attempts"][0]["action"] == "update"
    assert send(ready).status_code == 200
    assert xero.create_bill.call_count == 1 and len(xero.bills) == 1


def test_429_is_waited_out_and_the_job_finishes(ready, xero, sleeps):
    xero.failures += [httpx.Response(429, headers={"Retry-After": "7"}) for _ in range(2)]
    assert send(ready).status_code == 200
    assert sleeps == [7.0, 7.0]
    assert len(xero.bills) == 1


def test_5xx_is_retried_without_creating_a_duplicate(ready, xero, sleeps):
    xero.failures += [httpx.Response(503, json={"Message": "down"})]
    assert send(ready).status_code == 200
    assert len(sleeps) == 1 and len(xero.bills) == 1
    # Both requests carried the same Idempotency-Key.
    keys = {c.request.headers["Idempotency-Key"] for c in xero.create_bill.calls}
    assert len(keys) == 1


def test_persistent_5xx_fails_the_attempt(ready, xero, sleeps):
    xero.failures += [httpx.Response(500, json={"Message": "Internal error"})] * 10
    response = send(ready)
    assert response.status_code == 502
    assert "Internal error" in response.json()["messages"][0]
    assert len(sleeps) == 4  # max retries
    assert status(ready)["status"] == "failed"


def test_long_rate_limit_is_reported_not_slept_through(ready, xero, sleeps):
    xero.failures += [
        httpx.Response(429, headers={"Retry-After": "3600", "X-Rate-Limit-Problem": "daily"})
    ]
    response = send(ready)
    assert response.status_code == 503 and "daily" in response.json()["messages"][0]
    assert sleeps == []


def test_voided_bill_is_not_touched_and_failure_is_explained(ready, xero):
    bill_id = send(ready).json()["xero_invoice_id"]
    xero.void(bill_id)
    response = send(ready)
    assert response.status_code == 409
    assert (
        "VOIDED" in response.json()["messages"][0]
        and "replace_voided" in response.json()["messages"][0]
    )
    assert xero.update_bill.call_count == 0 and xero.create_bill.call_count == 1
    body = status(ready)
    assert body["status"] == "failed" and body["xero_invoice_id"] == bill_id


def test_voided_bill_can_be_replaced_on_request(ready, xero):
    old = send(ready).json()["xero_invoice_id"]
    xero.void(old)
    response = send(ready, replace_voided="true")
    new = response.json()["xero_invoice_id"]
    assert response.status_code == 200 and new != old
    assert status(ready)["xero_invoice_id"] == new
    assert [a["xero_invoice_id"] for a in status(ready)["attempts"]] == [new, old]


def test_bill_created_but_never_linked_is_adopted_not_duplicated(ready, xero, sessions):
    """The crash case: Xero has the bill, we lost the link."""
    bill_id = send(ready).json()["xero_invoice_id"]
    from sqlalchemy import delete

    from app.db.models import BillLink

    with sessions.begin() as session:
        session.execute(delete(BillLink))
    response = send(ready)
    assert response.status_code == 200 and response.json()["xero_invoice_id"] == bill_id
    assert len(xero.bills) == 1 and xero.create_bill.call_count == 1
    assert "already had bill" in response.json()["messages"][0]


def test_send_says_when_not_connected(client, xero):
    response = send(client)
    assert response.status_code == 409
    assert "not connected" in response.json()["messages"][0].lower()
    assert status(client)["status"] == "failed"


def test_send_after_disconnect_says_not_connected(ready, xero):
    ready.post("/xero/disconnect")
    response = send(ready)
    assert response.status_code == 409 and response.json()["status"] == "failed"
    assert not xero.create_bill.called


def test_revoked_access_during_send_disconnects_the_app(ready, xero, sessions):
    xero.failures += [httpx.Response(401, json={"Title": "Unauthorized"})] * 2
    xero.revoked = True
    xero.connections = False
    response = send(ready)
    assert response.status_code == 409
    assert ready.get("/xero/status").json()["connected"] is False


def test_invalid_payload_is_rejected(ready):
    assert send(ready, INVOICE | {"items": []}).status_code == 422
    assert send(ready, INVOICE | {"sum": "abc"}).status_code == 422
