import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import ColumnElement, ForeignKey, Index, Integer, String, Text, and_, func, or_
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base, IdMixin, TimestampMixin, str_enum
from app.models.event import Event, TicketType
from app.models.user import User


class OrderStatus(StrEnum):
    # Paid checkout: inventory is held until `expires_at`; no tickets exist yet (SRS 4.6).
    PENDING_PAYMENT = "pending_payment"
    CONFIRMED = "confirmed"
    CANCELLED = "cancelled"
    # The hold ran out before payment.
    EXPIRED = "expired"
    REFUNDED = "refunded"


class Order(IdMixin, TimestampMixin, Base):
    __tablename__ = "orders"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True)
    event_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("events.id"), index=True)
    status: Mapped[OrderStatus] = mapped_column(
        str_enum(OrderStatus), default=OrderStatus.CONFIRMED
    )
    # Amounts in whole tenge.
    subtotal: Mapped[int] = mapped_column(Integer, default=0)
    discount_total: Mapped[int] = mapped_column(Integer, default=0)
    total: Mapped[int] = mapped_column(Integer, default=0)
    currency: Mapped[str] = mapped_column(String(3), default="KZT")
    campaign_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("promo_campaigns.id"), index=True
    )
    expires_at: Mapped[datetime | None]
    paid_at: Mapped[datetime | None]
    cancelled_at: Mapped[datetime | None]
    cancelled_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    cancel_reason: Mapped[str | None] = mapped_column(Text)

    user: Mapped[User] = relationship(foreign_keys=[user_id])
    event: Mapped[Event] = relationship()
    items: Mapped[list["OrderItem"]] = relationship(back_populates="order")
    tickets: Mapped[list["Ticket"]] = relationship(
        back_populates="order", order_by="Ticket.issued_at"
    )


def order_holds_inventory(now: datetime) -> ColumnElement[bool]:
    """Orders whose tickets count against inventory: confirmed, or awaiting payment in time."""
    return or_(
        Order.status == OrderStatus.CONFIRMED,
        and_(Order.status == OrderStatus.PENDING_PAYMENT, Order.expires_at > now),
    )


def order_status_is(status: OrderStatus, now: datetime) -> ColumnElement[bool]:
    """Filter by the status an order reads as: an overdue checkout counts as expired."""
    match status:
        case OrderStatus.PENDING_PAYMENT:
            return and_(Order.status == status, Order.expires_at > now)
        case OrderStatus.EXPIRED:
            overdue = and_(Order.status == OrderStatus.PENDING_PAYMENT, Order.expires_at <= now)
            return or_(Order.status == status, overdue)
    return Order.status == status


class OrderItem(IdMixin, Base):
    __tablename__ = "order_items"

    order_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("orders.id", ondelete="CASCADE"), index=True
    )
    ticket_type_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("ticket_types.id"))
    quantity: Mapped[int] = mapped_column(Integer)
    unit_price: Mapped[int] = mapped_column(Integer)
    line_total: Mapped[int] = mapped_column(Integer)
    # [{"name", "email"}] per ticket, kept until the tickets are issued after payment.
    attendees: Mapped[list[dict[str, str]]] = mapped_column(
        JSONB, default=list, server_default="[]"
    )

    order: Mapped[Order] = relationship(back_populates="items")
    ticket_type: Mapped[TicketType] = relationship()


class TicketStatus(StrEnum):
    VALID = "valid"
    CHECKED_IN = "checked_in"
    CANCELLED = "cancelled"
    REFUNDED = "refunded"


# Tickets that still count as registered (hold inventory).
ACTIVE_TICKET_STATUSES = (TicketStatus.VALID, TicketStatus.CHECKED_IN)


class Ticket(IdMixin, Base):
    __tablename__ = "tickets"
    __table_args__ = (Index("ix_tickets_event_status", "event_id", "status"),)

    order_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("orders.id", ondelete="CASCADE"), index=True
    )
    order_item_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("order_items.id", ondelete="CASCADE")
    )
    event_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("events.id"))
    ticket_type_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("ticket_types.id"), index=True)
    holder_user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True)
    attendee_name: Mapped[str] = mapped_column(String(200))
    attendee_email: Mapped[str] = mapped_column(String(320))
    status: Mapped[TicketStatus] = mapped_column(str_enum(TicketStatus), default=TicketStatus.VALID)
    issued_at: Mapped[datetime] = mapped_column(server_default=func.now())
    checked_in_at: Mapped[datetime | None]
    cancelled_at: Mapped[datetime | None]

    order: Mapped[Order] = relationship(back_populates="tickets")
    event: Mapped[Event] = relationship()
    ticket_type: Mapped[TicketType] = relationship()


class CheckInAction(StrEnum):
    CHECK_IN = "check_in"
    UNDO = "undo"


class CheckInRecord(IdMixin, Base):
    __tablename__ = "check_in_records"

    ticket_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tickets.id", ondelete="CASCADE"), index=True
    )
    event_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("events.id"), index=True)
    staff_user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    action: Mapped[CheckInAction] = mapped_column(str_enum(CheckInAction))
    gate: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())

    staff_user: Mapped[User] = relationship()
