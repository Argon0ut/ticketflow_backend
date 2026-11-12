import re
import uuid
from datetime import datetime

from pydantic import BaseModel, Field, field_validator

from app.models import PaidSalesStatus, PaymentKind, PaymentStatus
from app.modules.payments.provider import SimulatedOutcome


class SimulatedPaymentIn(BaseModel):
    """Outcome of the simulated card payment; no card details are ever sent."""

    outcome: SimulatedOutcome = SimulatedOutcome.APPROVE


class PaymentOut(BaseModel):
    id: uuid.UUID
    kind: PaymentKind
    status: PaymentStatus
    amount: int
    processing_fee: int
    currency: str
    provider: str
    reference: str
    failure_reason: str | None
    # Always true in the MVP: clients must label these as demonstration payments.
    simulated: bool = True
    created_at: datetime


class OrderPaymentOut(BaseModel):
    """What the buyer sees of their payment (the processing fee is the organizer's)."""

    status: PaymentStatus
    amount: int
    currency: str
    reference: str
    simulated: bool = True
    created_at: datetime


class RefundOut(BaseModel):
    id: uuid.UUID
    order_id: uuid.UUID
    amount: int
    currency: str
    reference: str
    reason: str | None
    simulated: bool = True
    created_at: datetime


class RefundIn(BaseModel):
    reason: str | None = Field(default=None, max_length=2000)


def _compact(value: str) -> str:
    return re.sub(r"\s+", "", value).upper()


class PayoutAccountIn(BaseModel):
    legal_name: str = Field(min_length=2, max_length=200)
    tax_id: str = Field(description="IIN or BIN: 12 digits")
    bank_name: str = Field(min_length=2, max_length=200)
    iban: str = Field(description="Kazakhstan IBAN: KZ + 18 characters")

    @field_validator("tax_id")
    @classmethod
    def _tax_id(cls, value: str) -> str:
        value = _compact(value)
        if not re.fullmatch(r"\d{12}", value):
            raise ValueError("IIN/BIN must be 12 digits")
        return value

    @field_validator("iban")
    @classmethod
    def _iban(cls, value: str) -> str:
        value = _compact(value)
        if not re.fullmatch(r"KZ\d{2}[A-Z0-9]{16}", value):
            raise ValueError("Enter a Kazakhstan IBAN: KZ followed by 18 characters")
        return value


class PayoutAccountOut(BaseModel):
    legal_name: str
    tax_id_masked: str
    bank_name: str
    iban_masked: str
    verified_at: datetime | None
    simulated: bool = True
    updated_at: datetime


class ActivationChecklist(BaseModel):
    """SRS 3.2: the steps that must all be done before paid tickets go on sale."""

    paid_ticket_type: bool
    identity_verified: bool
    payout_account: bool
    terms_accepted: bool
    fee_paid: bool


class PaidSalesOut(BaseModel):
    event_id: uuid.UUID
    status: PaidSalesStatus
    fee_amount: int
    currency: str = "KZT"
    checklist: ActivationChecklist
    activated_at: datetime | None
    suspended_at: datetime | None
    suspended_reason: str | None
    fee_payment: PaymentOut | None


class ActivateIn(SimulatedPaymentIn):
    accept_terms: bool = Field(description="The organizer accepts the paid-event terms")


class SuspendPaidSalesIn(BaseModel):
    reason: str = Field(min_length=3, max_length=2000)


class PlatformSettingsIn(BaseModel):
    activation_fee: int = Field(ge=0, le=10_000_000, description="Per event, whole tenge")
    processing_fee_bps: int = Field(ge=0, le=2_000, description="Basis points: 250 = 2.5 %")


class PlatformSettingsOut(PlatformSettingsIn):
    currency: str = "KZT"
    updated_at: datetime | None


class AdminPaidSalesOut(PaidSalesOut):
    event_title: str
    organizer_email: str
    created_at: datetime


class AdminPaymentOut(PaymentOut):
    event_id: uuid.UUID
    event_title: str
    order_id: uuid.UUID | None
    payer_email: str


class AdminRefundOut(RefundOut):
    event_id: uuid.UUID
    event_title: str
    refunded_by: str
