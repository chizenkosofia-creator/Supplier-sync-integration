"""Tables. Everything linked to Xero is scoped by tenant_id, so that connecting a different
organisation never reuses another organisation's ContactIDs, AccountIDs or InvoiceIDs."""

from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base

CHART_OF_ACCOUNTS_FIELD_ID = 12


def _timestamp(**kwargs) -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now(), **kwargs)


class XeroConnection(Base):
    """The single Xero connection. The row survives disconnection (tokens are wiped) so
    that links and history of the last organisation can still be shown."""

    __tablename__ = "xero_connection"
    __table_args__ = (CheckConstraint("id = 1", name="single_row"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    tenant_id: Mapped[str] = mapped_column(String(64))
    tenant_name: Mapped[str] = mapped_column(String(255))
    connection_id: Mapped[str] = mapped_column(String(64))
    access_token: Mapped[str | None] = mapped_column(Text)
    refresh_token: Mapped[str | None] = mapped_column(Text)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    connected_at: Mapped[datetime] = _timestamp()
    updated_at: Mapped[datetime] = _timestamp(onupdate=func.now())
    disconnected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    disconnect_reason: Mapped[str | None] = mapped_column(Text)


class OAuthState(Base):
    __tablename__ = "oauth_states"

    state_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Supplier(Base):
    __tablename__ = "suppliers"
    __table_args__ = (UniqueConstraint("tenant_id", "xero_contact_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64))
    xero_contact_id: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(Text)
    email: Mapped[str | None] = mapped_column(Text)
    tax_number: Mapped[str | None] = mapped_column(Text)
    default_currency: Mapped[str | None] = mapped_column(String(3))
    created_at: Mapped[datetime] = _timestamp()
    updated_at: Mapped[datetime] = _timestamp(onupdate=func.now())


class ExpenseAccount(Base):
    """An option of Precoro custom field 12; `id` is the payload's `option_id`."""

    __tablename__ = "expense_accounts"
    __table_args__ = (UniqueConstraint("tenant_id", "xero_account_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64))
    xero_account_id: Mapped[str] = mapped_column(String(64))
    code: Mapped[str | None] = mapped_column(String(50))
    name: Mapped[str] = mapped_column(Text)
    # False once Xero no longer lists it as an active expense account.
    is_active: Mapped[bool] = mapped_column(default=True)
    created_at: Mapped[datetime] = _timestamp()
    updated_at: Mapped[datetime] = _timestamp(onupdate=func.now())


class BillLink(Base):
    __tablename__ = "bill_links"
    __table_args__ = (UniqueConstraint("tenant_id", "xero_invoice_id"),)

    tenant_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    precoro_invoice_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    xero_invoice_id: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = _timestamp()


class SendAttempt(Base):
    __tablename__ = "send_attempts"
    __table_args__ = (
        CheckConstraint("action IN ('create', 'update')", name="action"),
        CheckConstraint("outcome IN ('success', 'failed')", name="outcome"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    # NULL when the app had never been connected at the time of the attempt.
    tenant_id: Mapped[str | None] = mapped_column(String(64))
    precoro_invoice_id: Mapped[int] = mapped_column(BigInteger, index=True)
    created_at: Mapped[datetime] = _timestamp()
    action: Mapped[str] = mapped_column(String(10))
    outcome: Mapped[str] = mapped_column(String(10))
    xero_invoice_id: Mapped[str | None] = mapped_column(String(64))
    messages: Mapped[list[str]] = mapped_column(JSONB, default=list)
    precoro_sum: Mapped[Decimal] = mapped_column(Numeric)
    xero_total: Mapped[Decimal | None] = mapped_column(Numeric)


class ImportRun(Base):
    __tablename__ = "import_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[str | None] = mapped_column(String(64))
    kind: Mapped[str] = mapped_column(String(32))
    created_at: Mapped[datetime] = _timestamp()
    outcome: Mapped[str] = mapped_column(String(10))
    details: Mapped[dict] = mapped_column(JSONB, default=dict)
