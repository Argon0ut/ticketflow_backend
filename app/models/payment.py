"""Simulated payments (SRS 3.2, 4.5, 4.6, 4.9).

The academic MVP moves no real money: every payment and refund is processed by an internal
simulation and stored with its provider name, so it is never presented as a real transaction."""

import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import CheckConstraint, ForeignKey, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base, IdMixin, TimestampMixin, str_enum
from app.models.event import Event
from app.models.order import Order
from app.models.user import User

DEFAULT_ACTIVATION_FEE = 5_000
DEFAULT_PROCESSING_FEE_BPS = 250  # 2.5 %


class PaymentKind(StrEnum):
    ORDER = "order"
    ACTIVATION_FEE = "activation_fee"


class PaymentStatus(StrEnum):
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class Payment(IdMixin, Base):
    """One charge attempt: a ticket order or an event's paid-sales activation fee."""

    __tablename__ = "payments"

    kind: Mapped[PaymentKind] = mapped_column(str_enum(PaymentKind))
    status: Mapped[PaymentStatus] = mapped_column(str_enum(PaymentStatus))
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True)
    event_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("events.id"), index=True)
    order_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("orders.id"), index=True)
    # Whole tenge. The processing fee is deducted from the organizer's payout (SRS 3.3).
    amount: Mapped[int] = mapped_column(Integer)
    processing_fee: Mapped[int] = mapped_column(Integer, default=0)
    currency: Mapped[str] = mapped_column(String(3), default="KZT")
    provider: Mapped[str] = mapped_column(String(64))
    reference: Mapped[str] = mapped_column(String(64), unique=True)
    failure_reason: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())

    user: Mapped[User] = relationship()
    event: Mapped[Event] = relationship()
    order: Mapped[Order | None] = relationship()


class Refund(IdMixin, Base):
    """A full refund of a paid order (SRS 4.9)."""

    __tablename__ = "refunds"

    order_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("orders.id"), unique=True)
    payment_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("payments.id"))
    event_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("events.id"), index=True)
    amount: Mapped[int] = mapped_column(Integer)
    currency: Mapped[str] = mapped_column(String(3), default="KZT")
    provider: Mapped[str] = mapped_column(String(64))
    reference: Mapped[str] = mapped_column(String(64), unique=True)
    reason: Mapped[str | None] = mapped_column(Text)
    created_by_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())

    order: Mapped[Order] = relationship()
    event: Mapped[Event] = relationship()
    created_by: Mapped[User] = relationship()


class PayoutAccount(TimestampMixin, Base):
    """An organizer's identity and payout details (SRS 3.2 steps 2 and 4).

    Verification is simulated: valid details are accepted at once."""

    __tablename__ = "payout_accounts"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    legal_name: Mapped[str] = mapped_column(String(200))
    # Kazakhstan IIN (individuals) or BIN (companies): 12 digits.
    tax_id: Mapped[str] = mapped_column(String(12))
    bank_name: Mapped[str] = mapped_column(String(200))
    iban: Mapped[str] = mapped_column(String(34))
    verified_at: Mapped[datetime | None]


class PaidSalesStatus(StrEnum):
    NOT_ACTIVATED = "not_activated"
    ACTIVE = "active"
    SUSPENDED = "suspended"


class PaidSalesActivation(IdMixin, TimestampMixin, Base):
    """Paid ticket sales for one event (SRS 4.5). Activation never carries over to other events."""

    __tablename__ = "paid_sales_activations"

    event_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("events.id", ondelete="CASCADE"), unique=True
    )
    fee_amount: Mapped[int] = mapped_column(Integer)
    fee_payment_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("payments.id"))
    terms_accepted_at: Mapped[datetime | None]
    activated_at: Mapped[datetime | None]
    suspended_at: Mapped[datetime | None]
    suspended_reason: Mapped[str | None] = mapped_column(Text)
    suspended_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))

    event: Mapped[Event] = relationship(back_populates="paid_sales")
    fee_payment: Mapped[Payment | None] = relationship()

    @property
    def status(self) -> PaidSalesStatus:
        if self.suspended_at is not None:
            return PaidSalesStatus.SUSPENDED
        if self.activated_at is not None:
            return PaidSalesStatus.ACTIVE
        return PaidSalesStatus.NOT_ACTIVATED

    @property
    def is_active(self) -> bool:
        return self.status == PaidSalesStatus.ACTIVE


class PlatformSettings(TimestampMixin, Base):
    """Platform-wide settings platform admins can change (SRS 4.12). A single row."""

    __tablename__ = "platform_settings"
    __table_args__ = (CheckConstraint("id = 1", name="single_row"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    activation_fee: Mapped[int] = mapped_column(Integer, default=DEFAULT_ACTIVATION_FEE)
    processing_fee_bps: Mapped[int] = mapped_column(Integer, default=DEFAULT_PROCESSING_FEE_BPS)
    updated_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
