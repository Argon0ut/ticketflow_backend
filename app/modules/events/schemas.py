import uuid
from datetime import datetime
from typing import Self
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import AwareDatetime, BaseModel, EmailStr, Field, field_validator, model_validator

from app.core.schemas import Schema
from app.models import (
    EventCategory,
    EventPhase,
    EventStatus,
    PaidSalesStatus,
    ReportStatus,
    Visibility,
)


def _check_timezone(value: str | None) -> str | None:
    if value is None:
        return value
    try:
        ZoneInfo(value)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError("Unknown IANA time zone") from exc
    return value


class EventIn(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=20000)
    category: EventCategory
    venue_name: str = Field(min_length=1, max_length=200)
    venue_address: str = Field(min_length=1, max_length=500)
    venue_city: str = Field(min_length=1, max_length=100)
    starts_at: AwareDatetime
    ends_at: AwareDatetime
    timezone: str = "Asia/Almaty"
    visibility: Visibility = Visibility.PUBLIC
    registration_opens_at: AwareDatetime | None = None
    registration_closes_at: AwareDatetime | None = None
    capacity: int | None = Field(default=None, ge=1, le=1_000_000)
    refund_policy: str = Field(default="", max_length=5000)

    _tz = field_validator("timezone")(_check_timezone)


class EventUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=20000)
    category: EventCategory | None = None
    venue_name: str | None = Field(default=None, min_length=1, max_length=200)
    venue_address: str | None = Field(default=None, min_length=1, max_length=500)
    venue_city: str | None = Field(default=None, min_length=1, max_length=100)
    starts_at: AwareDatetime | None = None
    ends_at: AwareDatetime | None = None
    timezone: str | None = None
    visibility: Visibility | None = None
    registration_opens_at: AwareDatetime | None = None
    registration_closes_at: AwareDatetime | None = None
    capacity: int | None = Field(default=None, ge=1, le=1_000_000)
    refund_policy: str | None = Field(default=None, max_length=5000)

    _tz = field_validator("timezone")(_check_timezone)


class CancelIn(BaseModel):
    reason: str | None = Field(default=None, max_length=2000)


class TicketTypeIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=2000)
    # Whole tenge. Paid types go on sale once the event's paid sales are activated.
    price: int = Field(default=0, ge=0, le=10_000_000)
    quantity: int = Field(ge=1, le=1_000_000)
    max_per_order: int = Field(default=10, ge=1, le=50)
    sales_start_at: AwareDatetime | None = None
    sales_end_at: AwareDatetime | None = None
    is_hidden: bool = False
    sort_order: int = 0

    @model_validator(mode="after")
    def _window(self) -> Self:
        if self.sales_start_at and self.sales_end_at and self.sales_end_at <= self.sales_start_at:
            raise ValueError("sales_end_at must be after sales_start_at")
        return self


class TicketTypeUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=2000)
    price: int | None = Field(default=None, ge=0, le=10_000_000)
    quantity: int | None = Field(default=None, ge=1, le=1_000_000)
    max_per_order: int | None = Field(default=None, ge=1, le=50)
    sales_start_at: AwareDatetime | None = None
    sales_end_at: AwareDatetime | None = None
    is_hidden: bool | None = None
    sort_order: int | None = None


class TicketTypeOut(Schema):
    """Organizer view with inventory counts (SRS 4.3)."""

    id: uuid.UUID
    name: str
    description: str | None
    price: int
    currency: str
    quantity: int
    max_per_order: int
    sales_start_at: datetime | None
    sales_end_at: datetime | None
    is_hidden: bool
    sort_order: int
    available: int
    reserved: int
    sold: int
    checked_in: int
    cancelled: int
    refunded: int


class PublicTicketTypeOut(Schema):
    id: uuid.UUID
    name: str
    description: str | None
    price: int
    currency: str
    max_per_order: int
    sales_start_at: datetime | None
    sales_end_at: datetime | None
    available: int
    sold_out: bool
    on_sale: bool


class OrganizerSummary(BaseModel):
    id: uuid.UUID
    display_name: str


class EventFields(Schema):
    id: uuid.UUID
    title: str
    description: str
    category: EventCategory
    cover_image_url: str | None
    venue_name: str
    venue_address: str
    venue_city: str
    starts_at: datetime
    ends_at: datetime
    timezone: str
    visibility: Visibility
    status: EventStatus
    phase: EventPhase
    registration_opens_at: datetime | None
    registration_closes_at: datetime | None
    capacity: int | None
    refund_policy: str
    url: str


class EventSummaryOut(Schema):
    id: uuid.UUID
    title: str
    category: EventCategory
    cover_image_url: str | None
    venue_name: str
    venue_city: str
    starts_at: datetime
    ends_at: datetime
    timezone: str
    status: EventStatus
    phase: EventPhase
    visibility: Visibility


class PublicEventOut(EventFields):
    organizer: OrganizerSummary
    on_sale: bool
    paid_sales_open: bool
    ticket_types: list[PublicTicketTypeOut]


class OrganizerEventOut(EventFields):
    access_key: str
    published_at: datetime | None
    cancelled_at: datetime | None
    cancel_reason: str | None
    is_suspended: bool
    suspended_reason: str | None
    duplicated_from_id: uuid.UUID | None
    created_at: datetime
    updated_at: datetime
    registered: int
    checked_in: int
    paid_sales_status: PaidSalesStatus
    ticket_types: list[TicketTypeOut]


class StaffAssignmentIn(BaseModel):
    email: EmailStr
    can_undo_check_in: bool = False


class StaffAssignmentUpdate(BaseModel):
    can_undo_check_in: bool


class StaffAssignmentOut(BaseModel):
    id: uuid.UUID
    user_id: uuid.UUID
    email: str
    full_name: str
    can_undo_check_in: bool
    created_at: datetime


class ReportIn(BaseModel):
    reason: str = Field(min_length=3, max_length=2000)


class ReportOut(Schema):
    id: uuid.UUID
    event_id: uuid.UUID
    reporter_id: uuid.UUID
    reason: str
    status: ReportStatus
    reviewed_at: datetime | None
    created_at: datetime
