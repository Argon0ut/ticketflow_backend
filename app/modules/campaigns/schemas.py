import uuid
from datetime import datetime
from typing import Self

from pydantic import AwareDatetime, BaseModel, Field, model_validator

from app.models import DiscountType


class CampaignIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    code: str | None = Field(default=None, min_length=3, max_length=32, pattern=r"^[A-Za-z0-9_-]+$")
    discount_type: DiscountType
    discount_value: int = Field(ge=1)
    valid_from: AwareDatetime | None = None
    valid_until: AwareDatetime | None = None
    max_redemptions: int | None = Field(default=None, ge=1)
    ticket_type_ids: list[uuid.UUID] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.discount_type == DiscountType.PERCENT and self.discount_value > 100:
            raise ValueError("A percentage discount cannot exceed 100")
        if self.valid_from and self.valid_until and self.valid_until <= self.valid_from:
            raise ValueError("valid_until must be after valid_from")
        return self


class CampaignUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    valid_from: AwareDatetime | None = None
    valid_until: AwareDatetime | None = None
    max_redemptions: int | None = Field(default=None, ge=1)
    ticket_type_ids: list[uuid.UUID] | None = None
    is_active: bool | None = None


class CampaignStats(BaseModel):
    redemptions: int
    orders: int
    tickets_sold: int
    gross_revenue: int
    discount_amount: int
    net_revenue: int


class CampaignOut(BaseModel):
    id: uuid.UUID
    event_id: uuid.UUID
    name: str
    code: str
    discount_type: DiscountType
    discount_value: int
    valid_from: datetime | None
    valid_until: datetime | None
    max_redemptions: int | None
    ticket_type_ids: list[uuid.UUID]
    is_active: bool
    link: str
    qr_svg_url: str
    qr_png_url: str
    stats: CampaignStats
    created_at: datetime


class PromoOut(BaseModel):
    """What an attendee sees for an applied code. The server recalculates it at checkout."""

    code: str
    discount_type: DiscountType
    discount_value: int
    ticket_type_ids: list[uuid.UUID]
    valid_until: datetime | None
