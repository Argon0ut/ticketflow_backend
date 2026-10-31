import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import ARRAY, Boolean, ForeignKey, Integer, String, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base, IdMixin, TimestampMixin, str_enum
from app.models.event import Event


class DiscountType(StrEnum):
    PERCENT = "percent"
    FIXED = "fixed"


class PromoCampaign(IdMixin, TimestampMixin, Base):
    """A promotional campaign with one promo code and one Campaign QR token (SRS 4.14)."""

    __tablename__ = "promo_campaigns"

    event_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("events.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(200))
    code: Mapped[str] = mapped_column(String(32), unique=True)
    # Opaque token in the Campaign QR link; never carries a price or discount.
    token: Mapped[str] = mapped_column(String(64), unique=True)
    discount_type: Mapped[DiscountType] = mapped_column(str_enum(DiscountType))
    # Percent (1-100) or whole tenge depending on discount_type.
    discount_value: Mapped[int] = mapped_column(Integer)
    valid_from: Mapped[datetime | None]
    valid_until: Mapped[datetime | None]
    max_redemptions: Mapped[int | None] = mapped_column(Integer)
    # Empty means every ticket type of the event.
    ticket_type_ids: Mapped[list[uuid.UUID]] = mapped_column(ARRAY(Uuid), default=list)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_by_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))

    event: Mapped[Event] = relationship()


class PromoRedemption(IdMixin, Base):
    __tablename__ = "promo_redemptions"

    campaign_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("promo_campaigns.id", ondelete="CASCADE"), index=True
    )
    order_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("orders.id", ondelete="CASCADE"), unique=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    discount_amount: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
