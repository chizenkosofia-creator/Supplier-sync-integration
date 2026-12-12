"""Turns a Precoro invoice into the body of a Xero bill. Pure functions, no I/O."""

from decimal import Decimal
from typing import Any

from app.db.models import CHART_OF_ACCOUNTS_FIELD_ID, ExpenseAccount, Supplier
from app.schemas.invoice import PrecoroInvoice, PrecoroItem, TotalCheck


def bill_number(invoice: PrecoroInvoice) -> str:
    return (invoice.invoice_number or "").strip() or invoice.idn


def account_option_ids(item: PrecoroItem) -> list[int]:
    return [
        value.option_id
        for value in item.custom_fields
        if value.custom_field_id == CHART_OF_ACCOUNTS_FIELD_ID
    ]


def account_option_id(item: PrecoroItem) -> int | None:
    option_ids = account_option_ids(item)
    return option_ids[0] if option_ids else None


def line_description(item: PrecoroItem) -> str:
    description = (item.description or "").strip()
    return f"{item.name}\n{description}" if description else item.name


def build_bill(
    invoice: PrecoroInvoice, supplier: Supplier, accounts: dict[int, ExpenseAccount]
) -> dict[str, Any]:
    """`accounts` maps option_id to the account; it has been checked to hold every line's."""
    lines = []
    for item in invoice.items:
        option_id = account_option_id(item)
        assert option_id is not None
        lines.append(
            {
                "Description": line_description(item),
                "Quantity": item.quantity,
                "UnitAmount": item.price,
                "AccountCode": accounts[option_id].code,
                "TaxType": "NONE",
            }
        )
    bill: dict[str, Any] = {
        "Type": "ACCPAY",
        "Contact": {"ContactID": supplier.xero_contact_id},
        "InvoiceNumber": bill_number(invoice),
        "CurrencyCode": invoice.currency,
        "Date": invoice.issue_date.isoformat(),
        "DueDate": invoice.due_date.isoformat(),
        "Status": "AUTHORISED",  # approved, waiting for payment
        "LineAmountTypes": "NoTax",
        "LineItems": lines,
    }
    if invoice.url:
        bill["Url"] = invoice.url
    return bill


def compare_total(precoro_sum: Decimal, xero_total: Decimal) -> TotalCheck:
    return TotalCheck(
        precoro_sum=precoro_sum,
        xero_total=xero_total,
        matches=precoro_sum == xero_total,
        difference=xero_total - precoro_sum,
    )
