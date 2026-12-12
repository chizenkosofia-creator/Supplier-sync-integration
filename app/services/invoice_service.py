"""Sending Precoro invoices to Xero as bills, and remembering what happened."""

import logging
import uuid
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.clients.xero_accounting import XeroAccountingClient
from app.core.errors import AppError, NotConnectedError, XeroError, XeroNotFoundError
from app.db.models import BillLink, ExpenseAccount, SendAttempt, Supplier
from app.db.session import advisory_xact_lock
from app.schemas.invoice import (
    AttemptOut,
    InvoiceStatus,
    PrecoroInvoice,
    SendResult,
    TotalCheck,
)
from app.services.bill_builder import (
    account_option_id,
    account_option_ids,
    bill_number,
    build_bill,
    compare_total,
)
from app.services.xero_gateway import XeroGateway

logger = logging.getLogger(__name__)

GONE_STATUSES = {"VOIDED", "DELETED"}


class PreflightFailed(AppError):
    status_code = 422
    code = "preflight_failed"


class BillGone(AppError):
    status_code = 409
    code = "bill_voided"


@dataclass
class Outcome:
    action: str
    xero_invoice_id: str | None
    messages: list[str]
    xero_total: Decimal | None = None


class InvoiceService:
    def __init__(
        self, session: Session, gateway: XeroGateway, client: XeroAccountingClient
    ) -> None:
        self._session = session
        self._gateway = gateway
        self._client = client

    def send(
        self, invoice: PrecoroInvoice, *, replace_voided: bool = False
    ) -> tuple[SendResult, int]:
        """Returns the result and the HTTP status that suits it."""
        # Sends of one invoice run one after another, even across processes.
        advisory_xact_lock(self._session, f"invoice:{invoice.id}")
        tenant: str | None = None
        link: BillLink | None = None
        action = "create"
        try:
            tenant = self._gateway.tenant_id()
            link = self._session.get(BillLink, (tenant, invoice.id))
            action = "update" if link else "create"
            supplier, accounts = self._preflight(invoice, tenant)
            bill = build_bill(invoice, supplier, accounts)
            outcome = self._gateway.run(
                tenant,
                lambda credentials: self._deliver(
                    credentials, tenant, invoice, bill, link, supplier, replace_voided
                ),
            )
        except AppError as exc:
            self._record_failure(invoice, tenant, link, action, exc)
            self._session.commit()
            return self._result(invoice.id, tenant, exc.messages), exc.status_code

        self._session.add(
            SendAttempt(
                tenant_id=tenant,
                precoro_invoice_id=invoice.id,
                action=outcome.action,
                outcome="success",
                xero_invoice_id=outcome.xero_invoice_id,
                messages=outcome.messages,
                precoro_sum=invoice.sum,
                xero_total=outcome.xero_total,
            )
        )
        self._session.commit()
        return self._result(invoice.id, tenant, outcome.messages), 200

    def status(self, precoro_invoice_id: int) -> InvoiceStatus:
        try:
            tenant: str | None = self._gateway.tenant_id()
        except NotConnectedError:
            tenant = None
        return self._status(precoro_invoice_id, tenant)

    # --- steps ---

    def _preflight(
        self, invoice: PrecoroInvoice, tenant: str
    ) -> tuple[Supplier, dict[int, ExpenseAccount]]:
        problems: list[str] = []
        supplier = self._session.scalar(
            select(Supplier).where(Supplier.tenant_id == tenant, Supplier.id == invoice.supplier_id)
        )
        if supplier is None:
            problems.append(f"Supplier {invoice.supplier_id} is not imported from Xero.")

        option_ids = {o for item in invoice.items if (o := account_option_id(item)) is not None}
        accounts = {
            a.id: a
            for a in self._session.scalars(
                select(ExpenseAccount).where(
                    ExpenseAccount.tenant_id == tenant, ExpenseAccount.id.in_(option_ids)
                )
            )
        }
        for number, item in enumerate(invoice.items, start=1):
            option_id = account_option_id(item)
            where = f"Line {number} (item {item.id}, '{item.name}')"
            if len(account_option_ids(item)) > 1:
                problems.append(f"{where} has several values for custom field 12; expected one.")
            elif option_id is None:
                problems.append(f"{where} has no Chart of accounts (custom field 12) option.")
            elif option_id not in accounts:
                problems.append(
                    f"{where}: option {option_id} of custom field 12 is not an imported account."
                )
            elif not accounts[option_id].is_active:
                problems.append(
                    f"{where}: account option {option_id} ({accounts[option_id].code}) is "
                    "no longer an active expense account in Xero."
                )
        if problems:
            raise PreflightFailed("Nothing was sent to Xero.", details=problems)
        assert supplier is not None
        return supplier, accounts

    def _deliver(
        self,
        credentials: Any,
        tenant: str,
        invoice: PrecoroInvoice,
        bill: dict[str, Any],
        link: BillLink | None,
        supplier: Supplier,
        replace_voided: bool,
    ) -> Outcome:
        notes: list[str] = []
        existing_id = link.xero_invoice_id if link else None

        if link is None:
            # A crash after Xero created a bill but before we saved the link leaves such a bill.
            for found in self._client.find_bills(
                credentials, bill_number(invoice), supplier.xero_contact_id
            ):
                if found.get("Status") not in GONE_STATUSES:
                    existing_id = found["InvoiceID"]
                    notes.append(
                        f"Xero already had bill {existing_id} with this number for this "
                        "supplier; it was linked and updated instead of creating a duplicate."
                    )
                    break

        if existing_id:
            gone = self._why_gone(credentials, existing_id)
            if gone:
                if not replace_voided:
                    raise BillGone(
                        f"The linked bill {existing_id} {gone} in Xero, and Xero does not allow "
                        "changing it. Nothing was changed. Send again with ?replace_voided=true "
                        "to create a new bill and link it instead.",
                    )
                notes.append(f"Replaced bill {existing_id} (it {gone}) with a new bill.")
                existing_id = None

        if existing_id:
            saved = self._client.update_invoice(
                credentials, existing_id, bill, key=str(uuid.uuid4())
            )
            action = "update"
        else:
            saved = self._client.create_invoice(credentials, bill, str(uuid.uuid4()))
            action = "create"
        self._raise_if_refused(saved)

        xero_id = saved["InvoiceID"]
        if link is None:
            self._session.add(
                BillLink(tenant_id=tenant, precoro_invoice_id=invoice.id, xero_invoice_id=xero_id)
            )
        elif link.xero_invoice_id != xero_id:
            link.xero_invoice_id = xero_id

        total = saved.get("Total")
        check = compare_total(invoice.sum, Decimal(total)) if total is not None else None
        if check and not check.matches:
            notes.append(
                f"Xero calculated a total of {check.xero_total} but Precoro's sum is "
                f"{check.precoro_sum} (difference {check.difference})."
            )
        return Outcome(action, xero_id, notes, check.xero_total if check else None)

    def _why_gone(self, credentials: Any, xero_invoice_id: str) -> str | None:
        """Why the bill cannot be updated (voided, deleted, removed), or None if it can."""
        try:
            status = self._client.get_invoice(credentials, xero_invoice_id).get("Status")
        except XeroNotFoundError:
            return "no longer exists"
        return f"is {status}" if status in GONE_STATUSES else None

    @staticmethod
    def _raise_if_refused(saved: dict[str, Any]) -> None:
        errors = [e["Message"] for e in saved.get("ValidationErrors") or [] if e.get("Message")]
        if saved.get("HasErrors") or errors:
            raise XeroError("Xero refused the bill.", details=errors or ["Xero refused the bill."])

    # --- history ---

    def _record_failure(
        self,
        invoice: PrecoroInvoice,
        tenant: str | None,
        link: BillLink | None,
        action: str,
        exc: AppError,
    ) -> None:
        known_id = link.xero_invoice_id if link else None
        self._session.rollback()  # drops any half-done link
        advisory_xact_lock(self._session, f"invoice:{invoice.id}")
        self._session.add(
            SendAttempt(
                tenant_id=tenant,
                precoro_invoice_id=invoice.id,
                action=action,
                outcome="failed",
                xero_invoice_id=known_id,
                messages=exc.messages,
                precoro_sum=invoice.sum,
            )
        )
        logger.warning("Sending invoice %s failed: %s", invoice.id, exc.code)

    def _result(self, invoice_id: int, tenant: str | None, messages: list[str]) -> SendResult:
        status = self._status(invoice_id, tenant)
        return SendResult(**status.model_dump(), messages=messages)

    def _status(self, invoice_id: int, tenant: str | None) -> InvoiceStatus:
        attempts = list(
            self._session.scalars(
                select(SendAttempt)
                .where(SendAttempt.precoro_invoice_id == invoice_id)
                .order_by(SendAttempt.id.desc())
            )
        )
        link = self._session.get(BillLink, (tenant, invoice_id)) if tenant else None
        if link is None:  # not connected right now: fall back to what the history knows
            link_id = next((a.xero_invoice_id for a in attempts if a.xero_invoice_id), None)
        else:
            link_id = link.xero_invoice_id
        latest = attempts[0] if attempts else None
        status = "not_integrated"
        if latest is not None:
            status = "integrated" if latest.outcome == "success" else "failed"
        return InvoiceStatus(
            precoro_invoice_id=invoice_id,
            status=status,
            xero_invoice_id=link_id,
            # The comparison belongs to the last attempt; a failed one has none.
            total_check=_total_check(latest),
            attempts=[
                AttemptOut(
                    at=a.created_at,
                    action=a.action,
                    outcome=a.outcome,
                    xero_invoice_id=a.xero_invoice_id,
                    messages=a.messages,
                    total_check=_total_check(a),
                )
                for a in attempts
            ],
        )


def _total_check(attempt: SendAttempt | None) -> TotalCheck | None:
    if attempt is None or attempt.xero_total is None:
        return None
    return compare_total(attempt.precoro_sum, attempt.xero_total)
