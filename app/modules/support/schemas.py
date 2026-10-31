import uuid
from datetime import datetime

from pydantic import BaseModel, Field

from app.models import CaseCategory, CaseKind, CaseStatus


class CaseIn(BaseModel):
    """Open a case. Attendee cases come from an event, order or ticket page; organizer cases
    (kind=organizer) go to platform support."""

    kind: CaseKind = CaseKind.ATTENDEE
    category: CaseCategory
    subject: str = Field(min_length=3, max_length=200)
    message: str = Field(min_length=1, max_length=5000)
    event_id: uuid.UUID | None = None
    order_id: uuid.UUID | None = None
    ticket_id: uuid.UUID | None = None
    # Access key when the case is opened from a private event page.
    event_key: str | None = None


class CaseUpdate(BaseModel):
    status: CaseStatus | None = None
    assigned_to_id: uuid.UUID | None = None
    # Set to true to clear the assignee.
    unassign: bool = False
    escalated: bool | None = None


class MessageIn(BaseModel):
    body: str = Field(min_length=1, max_length=5000)


class PersonOut(BaseModel):
    id: uuid.UUID
    full_name: str


class MessageOut(BaseModel):
    id: uuid.UUID
    author: PersonOut
    body: str
    from_staff: bool
    created_at: datetime


class CaseOut(BaseModel):
    id: uuid.UUID
    kind: CaseKind
    category: CaseCategory
    subject: str
    status: CaseStatus
    requester: PersonOut
    assigned_to: PersonOut | None
    event_id: uuid.UUID | None
    event_title: str | None
    order_id: uuid.UUID | None
    ticket_id: uuid.UUID | None
    escalated: bool
    can_manage: bool
    last_message_at: datetime
    resolved_at: datetime | None
    created_at: datetime


class CaseDetailOut(CaseOut):
    messages: list[MessageOut]
