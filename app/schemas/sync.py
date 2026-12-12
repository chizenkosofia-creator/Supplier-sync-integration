from uuid import UUID

from pydantic import BaseModel, Field


class XeroContactView(BaseModel):
    contact_id: str
    name: str
    email: str | None
    tax_number: str | None
    default_currency: str | None
    imported: bool
    supplier_id: int | None = None


class ContactPage(BaseModel):
    page: int
    has_more: bool
    contacts: list[XeroContactView]


class ImportContactsRequest(BaseModel):
    contact_ids: list[UUID] = Field(min_length=1, max_length=500)


class SupplierOut(BaseModel):
    id: int
    xero_contact_id: str
    name: str
    email: str | None
    tax_number: str | None
    default_currency: str | None


class ImportItem(BaseModel):
    contact_id: str
    result: str  # imported | already_imported | not_found | archived | updated | unchanged
    supplier: SupplierOut | None = None
    message: str | None = None


class ImportContactsResult(BaseModel):
    items: list[ImportItem]


class AccountOut(BaseModel):
    id: int  # the option_id used by invoice lines
    custom_field_id: int = 12
    xero_account_id: str
    code: str | None
    name: str
    is_active: bool


class AccountImportResult(BaseModel):
    created: list[AccountOut]
    updated: list[AccountOut]
    unchanged: int
    deactivated: list[AccountOut]
    skipped: list[str]
