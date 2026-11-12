"""Organizer analytics (SRS 4.15) and event history (SRS 4.16).

Everything is computed from BiletFlow's own order, ticket, campaign and check-in rows with
read-only aggregate queries, so it never locks the rows that registration and check-in use."""

import uuid
from datetime import date, datetime, time, timedelta
from typing import Annotated
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Query
from pydantic import BaseModel
from sqlalchemy import func, select

from app.core.deps import DB, CurrentUser, OrganizerUser, Paging
from app.core.errors import unprocessable
from app.core.schemas import Page, paginate
from app.models import (
    ACTIVE_TICKET_STATUSES,
    AuditLog,
    Event,
    EventPhase,
    Order,
    OrderItem,
    OrderStatus,
    Payment,
    PaymentKind,
    PaymentStatus,
    PromoCampaign,
    Refund,
    Ticket,
    TicketStatus,
    TicketType,
)
from app.modules.campaigns.service import campaign_stats
from app.modules.events.service import get_managed_event

router = APIRouter(prefix="/organizer", tags=["organizer analytics and history"])


class SalesPoint(BaseModel):
    date: date
    orders: int
    tickets: int
    revenue: int


class TicketTypeSales(BaseModel):
    ticket_type_id: uuid.UUID
    name: str
    quantity: int
    sold: int
    checked_in: int
    revenue: int


class CampaignSales(BaseModel):
    campaign_id: uuid.UUID
    name: str
    code: str
    redemptions: int
    tickets_sold: int
    gross_revenue: int
    discount_amount: int
    net_revenue: int


class Attendance(BaseModel):
    checked_in: int
    absent: int
    check_in_percentage: float


class Revenue(BaseModel):
    """Sales of confirmed and later-refunded orders (SRS 4.6). All payments are simulated."""

    currency: str = "KZT"
    gross_sales: int
    discounts: int
    refunds: int
    net_revenue: int
    # Payment-processing charges, deducted from the payout (SRS 3.3).
    processing_fees: int
    estimated_payout: int
    simulated: bool = True


class EventAnalyticsOut(BaseModel):
    event_id: uuid.UUID
    capacity: int
    tickets_sold: int
    tickets_remaining: int
    percentage_sold: float
    revenue: Revenue
    sales_over_time: list[SalesPoint]
    by_ticket_type: list[TicketTypeSales]
    campaigns: list[CampaignSales]
    attendance: Attendance


def _range(event: Event, date_from: date | None, date_to: date | None):
    """Interpret dates in the event's time zone, like the organizer sees them."""
    for value in (date_from, date_to):
        if value is not None and not date(2000, 1, 1) <= value <= date(2100, 12, 31):
            raise unprocessable("invalid_date_range", "Dates must be between 2000 and 2100")
    tz = ZoneInfo(event.timezone)
    start = datetime.combine(date_from, time.min, tz) if date_from else None
    end = datetime.combine(date_to + timedelta(days=1), time.min, tz) if date_to else None
    return start, end


@router.get("/events/{event_id}/analytics", response_model=EventAnalyticsOut)
def event_analytics(
    event_id: uuid.UUID,
    user: CurrentUser,
    db: DB,
    date_from: date | None = None,
    date_to: date | None = None,
    ticket_type_id: uuid.UUID | None = None,
) -> EventAnalyticsOut:
    event = get_managed_event(db, event_id, user)
    start, end = _range(event, date_from, date_to)

    def tickets_filtered(stmt):
        stmt = stmt.where(Ticket.event_id == event.id)
        if ticket_type_id:
            stmt = stmt.where(Ticket.ticket_type_id == ticket_type_id)
        if start:
            stmt = stmt.where(Order.created_at >= start)
        if end:
            stmt = stmt.where(Order.created_at < end)
        return stmt

    ticket_types = list(db.scalars(select(TicketType).where(TicketType.event_id == event.id)))
    if ticket_type_id:
        ticket_types = [t for t in ticket_types if t.id == ticket_type_id]
    type_capacity = sum(t.quantity for t in ticket_types)
    capacity = (
        min(event.capacity, type_capacity)
        if event.capacity and not ticket_type_id
        else type_capacity
    )

    per_type = {
        type_id: (sold, checked_in, revenue)
        for type_id, sold, checked_in, revenue in db.execute(
            tickets_filtered(
                select(
                    Ticket.ticket_type_id,
                    func.count().filter(Ticket.status.in_(ACTIVE_TICKET_STATUSES)),
                    func.count().filter(Ticket.status == TicketStatus.CHECKED_IN),
                    func.coalesce(
                        func.sum(OrderItem.unit_price).filter(
                            Ticket.status.in_(ACTIVE_TICKET_STATUSES)
                        ),
                        0,
                    ),
                )
                .join(Order, Order.id == Ticket.order_id)
                .join(OrderItem, OrderItem.id == Ticket.order_item_id)
                .group_by(Ticket.ticket_type_id)
            )
        )
    }
    by_type = [
        TicketTypeSales(
            ticket_type_id=t.id,
            name=t.name,
            quantity=t.quantity,
            sold=per_type.get(t.id, (0, 0, 0))[0],
            checked_in=per_type.get(t.id, (0, 0, 0))[1],
            revenue=per_type.get(t.id, (0, 0, 0))[2],
        )
        for t in ticket_types
    ]
    sold = sum(t.sold for t in by_type)
    checked_in = sum(t.checked_in for t in by_type)

    order_filter = [
        Order.event_id == event.id,
        Order.status.in_((OrderStatus.CONFIRMED, OrderStatus.REFUNDED)),
    ]
    if start:
        order_filter.append(Order.created_at >= start)
    if end:
        order_filter.append(Order.created_at < end)
    if ticket_type_id:
        order_filter.append(
            Order.id.in_(select(Ticket.order_id).where(Ticket.ticket_type_id == ticket_type_id))
        )
    gross, discounts = db.execute(
        select(
            func.coalesce(func.sum(Order.subtotal), 0),
            func.coalesce(func.sum(Order.discount_total), 0),
        ).where(*order_filter)
    ).one()
    sold_orders = select(Order.id).where(*order_filter)
    refunds = db.scalar(
        select(func.coalesce(func.sum(Refund.amount), 0)).where(Refund.order_id.in_(sold_orders))
    )
    processing_fees = db.scalar(
        select(func.coalesce(func.sum(Payment.processing_fee), 0)).where(
            Payment.order_id.in_(sold_orders),
            Payment.kind == PaymentKind.ORDER,
            Payment.status == PaymentStatus.SUCCEEDED,
        )
    )
    net_revenue = gross - discounts - refunds

    day = func.date(func.timezone(event.timezone, Order.created_at))
    sales_over_time = [
        SalesPoint(date=d, orders=orders, tickets=tickets, revenue=revenue)
        for d, orders, tickets, revenue in db.execute(
            tickets_filtered(
                select(
                    day,
                    func.count(func.distinct(Order.id)),
                    func.count(Ticket.id),
                    func.coalesce(func.sum(OrderItem.unit_price), 0),
                )
                .join(Order, Order.id == Ticket.order_id)
                .join(OrderItem, OrderItem.id == Ticket.order_item_id)
                .where(Ticket.status.in_(ACTIVE_TICKET_STATUSES))
                .group_by(day)
                .order_by(day)
            )
        )
    ]

    campaigns = []
    for campaign in db.scalars(select(PromoCampaign).where(PromoCampaign.event_id == event.id)):
        stats = campaign_stats(db, campaign.id)
        campaigns.append(
            CampaignSales(
                campaign_id=campaign.id,
                name=campaign.name,
                code=campaign.code,
                redemptions=stats.redemptions,
                tickets_sold=stats.tickets_sold,
                gross_revenue=stats.gross_revenue,
                discount_amount=stats.discount_amount,
                net_revenue=stats.net_revenue,
            )
        )

    return EventAnalyticsOut(
        event_id=event.id,
        capacity=capacity,
        tickets_sold=sold,
        tickets_remaining=max(capacity - sold, 0),
        percentage_sold=round(sold * 100 / capacity, 1) if capacity else 0.0,
        revenue=Revenue(
            gross_sales=gross,
            discounts=discounts,
            refunds=refunds,
            net_revenue=net_revenue,
            processing_fees=processing_fees,
            estimated_payout=net_revenue - processing_fees,
        ),
        sales_over_time=sales_over_time,
        by_ticket_type=by_type,
        campaigns=campaigns,
        attendance=Attendance(
            checked_in=checked_in,
            absent=sold - checked_in,
            check_in_percentage=round(checked_in * 100 / sold, 1) if sold else 0.0,
        ),
    )


class DashboardEvent(BaseModel):
    id: uuid.UUID
    title: str
    starts_at: datetime
    phase: EventPhase
    tickets_sold: int
    checked_in: int


class DashboardOut(BaseModel):
    counts: dict[str, int]
    events: list[DashboardEvent]


@router.get("/dashboard", response_model=DashboardOut)
def dashboard(user: OrganizerUser, db: DB) -> DashboardOut:
    """Overview of the organizer's events grouped as Upcoming / Active / Completed / Cancelled."""
    events = list(
        db.scalars(select(Event).where(Event.organizer_id == user.id).order_by(Event.starts_at))
    )
    sold_counts = {
        event_id: (sold, checked_in)
        for event_id, sold, checked_in in db.execute(
            select(
                Ticket.event_id,
                func.count().filter(Ticket.status.in_(ACTIVE_TICKET_STATUSES)),
                func.count().filter(Ticket.status == TicketStatus.CHECKED_IN),
            )
            .where(Ticket.event_id.in_([e.id for e in events]))
            .group_by(Ticket.event_id)
        )
    }
    counts = {phase.value: 0 for phase in EventPhase}
    items = []
    for event in events:
        counts[event.phase.value] += 1
        sold, checked_in = sold_counts.get(event.id, (0, 0))
        items.append(
            DashboardEvent(
                id=event.id,
                title=event.title,
                starts_at=event.starts_at,
                phase=event.phase,
                tickets_sold=sold,
                checked_in=checked_in,
            )
        )
    return DashboardOut(counts=counts, events=items)


class HistoryEntryOut(BaseModel):
    id: uuid.UUID
    created_at: datetime
    action: str
    entity_type: str
    entity_id: uuid.UUID | None
    description: str
    actor_id: uuid.UUID | None
    actor_name: str | None


@router.get("/events/{event_id}/history", response_model=Page[HistoryEntryOut])
def event_history(
    event_id: uuid.UUID,
    user: CurrentUser,
    db: DB,
    paging: Paging,
    date_from: date | None = None,
    date_to: date | None = None,
    action: Annotated[list[str] | None, Query()] = None,
) -> Page[HistoryEntryOut]:
    """Chronological, read-only activity timeline. There is no edit or delete endpoint."""
    event = get_managed_event(db, event_id, user)
    start, end = _range(event, date_from, date_to)
    stmt = select(AuditLog).where(AuditLog.event_id == event.id)
    if start:
        stmt = stmt.where(AuditLog.created_at >= start)
    if end:
        stmt = stmt.where(AuditLog.created_at < end)
    if action:
        stmt = stmt.where(AuditLog.action.in_(action))
    stmt = stmt.order_by(AuditLog.created_at.desc(), AuditLog.id)
    entries, total = paginate(db, stmt, paging.limit, paging.offset)
    return Page(
        items=[
            HistoryEntryOut(
                id=e.id,
                created_at=e.created_at,
                action=e.action,
                entity_type=e.entity_type,
                entity_id=e.entity_id,
                description=e.description,
                actor_id=e.actor_id,
                actor_name=e.actor.full_name if e.actor else None,
            )
            for e in entries
        ],
        total=total,
        limit=paging.limit,
        offset=paging.offset,
    )
