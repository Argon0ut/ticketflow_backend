import uuid

from fastapi import APIRouter, Response
from sqlalchemy import select

from app.core.deps import DB, CurrentUser, OptionalUser
from app.models import PromoCampaign
from app.modules.campaigns import service
from app.modules.campaigns.schemas import CampaignIn, CampaignOut, CampaignUpdate, PromoOut
from app.modules.events.service import get_managed_event, get_visible_event
from app.modules.tickets.rendering import CAMPAIGN_QR_COLOR, qr_png, qr_svg

router = APIRouter(prefix="/organizer/events/{event_id}/campaigns", tags=["promo campaigns"])
public_router = APIRouter(prefix="/events/{event_id}/promo", tags=["promo campaigns"])


@router.get("", response_model=list[CampaignOut])
def list_campaigns(event_id: uuid.UUID, user: CurrentUser, db: DB) -> list[CampaignOut]:
    event = get_managed_event(db, event_id, user)
    campaigns = db.scalars(
        select(PromoCampaign)
        .where(PromoCampaign.event_id == event.id)
        .order_by(PromoCampaign.created_at)
    )
    return [service.campaign_out(db, c) for c in campaigns]


@router.post("", response_model=CampaignOut, status_code=201)
def create_campaign(
    event_id: uuid.UUID, data: CampaignIn, user: CurrentUser, db: DB
) -> CampaignOut:
    event = get_managed_event(db, event_id, user)
    return service.campaign_out(db, service.create_campaign(db, event, user, data))


@router.get("/{campaign_id}", response_model=CampaignOut)
def get_campaign(
    event_id: uuid.UUID, campaign_id: uuid.UUID, user: CurrentUser, db: DB
) -> CampaignOut:
    event = get_managed_event(db, event_id, user)
    return service.campaign_out(db, service.get_campaign(db, event, campaign_id))


@router.patch("/{campaign_id}", response_model=CampaignOut)
def update_campaign(
    event_id: uuid.UUID, campaign_id: uuid.UUID, data: CampaignUpdate, user: CurrentUser, db: DB
) -> CampaignOut:
    event = get_managed_event(db, event_id, user)
    campaign = service.get_campaign(db, event, campaign_id)
    # Lock so a new limit is checked against redemptions that cannot change meanwhile.
    db.refresh(campaign, with_for_update={"key_share": True})
    return service.campaign_out(db, service.update_campaign(db, event, campaign, user, data))


@router.get("/{campaign_id}/qr.svg")
def campaign_qr_svg(
    event_id: uuid.UUID, campaign_id: uuid.UUID, user: CurrentUser, db: DB
) -> Response:
    campaign = service.get_campaign(db, get_managed_event(db, event_id, user), campaign_id)
    return Response(
        qr_svg(service.campaign_link(campaign), dark=CAMPAIGN_QR_COLOR), media_type="image/svg+xml"
    )


@router.get("/{campaign_id}/qr.png")
def campaign_qr_png(
    event_id: uuid.UUID, campaign_id: uuid.UUID, user: CurrentUser, db: DB
) -> Response:
    campaign = service.get_campaign(db, get_managed_event(db, event_id, user), campaign_id)
    return Response(
        qr_png(service.campaign_link(campaign), dark=CAMPAIGN_QR_COLOR),
        media_type="image/png",
        headers={"Content-Disposition": f'attachment; filename="campaign-{campaign.code}.png"'},
    )


@public_router.get("", response_model=PromoOut)
def check_promo(
    event_id: uuid.UUID,
    db: DB,
    user: OptionalUser,
    code: str | None = None,
    c: str | None = None,
    key: str | None = None,
) -> PromoOut:
    """Validate a typed promo code or a Campaign QR token (`c`) before checkout."""
    event = get_visible_event(db, event_id, user, key)
    campaign = service.find_campaign(db, event.id, code=code, token=c)
    service.ensure_usable(db, campaign)
    return service.promo_out(campaign)
