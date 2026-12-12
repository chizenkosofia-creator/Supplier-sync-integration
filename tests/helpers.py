"""Shared test data and small request helpers."""

INVOICE = {
    "entity_type": "invoice",
    "id": 73015,
    "idn": "INV-2026-0042",
    "supplier_id": 1,
    "invoice_number": "PD-88213",
    "currency": "USD",
    "issue_date": "2026-12-01",
    "due_date": "2026-12-31",
    "url": "https://precoro.example/invoices/73015",
    "note": "Office refurbishment, December",
    "net_sum": "1287.50",
    "tax_sum": "0.00",
    "sum": "1287.50",
    "items": [
        {"id": 501, "name": "Ergonomic office chair", "description": "Model K2, black",
         "quantity": "5", "price": "189.90", "net_sum": "949.50",
         "custom_fields": [{"custom_field_id": 12, "option_id": 1}]},
        {"id": 502, "name": "Printer paper A4", "description": "Box of 5 reams",
         "quantity": "8", "price": "32.25", "net_sum": "258.00",
         "custom_fields": [{"custom_field_id": 12, "option_id": 2}]},
        {"id": 503, "name": "Delivery and assembly", "description": None,
         "quantity": "2.5", "price": "32.00", "net_sum": "80.00",
         "custom_fields": [{"custom_field_id": 12, "option_id": 1}]},
    ],
}  # fmt: skip


def send(client, invoice=INVOICE, **params):
    return client.post("/invoices/send", json=invoice, params=params)


def status(client, invoice_id=73015):
    return client.get(f"/invoices/{invoice_id}/status").json()
