from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field


class CustomFieldValue(BaseModel):
    custom_field_id: int
    option_id: int


class PrecoroItem(BaseModel):
    id: int
    name: str
    description: str | None = None
    quantity: Decimal
    price: Decimal
    net_sum: Decimal
    custom_fields: list[CustomFieldValue] = []


class PrecoroInvoice(BaseModel):
    entity_type: Literal["invoice"]
    id: int
    idn: str
    supplier_id: int
    invoice_number: str | None = None
    currency: str = Field(min_length=3, max_length=3)
    issue_date: date
    due_date: date
    url: str | None = None
    note: str | None = None
    net_sum: Decimal
    tax_sum: Decimal
    sum: Decimal
    items: list[PrecoroItem] = Field(min_length=1)


class TotalCheck(BaseModel):
    precoro_sum: Decimal
    xero_total: Decimal
    matches: bool
    difference: Decimal


class AttemptOut(BaseModel):
    at: datetime
    action: Literal["create", "update"]
    outcome: Literal["success", "failed"]
    xero_invoice_id: str | None
    messages: list[str]
    total_check: TotalCheck | None


class InvoiceStatus(BaseModel):
    precoro_invoice_id: int
    status: Literal["not_integrated", "integrated", "failed"]
    xero_invoice_id: str | None
    total_check: TotalCheck | None
    attempts: list[AttemptOut]


class SendResult(InvoiceStatus):
    messages: list[str]
