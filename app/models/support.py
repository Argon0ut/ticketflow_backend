import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import Boolean, ForeignKey, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base, IdMixin, TimestampMixin, str_enum
from app.models.event import Event
from app.models.user import User


class CaseKind(StrEnum):
    # Attendee <-> event organizer staff.
    ATTENDEE = "attendee"
    # Organizer <-> platform admins.
    ORGANIZER = "organizer"


class CaseCategory(StrEnum):
    TICKET_DELIVERY = "ticket_delivery"
    PAYMENT = "payment"
    REFUND = "refund"
    SEATING = "seating"
    EVENT_INFORMATION = "event_information"
    CHECK_IN = "check_in"
    ACCOUNT = "account"
    ACTIVATION = "activation"
    TECHNICAL = "technical"
    OTHER = "other"


class CaseStatus(StrEnum):
    OPEN = "open"
    IN_PROGRESS = "in_progress"
    WAITING_FOR_CUSTOMER = "waiting_for_customer"
    RESOLVED = "resolved"


class SupportCase(IdMixin, TimestampMixin, Base):
    __tablename__ = "support_cases"

    kind: Mapped[CaseKind] = mapped_column(str_enum(CaseKind))
    category: Mapped[CaseCategory] = mapped_column(str_enum(CaseCategory))
    subject: Mapped[str] = mapped_column(String(200))
    status: Mapped[CaseStatus] = mapped_column(str_enum(CaseStatus), default=CaseStatus.OPEN)
    requester_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True)
    assigned_to_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), index=True)
    event_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("events.id"), index=True)
    order_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("orders.id"))
    ticket_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("tickets.id"))
    escalated: Mapped[bool] = mapped_column(Boolean, default=False)
    last_message_at: Mapped[datetime] = mapped_column(server_default=func.now())
    resolved_at: Mapped[datetime | None]

    requester: Mapped[User] = relationship(foreign_keys=[requester_id])
    assigned_to: Mapped[User | None] = relationship(foreign_keys=[assigned_to_id])
    event: Mapped[Event | None] = relationship()
    messages: Mapped[list["SupportMessage"]] = relationship(
        back_populates="case", order_by="SupportMessage.created_at"
    )


class SupportMessage(IdMixin, Base):
    __tablename__ = "support_messages"

    case_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("support_cases.id", ondelete="CASCADE"), index=True
    )
    author_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    body: Mapped[str] = mapped_column(Text)
    from_staff: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())

    case: Mapped[SupportCase] = relationship(back_populates="messages")
    author: Mapped[User] = relationship()
