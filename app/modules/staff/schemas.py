import uuid
from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, Field

from app.models import CheckInAction, EventPhase, EventStatus
from app.modules.orders.schemas import TicketOut


class StaffEventOut(BaseModel):
    id: uuid.UUID
    title: str
    starts_at: datetime
    ends_at: datetime
    timezone: str
    venue_name: str
    venue_address: str
    venue_city: str
    cover_image_url: str | None
    status: EventStatus
    phase: EventPhase
    can_undo_check_in: bool


class EventStatsOut(BaseModel):
    registered: int
    checked_in: int
    remaining: int
    check_in_percentage: float


class CheckInRecordOut(BaseModel):
    id: uuid.UUID
    action: CheckInAction
    staff_user_id: uuid.UUID
    staff_name: str
    gate: str | None
    created_at: datetime


class ScanIn(BaseModel):
    qr_payload: str = Field(max_length=2048)
    gate: str | None = Field(default=None, max_length=100)


class CheckInIn(BaseModel):
    gate: str | None = Field(default=None, max_length=100)


class ScanOutcome(StrEnum):
    ADMITTED = "admitted"
    ALREADY_USED = "already_used"
    INVALID = "invalid"
    WRONG_EVENT = "wrong_event"
    CANCELLED = "cancelled"
    REFUNDED = "refunded"
    CAMPAIGN_QR = "campaign_qr"


class ScanMeta(BaseModel):
    duration_ms: int


class ScanResultOut(BaseModel):
    result: ScanOutcome
    message: str
    ticket: TicketOut | None
    previous_check_in: CheckInRecordOut | None
    stats: EventStatsOut
    meta: ScanMeta
