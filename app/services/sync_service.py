"""Imports suppliers (Xero contacts) and expense accounts, and keeps their links."""

import functools
import logging
from collections.abc import Callable
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.clients.xero_accounting import CONTACT_PAGE_SIZE, XeroAccountingClient
from app.core.errors import AppError
from app.db.models import ExpenseAccount, ImportRun, Supplier
from app.db.session import advisory_xact_lock
from app.schemas.sync import (
    AccountImportResult,
    AccountOut,
    ContactPage,
    ImportContactsResult,
    ImportItem,
    SupplierOut,
    XeroContactView,
)
from app.services.xero_gateway import XeroGateway

logger = logging.getLogger(__name__)


def tracked[**P, R](kind: str) -> Callable[[Callable[P, R]], Callable[P, R]]:
    """A failed import is kept in the record too, with the messages the user was shown."""

    def decorator(method: Callable[P, R]) -> Callable[P, R]:
        @functools.wraps(method)
        def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
            try:
                return method(*args, **kwargs)
            except AppError as exc:
                service: SyncService = args[0]  # type: ignore[assignment]
                service._record_failure(kind, exc)
                raise

        return wrapper

    return decorator


def supplier_fields(contact: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": contact.get("Name") or contact["ContactID"],
        "email": contact.get("EmailAddress") or None,
        "tax_number": contact.get("TaxNumber") or None,
        "default_currency": contact.get("DefaultCurrency") or None,
    }


def to_supplier_out(supplier: Supplier) -> SupplierOut:
    return SupplierOut.model_validate(supplier, from_attributes=True)


def to_account_out(account: ExpenseAccount) -> AccountOut:
    return AccountOut.model_validate(account, from_attributes=True)


class SyncService:
    def __init__(
        self, session: Session, gateway: XeroGateway, client: XeroAccountingClient
    ) -> None:
        self._session = session
        self._gateway = gateway
        self._client = client

    # --- suppliers ---

    def list_contacts(self, page: int) -> ContactPage:
        tenant = self._gateway.tenant_id()
        contacts = self._gateway.run(tenant, lambda c: self._client.contacts_page(c, page))
        imported = dict(
            self._session.execute(
                select(Supplier.xero_contact_id, Supplier.id).where(
                    Supplier.tenant_id == tenant,
                    Supplier.xero_contact_id.in_([c["ContactID"] for c in contacts]),
                )
            ).all()
        )
        views = [
            XeroContactView(
                contact_id=c["ContactID"],
                imported=c["ContactID"] in imported,
                supplier_id=imported.get(c["ContactID"]),
                **supplier_fields(c),
            )
            for c in contacts
        ]
        return ContactPage(page=page, has_more=len(contacts) >= CONTACT_PAGE_SIZE, contacts=views)

    @tracked("suppliers.import")
    def import_contacts(self, contact_ids: list[str]) -> ImportContactsResult:
        unique_ids = list(dict.fromkeys(contact_ids))
        tenant = self._gateway.tenant_id()
        contacts = {
            c["ContactID"]: c
            for c in self._gateway.run(
                tenant, lambda c: self._client.contacts_by_ids(c, unique_ids)
            )
        }
        items: list[ImportItem] = []
        # One import at a time per organisation, so two requests cannot both create a supplier.
        advisory_xact_lock(self._session, f"suppliers:{tenant}")
        existing = {
            s.xero_contact_id: s
            for s in self._session.scalars(
                select(Supplier).where(
                    Supplier.tenant_id == tenant, Supplier.xero_contact_id.in_(unique_ids)
                )
            )
        }
        for contact_id in unique_ids:
            contact = contacts.get(contact_id)
            if contact_id in existing:
                items.append(
                    ImportItem(
                        contact_id=contact_id,
                        result="already_imported",
                        supplier=to_supplier_out(existing[contact_id]),
                    )
                )
            elif contact is None:
                items.append(
                    ImportItem(
                        contact_id=contact_id,
                        result="not_found",
                        message="No such contact in Xero.",
                    )
                )
            elif contact.get("ContactStatus") != "ACTIVE":
                items.append(
                    ImportItem(
                        contact_id=contact_id,
                        result="archived",
                        message=f"Contact '{contact.get('Name')}' is archived in Xero.",
                    )
                )
            else:
                supplier = Supplier(
                    tenant_id=tenant, xero_contact_id=contact_id, **supplier_fields(contact)
                )
                self._session.add(supplier)
                self._session.flush()
                items.append(
                    ImportItem(
                        contact_id=contact_id, result="imported", supplier=to_supplier_out(supplier)
                    )
                )
        self._log("suppliers.import", tenant, {i.contact_id: i.result for i in items})
        self._session.commit()
        return ImportContactsResult(items=items)

    @tracked("suppliers.refresh")
    def refresh_suppliers(self) -> ImportContactsResult:
        """Re-read every imported supplier's contact; local IDs never change."""
        tenant = self._gateway.tenant_id()
        suppliers = list(
            self._session.scalars(
                select(Supplier).where(Supplier.tenant_id == tenant).order_by(Supplier.id)
            )
        )
        contacts = {
            c["ContactID"]: c
            for c in self._gateway.run(
                tenant,
                lambda c: self._client.contacts_by_ids(c, [s.xero_contact_id for s in suppliers]),
            )
        }
        items: list[ImportItem] = []
        for supplier in suppliers:
            contact = contacts.get(supplier.xero_contact_id)
            if contact is None:
                items.append(
                    ImportItem(
                        contact_id=supplier.xero_contact_id,
                        result="not_found",
                        supplier=to_supplier_out(supplier),
                        message="The contact no longer exists in Xero; the supplier was kept.",
                    )
                )
                continue
            fields = supplier_fields(contact)
            changed = any(getattr(supplier, k) != v for k, v in fields.items())
            for key, value in fields.items():
                setattr(supplier, key, value)
            message = (
                "The contact is archived in Xero; bills for it may be refused."
                if contact.get("ContactStatus") != "ACTIVE"
                else None
            )
            items.append(
                ImportItem(
                    contact_id=supplier.xero_contact_id,
                    result="updated" if changed else "unchanged",
                    supplier=to_supplier_out(supplier),
                    message=message,
                )
            )
        self._log("suppliers.refresh", tenant, {i.contact_id: i.result for i in items})
        self._session.commit()
        return ImportContactsResult(items=items)

    def list_suppliers(self) -> list[SupplierOut]:
        tenant = self._gateway.tenant_id()
        rows = self._session.scalars(
            select(Supplier).where(Supplier.tenant_id == tenant).order_by(Supplier.id)
        )
        return [to_supplier_out(s) for s in rows]

    # --- chart of accounts (custom field 12) ---

    @tracked("accounts.import")
    def import_accounts(self) -> AccountImportResult:
        tenant = self._gateway.tenant_id()
        accounts = self._gateway.run(tenant, self._client.accounts)
        wanted: dict[str, dict[str, Any]] = {}
        skipped: list[str] = []
        for account in accounts:
            if account.get("Class") != "EXPENSE" or account.get("Status") != "ACTIVE":
                continue
            if not account.get("Code"):
                skipped.append(
                    f"{account.get('Name')}: has no code in Xero, so bills cannot use it"
                )
                continue
            wanted[account["AccountID"]] = account

        advisory_xact_lock(self._session, f"accounts:{tenant}")
        existing = {
            a.xero_account_id: a
            for a in self._session.scalars(
                select(ExpenseAccount).where(ExpenseAccount.tenant_id == tenant)
            )
        }
        created: list[ExpenseAccount] = []
        updated: list[ExpenseAccount] = []
        deactivated: list[ExpenseAccount] = []
        unchanged = 0
        for account_id, account in wanted.items():
            row = existing.get(account_id)
            if row is None:
                row = ExpenseAccount(
                    tenant_id=tenant,
                    xero_account_id=account_id,
                    code=account["Code"],
                    name=account["Name"],
                )
                self._session.add(row)
                created.append(row)
            elif (row.code, row.name, row.is_active) != (account["Code"], account["Name"], True):
                row.code, row.name, row.is_active = account["Code"], account["Name"], True
                updated.append(row)
            else:
                unchanged += 1
        for account_id, row in existing.items():
            if account_id not in wanted and row.is_active:
                row.is_active = False  # archived or retyped in Xero: keep the link, stop using it
                deactivated.append(row)
        self._session.flush()
        result = AccountImportResult(
            created=[to_account_out(a) for a in created],
            updated=[to_account_out(a) for a in updated],
            unchanged=unchanged,
            deactivated=[to_account_out(a) for a in deactivated],
            skipped=skipped,
        )
        self._log(
            "accounts.import",
            tenant,
            {"created": len(created), "updated": len(updated), "deactivated": len(deactivated)},
        )
        self._session.commit()
        return result

    def list_accounts(self) -> list[AccountOut]:
        tenant = self._gateway.tenant_id()
        rows = self._session.scalars(
            select(ExpenseAccount)
            .where(ExpenseAccount.tenant_id == tenant, ExpenseAccount.is_active)
            .order_by(ExpenseAccount.id)
        )
        return [to_account_out(a) for a in rows]

    def _log(self, kind: str, tenant: str, details: dict[str, Any]) -> None:
        self._session.add(
            ImportRun(tenant_id=tenant, kind=kind, outcome="success", details=details)
        )

    def _record_failure(self, kind: str, exc: AppError) -> None:
        self._session.rollback()
        self._session.add(
            ImportRun(
                kind=kind, outcome="failed", details={"error": exc.code, "messages": exc.messages}
            )
        )
        self._session.commit()
        logger.warning("%s failed: %s", kind, exc.code)
