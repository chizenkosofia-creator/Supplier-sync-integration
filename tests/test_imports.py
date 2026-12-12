import uuid

import pytest

from app.clients import xero_accounting


@pytest.fixture
def small_pages(monkeypatch):
    monkeypatch.setattr("app.services.sync_service.CONTACT_PAGE_SIZE", 3)
    monkeypatch.setattr(xero_accounting, "CONTACT_PAGE_SIZE", 3)


def import_ids(client, ids):
    response = client.post("/suppliers/import", json={"contact_ids": ids})
    assert response.status_code == 200, response.text
    return {i["contact_id"]: i for i in response.json()["items"]}


def test_every_contact_is_listed_across_pages(connected, xero, small_pages):
    ids = [xero.add_contact(f"Supplier {n}") for n in range(7)]
    xero.add_contact("Old supplier", status="ARCHIVED")
    xero.serve_accounting()
    seen, page = [], 1
    while True:
        body = connected.get("/xero/contacts", params={"page": page}).json()
        seen += [c["contact_id"] for c in body["contacts"]]
        if not body["has_more"]:
            break
        page += 1
    assert sorted(seen) == sorted(ids)  # all active ones, none archived


def test_listing_marks_imported_contacts(connected, xero):
    first = xero.add_contact("A", EmailAddress="a@example.com")
    second = xero.add_contact("B")
    xero.serve_accounting()
    supplier_id = import_ids(connected, [first])[first]["supplier"]["id"]
    contacts = {c["contact_id"]: c for c in connected.get("/xero/contacts").json()["contacts"]}
    assert contacts[first]["imported"] and contacts[first]["supplier_id"] == supplier_id
    assert not contacts[second]["imported"] and contacts[second]["supplier_id"] is None


def test_import_copies_fields_and_links_contact(connected, xero):
    contact = xero.add_contact(
        "Acme Ltd", EmailAddress="ap@acme.test", TaxNumber="123", DefaultCurrency="USD"
    )
    bare = xero.add_contact("Bare Ltd", EmailAddress="")
    xero.serve_accounting()
    items = import_ids(connected, [contact, bare])
    assert items[contact]["result"] == "imported"
    assert items[contact]["supplier"] | {"id": None} == {
        "id": None,
        "xero_contact_id": contact,
        "name": "Acme Ltd",
        "email": "ap@acme.test",
        "tax_number": "123",
        "default_currency": "USD",
    }
    assert items[bare]["supplier"]["email"] is None


def test_importing_a_contact_twice_gives_one_supplier(connected, xero):
    contact = xero.add_contact("Acme")
    xero.serve_accounting()
    first = import_ids(connected, [contact])[contact]
    second = import_ids(connected, [contact, contact])[contact]
    assert first["result"] == "imported" and second["result"] == "already_imported"
    assert second["supplier"]["id"] == first["supplier"]["id"]
    assert len(connected.get("/suppliers").json()) == 1


def test_unknown_and_archived_contacts_are_reported(connected, xero):
    archived = xero.add_contact("Gone", status="ARCHIVED")
    xero.serve_accounting()
    items = import_ids(connected, [archived, "00000000-0000-0000-0000-000000000000"])
    assert items[archived]["result"] == "archived"
    assert items["00000000-0000-0000-0000-000000000000"]["result"] == "not_found"
    assert connected.get("/suppliers").json() == []


def test_refresh_updates_name_and_keeps_id(connected, xero):
    contact = xero.add_contact("Old name", EmailAddress="x@example.com")
    xero.serve_accounting()
    supplier_id = import_ids(connected, [contact])[contact]["supplier"]["id"]
    xero.contacts[contact]["Name"] = "New name"
    body = connected.post("/suppliers/refresh").json()
    assert body["items"][0]["result"] == "updated"
    suppliers = connected.get("/suppliers").json()
    assert [(s["id"], s["name"]) for s in suppliers] == [(supplier_id, "New name")]


def test_import_accounts_takes_only_active_expense_accounts(connected, xero):
    wanted = xero.add_account("400", "Advertising")
    xero.add_account("200", "Sales", cls="REVENUE")
    xero.add_account("410", "Old expense", status="ARCHIVED")
    xero.serve_accounting()
    body = connected.post("/accounts/import").json()
    assert [a["xero_account_id"] for a in body["created"]] == [wanted]
    options = connected.get("/accounts").json()
    assert [(o["code"], o["name"], o["custom_field_id"]) for o in options] == [
        ("400", "Advertising", 12)
    ]


def test_second_import_adds_new_and_renames_without_duplicates(connected, xero):
    first = xero.add_account("400", "Advertising")
    xero.serve_accounting()
    option_id = connected.post("/accounts/import").json()["created"][0]["id"]
    xero.accounts[first]["Name"] = "Marketing"
    added = xero.add_account("420", "Travel")
    body = connected.post("/accounts/import").json()
    assert [a["xero_account_id"] for a in body["created"]] == [added]
    assert [(a["id"], a["name"]) for a in body["updated"]] == [(option_id, "Marketing")]
    assert len(connected.get("/accounts").json()) == 2
    again = connected.post("/accounts/import").json()
    assert again["created"] == [] and again["updated"] == [] and again["unchanged"] == 2


def test_account_archived_after_import_is_deactivated(connected, xero):
    account = xero.add_account("400", "Advertising")
    xero.serve_accounting()
    connected.post("/accounts/import")
    xero.accounts[account]["Status"] = "ARCHIVED"
    body = connected.post("/accounts/import").json()
    assert len(body["deactivated"]) == 1
    assert connected.get("/accounts").json() == []


def test_imports_say_when_not_connected(client, connected, xero):
    connected.post("/xero/disconnect")
    for method, path in [
        ("get", "/xero/contacts"),
        ("post", "/suppliers/import"),
        ("post", "/suppliers/refresh"),
        ("post", "/accounts/import"),
    ]:
        kwargs = (
            {"json": {"contact_ids": [str(uuid.uuid4())]}} if path == "/suppliers/import" else {}
        )
        response = getattr(client, method)(path, **kwargs)
        assert response.status_code == 409, path
        assert response.json()["error"] == "not_connected"
