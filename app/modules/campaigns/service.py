import secrets
import uuid
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core import audit
from app.core.config import settings
from app.core.db import utcnow
from app.core.errors import conflict, not_found, unprocessable
from app.core.security import random_token
from app.models import (
    ACTIVE_TICKET_STATUSES,
    DiscountType,
    Event,
    Order,
    OrderStatus,
    PromoCampaign,
    PromoRedemption,
    Ticket,
    TicketType,
    User,
    order_holds_inventory,
)
from app.modules.campaigns.schemas import (
    CampaignIn,
    CampaignOut,
    CampaignStats,
    CampaignUpdate,
    PromoOut,
)

CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def campaign_link(campaign: PromoCampaign) -> str:
    """HTTPS event link with an opaque token. Never contains the discount itself."""
    return f"{settings.web_base_url}/events/{campaign.event_id}?c={campaign.token}"


def _generate_code(db: Session) -> str:
    while True:
        code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(8))
        if db.scalar(select(func.count()).where(PromoCampaign.code == code)) == 0:
            return code


def active_redemptions(db: Session, campaign_id: uuid.UUID) -> int:
    """Redemptions of orders that hold tickets, including checkouts awaiting payment.

    Cancelling, refunding or abandoning an order frees its redemption."""
    return (
        db.scalar(
            select(func.count())
            .select_from(PromoRedemption)
            .join(Order, Order.id == PromoRedemption.order_id)
            .where(PromoRedemption.campaign_id == campaign_id, order_holds_inventory(utcnow()))
        )
        or 0
    )


def campaign_stats(db: Session, campaign_id: uuid.UUID) -> CampaignStats:
    orders, gross, discount, net = db.execute(
        select(
            func.count(Order.id),
            func.coalesce(func.sum(Order.subtotal), 0),
            func.coalesce(func.sum(Order.discount_total), 0),
            func.coalesce(func.sum(Order.total), 0),
        ).where(Order.campaign_id == campaign_id, Order.status == OrderStatus.CONFIRMED)
    ).one()
    tickets = db.scalar(
        select(func.count())
        .select_from(Ticket)
        .join(Order, Order.id == Ticket.order_id)
        .where(Order.campaign_id == campaign_id, Ticket.status.in_(ACTIVE_TICKET_STATUSES))
    )
    return CampaignStats(
        redemptions=orders,
        orders=orders,
        tickets_sold=tickets or 0,
        gross_revenue=gross,
        discount_amount=discount,
        net_revenue=net,
    )


def campaign_out(db: Session, campaign: PromoCampaign) -> CampaignOut:
    base = (
        f"{settings.api_base_url}/api/v1/organizer/events/{campaign.event_id}"
        f"/campaigns/{campaign.id}"
    )
    return CampaignOut(
        id=campaign.id,
        event_id=campaign.event_id,
        name=campaign.name,
        code=campaign.code,
        discount_type=campaign.discount_type,
        discount_value=campaign.discount_value,
        valid_from=campaign.valid_from,
        valid_until=campaign.valid_until,
        max_redemptions=campaign.max_redemptions,
        ticket_type_ids=campaign.ticket_type_ids,
        is_active=campaign.is_active,
        link=campaign_link(campaign),
        qr_svg_url=f"{base}/qr.svg",
        qr_png_url=f"{base}/qr.png",
        stats=campaign_stats(db, campaign.id),
        created_at=campaign.created_at,
    )


def promo_out(campaign: PromoCampaign) -> PromoOut:
    return PromoOut(
        code=campaign.code,
        discount_type=campaign.discount_type,
        discount_value=campaign.discount_value,
        ticket_type_ids=campaign.ticket_type_ids,
        valid_until=campaign.valid_until,
    )


def _check_ticket_types(db: Session, event: Event, ids: list[uuid.UUID]) -> None:
    if not ids:
        return
    found = db.scalar(
        select(func.count()).where(TicketType.id.in_(ids), TicketType.event_id == event.id)
    )
    if found != len(set(ids)):
        raise unprocessable("invalid_ticket_types", "Ticket types must belong to this event")


def get_campaign(db: Session, event: Event, campaign_id: uuid.UUID) -> PromoCampaign:
    campaign = db.get(PromoCampaign, campaign_id)
    if campaign is None or campaign.event_id != event.id:
        raise not_found("Campaign")
    return campaign


def create_campaign(db: Session, event: Event, user: User, data: CampaignIn) -> PromoCampaign:
    _check_ticket_types(db, event, data.ticket_type_ids)
    code = data.code.upper() if data.code else _generate_code(db)
    if db.scalar(select(func.count()).where(PromoCampaign.code == code)):
        raise conflict("code_taken", "This promo code is already in use")
    campaign = PromoCampaign(
        event_id=event.id,
        created_by_id=user.id,
        token=random_token(16),
        **data.model_dump(exclude={"code", "ticket_type_ids"}),
        code=code,
        ticket_type_ids=list(dict.fromkeys(data.ticket_type_ids)),
    )
    db.add(campaign)
    db.flush()
    audit.record(
        db,
        action="promo_created",
        description=f"Promo campaign “{campaign.name}” created with code {code}",
        actor=user,
        event_id=event.id,
        entity_type="promo_campaign",
        entity_id=campaign.id,
    )
    db.commit()
    return campaign


def update_campaign(
    db: Session, event: Event, campaign: PromoCampaign, user: User, data: CampaignUpdate
) -> PromoCampaign:
    values = data.model_dump(exclude_unset=True)
    if values.get("ticket_type_ids") is not None:
        _check_ticket_types(db, event, values["ticket_type_ids"])
    nullable = ("valid_from", "valid_until", "max_redemptions")
    for field, value in values.items():
        if value is None and field not in nullable:
            continue
        setattr(campaign, field, value)
    if campaign.valid_from and campaign.valid_until and campaign.valid_until <= campaign.valid_from:
        raise unprocessable("invalid_schedule", "valid_until must be after valid_from")
    if campaign.max_redemptions is not None:
        if campaign.max_redemptions < active_redemptions(db, campaign.id):
            raise conflict("limit_below_redemptions", "Limit is below existing redemptions")

    if values.get("is_active") is False:
        action, description = "promo_disabled", f"Promo code {campaign.code} disabled"
    elif values.get("is_active") is True:
        action, description = "promo_enabled", f"Promo code {campaign.code} enabled"
    else:
        action = "promo_updated"
        description = f"Promo campaign “{campaign.name}” changed: {', '.join(sorted(values))}"
    audit.record(
        db,
        action=action,
        description=description,
        actor=user,
        event_id=event.id,
        entity_type="promo_campaign",
        entity_id=campaign.id,
    )
    db.commit()
    return campaign


# ---------------------------------------------------------------- redemption


def find_campaign(
    db: Session,
    event_id: uuid.UUID,
    *,
    code: str | None = None,
    token: str | None = None,
    lock: bool = False,
) -> PromoCampaign:
    stmt = select(PromoCampaign).where(PromoCampaign.event_id == event_id)
    if token:
        stmt = stmt.where(PromoCampaign.token == token)
    elif code:
        stmt = stmt.where(PromoCampaign.code == code.strip().upper())
    else:
        raise unprocessable("promo_invalid", "Promo code is missing")
    if lock:
        stmt = stmt.with_for_update(key_share=True)
    campaign = db.scalar(stmt)
    if campaign is None:
        raise unprocessable("promo_invalid", "This promo code does not exist for this event")
    return campaign


def ensure_usable(db: Session, campaign: PromoCampaign, now: datetime | None = None) -> None:
    now = now or utcnow()
    if not campaign.is_active:
        raise unprocessable("promo_disabled", "This promo code has been disabled")
    if campaign.valid_from and campaign.valid_from > now:
        raise unprocessable("promo_not_started", "This promo code is not active yet")
    if campaign.valid_until and campaign.valid_until <= now:
        raise unprocessable("promo_expired", "This promo code has expired")
    if campaign.max_redemptions is not None:
        if active_redemptions(db, campaign.id) >= campaign.max_redemptions:
            raise unprocessable("promo_exhausted", "This promo code has been fully redeemed")


def discount_for(campaign: PromoCampaign, lines: list[tuple[uuid.UUID, int]]) -> int:
    """Server-side discount for (ticket_type_id, line_total) lines; rejects inapplicable codes."""
    applicable_ids = set(campaign.ticket_type_ids)
    applicable = [
        total for type_id, total in lines if not applicable_ids or type_id in applicable_ids
    ]
    if not applicable:
        raise unprocessable(
            "promo_not_applicable", "This promo code does not apply to the selected tickets"
        )
    base = sum(applicable)
    if campaign.discount_type == DiscountType.PERCENT:
        return base * campaign.discount_value // 100
    return min(campaign.discount_value, base)
