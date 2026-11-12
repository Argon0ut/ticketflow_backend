import uuid
from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING

from sqlalchemy import Boolean, ForeignKey, Integer, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base, IdMixin, TimestampMixin, str_enum, utcnow
from app.models.user import User

if TYPE_CHECKING:
    from app.models.payment import PaidSalesActivation


class EventStatus(StrEnum):
    DRAFT = "draft"
    PUBLISHED = "published"
    CANCELLED = "cancelled"


class EventPhase(StrEnum):
    """Organizer dashboard classification (SRS 4.16), derived from status and dates."""

    DRAFT = "draft"
    UPCOMING = "upcoming"
    ACTIVE = "active"
    COMPLETED = "completed"
    CANCELLED = "cancelled"


class Visibility(StrEnum):
    PUBLIC = "public"
    UNLISTED = "unlisted"
    PRIVATE = "private"


class EventCategory(StrEnum):
    CONCERT = "concert"
    CONFERENCE = "conference"
    EDUCATION = "education"
    SPORTS = "sports"
    THEATRE = "theatre"
    FESTIVAL = "festival"
    MEETUP = "meetup"
    EXHIBITION = "exhibition"
    OTHER = "other"


class Event(IdMixin, TimestampMixin, Base):
    __tablename__ = "events"

    organizer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True)
    title: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    category: Mapped[EventCategory] = mapped_column(str_enum(EventCategory))
    cover_image_url: Mapped[str | None] = mapped_column(String(1000))
    venue_name: Mapped[str] = mapped_column(String(200))
    venue_address: Mapped[str] = mapped_column(String(500))
    venue_city: Mapped[str] = mapped_column(String(100), index=True)
    starts_at: Mapped[datetime] = mapped_column(index=True)
    ends_at: Mapped[datetime]
    timezone: Mapped[str] = mapped_column(String(64), default="Asia/Almaty")
    visibility: Mapped[Visibility] = mapped_column(str_enum(Visibility), default=Visibility.PUBLIC)
    # Private events are only reachable with this key in the link.
    access_key: Mapped[str] = mapped_column(String(64))
    status: Mapped[EventStatus] = mapped_column(str_enum(EventStatus), default=EventStatus.DRAFT)
    registration_opens_at: Mapped[datetime | None]
    registration_closes_at: Mapped[datetime | None]
    capacity: Mapped[int | None] = mapped_column(Integer)
    # Shown to attendees before they buy (SRS 4.9).
    refund_policy: Mapped[str] = mapped_column(Text, default="", server_default="")
    published_at: Mapped[datetime | None]
    cancelled_at: Mapped[datetime | None]
    cancel_reason: Mapped[str | None] = mapped_column(Text)
    is_suspended: Mapped[bool] = mapped_column(Boolean, default=False)
    suspended_reason: Mapped[str | None] = mapped_column(Text)
    duplicated_from_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("events.id"))

    organizer: Mapped[User] = relationship()
    ticket_types: Mapped[list["TicketType"]] = relationship(
        back_populates="event", order_by="TicketType.sort_order, TicketType.created_at"
    )
    paid_sales: Mapped["PaidSalesActivation | None"] = relationship(back_populates="event")

    @property
    def paid_sales_open(self) -> bool:
        """Paid ticket types can be sold: activated for this event and not suspended."""
        return self.paid_sales is not None and self.paid_sales.is_active

    @property
    def phase(self) -> EventPhase:
        if self.status == EventStatus.CANCELLED:
            return EventPhase.CANCELLED
        if self.status == EventStatus.DRAFT:
            return EventPhase.DRAFT
        now = utcnow()
        if self.ends_at <= now:
            return EventPhase.COMPLETED
        if self.starts_at <= now:
            return EventPhase.ACTIVE
        return EventPhase.UPCOMING


class TicketType(IdMixin, TimestampMixin, Base):
    __tablename__ = "ticket_types"

    event_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("events.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[str | None] = mapped_column(Text)
    # Whole tenge. Paid ticket types are sold only once the event's paid sales are active.
    price: Mapped[int] = mapped_column(Integer, default=0)
    currency: Mapped[str] = mapped_column(String(3), default="KZT")
    quantity: Mapped[int] = mapped_column(Integer)
    max_per_order: Mapped[int] = mapped_column(Integer, default=10)
    sales_start_at: Mapped[datetime | None]
    sales_end_at: Mapped[datetime | None]
    is_hidden: Mapped[bool] = mapped_column(Boolean, default=False)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)

    event: Mapped[Event] = relationship(back_populates="ticket_types")


class StaffAssignment(IdMixin, Base):
    """Grants a user Event Admin access (mobile check-in) for one event."""

    __tablename__ = "staff_assignments"
    __table_args__ = (UniqueConstraint("event_id", "user_id"),)

    event_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("events.id", ondelete="CASCADE"), index=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    can_undo_check_in: Mapped[bool] = mapped_column(Boolean, default=False)
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())

    event: Mapped[Event] = relationship()
    user: Mapped[User] = relationship(foreign_keys=[user_id])


class ReportStatus(StrEnum):
    OPEN = "open"
    REVIEWED = "reviewed"
    DISMISSED = "dismissed"


class EventReport(IdMixin, Base):
    """A user's report of an event for platform-admin moderation."""

    __tablename__ = "event_reports"

    event_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("events.id", ondelete="CASCADE"), index=True
    )
    reporter_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    reason: Mapped[str] = mapped_column(Text)
    status: Mapped[ReportStatus] = mapped_column(str_enum(ReportStatus), default=ReportStatus.OPEN)
    reviewed_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    reviewed_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())

    event: Mapped[Event] = relationship()
    reporter: Mapped[User] = relationship(foreign_keys=[reporter_id])
