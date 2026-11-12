import uuid
from datetime import datetime

from pydantic import BaseModel, EmailStr, Field

from app.models import OrderStatus, TicketStatus
from app.modules.campaigns.schemas import PromoOut
from app.modules.events.schemas import EventSummaryOut
from app.modules.payments.schemas import OrderPaymentOut, RefundOut


class AttendeeIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    email: EmailStr


class OrderItemIn(BaseModel):
    ticket_type_id: uuid.UUID
    quantity: int = Field(ge=1, le=50)
    # One entry per ticket; defaults to the account holder for every ticket.
    attendees: list[AttendeeIn] | None = None


class OrderIn(BaseModel):
    items: list[OrderItemIn] = Field(min_length=1, max_length=20)
    promo_code: str | None = Field(default=None, max_length=32)
    # Token from a Campaign QR link (?c=); takes precedence over promo_code.
    campaign_token: str | None = Field(default=None, max_length=64)
    # Access key for private events.
    key: str | None = None


class OrderLineOut(BaseModel):
    ticket_type_id: uuid.UUID
    ticket_type_name: str
    quantity: int
    unit_price: int
    line_total: int


class OrderPreviewOut(BaseModel):
    items: list[OrderLineOut]
    subtotal: int
    discount_total: int
    total: int
    currency: str
    promo: PromoOut | None


class TicketOut(BaseModel):
    id: uuid.UUID
    event_id: uuid.UUID
    order_id: uuid.UUID
    ticket_type_id: uuid.UUID
    ticket_type_name: str
    attendee_name: str
    attendee_email: str
    status: TicketStatus
    issued_at: datetime
    checked_in_at: datetime | None
    # Assigned seating is not part of the MVP; kept for a stable contract.
    seat: None = None


class AttendeeTicketOut(TicketOut):
    event: EventSummaryOut
    qr_payload: str | None
    pdf_url: str


class OrderOut(BaseModel):
    id: uuid.UUID
    event: EventSummaryOut
    status: OrderStatus
    buyer_name: str
    buyer_email: str
    subtotal: int
    discount_total: int
    total: int
    currency: str
    promo_code: str | None
    items: list[OrderLineOut]
    tickets: list[TicketOut]
    created_at: datetime
    # Paid checkouts: the tickets are held until expires_at, then the order expires.
    expires_at: datetime | None
    paid_at: datetime | None
    cancelled_at: datetime | None
    cancel_reason: str | None
    # Latest payment attempt (simulated) and the refund, if any.
    payment: OrderPaymentOut | None
    refund: RefundOut | None


class CancelOrderIn(BaseModel):
    reason: str | None = Field(default=None, max_length=2000)
