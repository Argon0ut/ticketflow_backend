"""Platform administration (SRS 4.12). Every route requires the platform_admin role."""

import uuid
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Response
from pydantic import BaseModel, Field
from sqlalchemy import String, cast, func, or_, select

from app.core import audit
from app.core.csv_export import csv_response
from app.core.db import utcnow
from app.core.deps import DB, AdminUser, Paging
from app.core.errors import conflict, not_found
from app.core.schemas import Page, paginate
from app.models import (
    ACTIVE_TICKET_STATUSES,
    CaseStatus,
    Event,
    EventReport,
    EventStatus,
    Order,
    OrderStatus,
    PaidSalesActivation,
    Payment,
    PaymentStatus,
    PromoCampaign,
    Refund,
    ReportStatus,
    Role,
    SupportCase,
    Ticket,
    User,
    order_status_is,
)
from app.modules.auth.schemas import UserOut
from app.modules.auth.service import revoke_all_sessions, user_out
from app.modules.campaigns.schemas import CampaignStats
from app.modules.campaigns.service import campaign_stats
from app.modules.events.schemas import EventSummaryOut, ReportOut
from app.modules.events.service import event_url
from app.modules.notifications.service import notify
from app.modules.orders.schemas import OrderOut
from app.modules.orders.service import order_out

router = APIRouter(prefix="/admin", tags=["platform admin"])


class SuspendIn(BaseModel):
    reason: str = Field(min_length=3, max_length=2000)


class AdminUserOut(UserOut):
    is_suspended: bool
    suspended_reason: str | None


class RolesIn(BaseModel):
    roles: list[Literal["attendee", "organizer", "platform_admin"]]


class AdminEventOut(EventSummaryOut):
    organizer_id: uuid.UUID
    organizer_email: str
    is_suspended: bool
    suspended_reason: str | None
    registered: int
    open_reports: int


class ReportUpdate(BaseModel):
    status: ReportStatus


class AdminReportOut(ReportOut):
    event_title: str
    reporter_email: str


class AdminCampaignOut(BaseModel):
    id: uuid.UUID
    event_id: uuid.UUID
    event_title: str
    name: str
    code: str
    is_active: bool
    max_redemptions: int | None
    stats: CampaignStats
    created_at: datetime


class OverviewOut(BaseModel):
    users: int
    organizers: int
    suspended_users: int
    events_published: int
    events_suspended: int
    orders_confirmed: int
    tickets_issued: int
    open_reports: int
    escalated_cases: int
    paid_sales_active: int
    payments_failed: int
    refunds: int


def _admin_user(db: DB, user: User) -> AdminUserOut:
    return AdminUserOut(
        **user_out(db, user).model_dump(),
        is_suspended=user.is_suspended,
        suspended_reason=user.suspended_reason,
    )


def _admin_event(db: DB, event: Event) -> AdminEventOut:
    registered = db.scalar(
        select(func.count()).where(
            Ticket.event_id == event.id, Ticket.status.in_(ACTIVE_TICKET_STATUSES)
        )
    )
    open_reports = db.scalar(
        select(func.count()).where(
            EventReport.event_id == event.id, EventReport.status == ReportStatus.OPEN
        )
    )
    return AdminEventOut(
        **EventSummaryOut.model_validate(event).model_dump(),
        organizer_id=event.organizer_id,
        organizer_email=event.organizer.email,
        is_suspended=event.is_suspended,
        suspended_reason=event.suspended_reason,
        registered=registered or 0,
        open_reports=open_reports or 0,
    )


def _count(db: DB, *conditions) -> int:
    return db.scalar(select(func.count()).where(*conditions)) or 0


@router.get("/overview", response_model=OverviewOut)
def overview(_: AdminUser, db: DB) -> OverviewOut:
    return OverviewOut(
        users=db.scalar(select(func.count()).select_from(User)) or 0,
        organizers=_count(db, User.roles.any(Role.ORGANIZER.value)),
        suspended_users=_count(db, User.is_suspended.is_(True)),
        events_published=_count(db, Event.status == EventStatus.PUBLISHED),
        events_suspended=_count(db, Event.is_suspended.is_(True)),
        orders_confirmed=_count(db, Order.status == OrderStatus.CONFIRMED),
        tickets_issued=_count(db, Ticket.status.in_(ACTIVE_TICKET_STATUSES)),
        open_reports=_count(db, EventReport.status == ReportStatus.OPEN),
        escalated_cases=_count(
            db, SupportCase.escalated.is_(True), SupportCase.status != CaseStatus.RESOLVED
        ),
        paid_sales_active=_count(
            db,
            PaidSalesActivation.activated_at.is_not(None),
            PaidSalesActivation.suspended_at.is_(None),
        ),
        payments_failed=_count(db, Payment.status == PaymentStatus.FAILED),
        refunds=db.scalar(select(func.count()).select_from(Refund)) or 0,
    )


# ---------------------------------------------------------------- users


@router.get("/users", response_model=Page[AdminUserOut])
def list_users(
    _: AdminUser, db: DB, paging: Paging, q: str | None = None, suspended: bool | None = None
) -> Page[AdminUserOut]:
    stmt = select(User)
    if q:
        pattern = f"%{q.strip()}%"
        stmt = stmt.where(or_(User.email.ilike(pattern), User.full_name.ilike(pattern)))
    if suspended is not None:
        stmt = stmt.where(User.is_suspended.is_(suspended))
    users, total = paginate(db, stmt.order_by(User.created_at.desc()), paging.limit, paging.offset)
    return Page(
        items=[_admin_user(db, u) for u in users],
        total=total,
        limit=paging.limit,
        offset=paging.offset,
    )


def _get_user(db: DB, user_id: uuid.UUID) -> User:
    user = db.get(User, user_id)
    if user is None:
        raise not_found("User")
    return user


@router.get("/users/{user_id}", response_model=AdminUserOut)
def get_user(user_id: uuid.UUID, _: AdminUser, db: DB) -> AdminUserOut:
    return _admin_user(db, _get_user(db, user_id))


@router.post("/users/{user_id}/suspend", response_model=AdminUserOut)
def suspend_user(user_id: uuid.UUID, data: SuspendIn, admin: AdminUser, db: DB) -> AdminUserOut:
    user = _get_user(db, user_id)
    if user.id == admin.id:
        raise conflict("cannot_suspend_self", "You cannot suspend your own account")
    user.is_suspended = True
    user.suspended_reason = data.reason
    revoke_all_sessions(db, user)
    audit.record(
        db,
        action="user_suspended",
        description=f"User {user.email} suspended: {data.reason}",
        actor=admin,
        entity_type="user",
        entity_id=user.id,
    )
    db.commit()
    return _admin_user(db, user)


@router.post("/users/{user_id}/unsuspend", response_model=AdminUserOut)
def unsuspend_user(user_id: uuid.UUID, admin: AdminUser, db: DB) -> AdminUserOut:
    user = _get_user(db, user_id)
    user.is_suspended = False
    user.suspended_reason = None
    audit.record(
        db,
        action="user_unsuspended",
        description=f"User {user.email} reinstated",
        actor=admin,
        entity_type="user",
        entity_id=user.id,
    )
    db.commit()
    return _admin_user(db, user)


@router.put("/users/{user_id}/roles", response_model=AdminUserOut)
def set_roles(user_id: uuid.UUID, data: RolesIn, admin: AdminUser, db: DB) -> AdminUserOut:
    user = _get_user(db, user_id)
    roles = sorted(set(data.roles) | {Role.ATTENDEE.value})
    if user.id == admin.id and Role.PLATFORM_ADMIN.value not in roles:
        raise conflict("cannot_demote_self", "You cannot remove your own admin role")
    user.roles = roles
    audit.record(
        db,
        action="user_roles_changed",
        description=f"Roles of {user.email} set to {', '.join(roles)}",
        actor=admin,
        entity_type="user",
        entity_id=user.id,
    )
    db.commit()
    return _admin_user(db, user)


# ---------------------------------------------------------------- events and moderation


@router.get("/events", response_model=Page[AdminEventOut])
def list_events(
    _: AdminUser,
    db: DB,
    paging: Paging,
    q: str | None = None,
    suspended: bool | None = None,
    event_status: EventStatus | None = None,
    reported: bool = False,
) -> Page[AdminEventOut]:
    stmt = select(Event).join(User, User.id == Event.organizer_id)
    if q:
        pattern = f"%{q.strip()}%"
        stmt = stmt.where(
            or_(
                Event.title.ilike(pattern),
                User.email.ilike(pattern),
                Event.venue_city.ilike(pattern),
            )
        )
    if suspended is not None:
        stmt = stmt.where(Event.is_suspended.is_(suspended))
    if event_status:
        stmt = stmt.where(Event.status == event_status)
    if reported:
        stmt = stmt.where(
            Event.id.in_(
                select(EventReport.event_id).where(EventReport.status == ReportStatus.OPEN)
            )
        )
    events, total = paginate(
        db, stmt.order_by(Event.created_at.desc()), paging.limit, paging.offset
    )
    return Page(
        items=[_admin_event(db, e) for e in events],
        total=total,
        limit=paging.limit,
        offset=paging.offset,
    )


def _get_event(db: DB, event_id: uuid.UUID) -> Event:
    event = db.get(Event, event_id)
    if event is None:
        raise not_found("Event")
    return event


@router.post("/events/{event_id}/suspend", response_model=AdminEventOut)
def suspend_event(event_id: uuid.UUID, data: SuspendIn, admin: AdminUser, db: DB) -> AdminEventOut:
    """Hide the event and stop further registrations (SRS 11: stop further sales)."""
    event = _get_event(db, event_id)
    db.refresh(event, with_for_update={"key_share": True})
    event.is_suspended = True
    event.suspended_reason = data.reason
    audit.record(
        db,
        action="event_suspended",
        description=f"Event suspended by platform admin: {data.reason}",
        actor=admin,
        event_id=event.id,
        entity_type="event",
        entity_id=event.id,
    )
    notify(
        db,
        event.organizer,
        "event_suspended",
        event=event.title,
        reason=data.reason,
        link=event_url(event),
        data={"event_id": str(event.id)},
    )
    db.commit()
    return _admin_event(db, event)


@router.post("/events/{event_id}/unsuspend", response_model=AdminEventOut)
def unsuspend_event(event_id: uuid.UUID, admin: AdminUser, db: DB) -> AdminEventOut:
    event = _get_event(db, event_id)
    event.is_suspended = False
    event.suspended_reason = None
    audit.record(
        db,
        action="event_unsuspended",
        description="Event reinstated by platform admin",
        actor=admin,
        event_id=event.id,
        entity_type="event",
        entity_id=event.id,
    )
    db.commit()
    return _admin_event(db, event)


@router.get("/reports", response_model=Page[AdminReportOut])
def list_reports(
    _: AdminUser, db: DB, paging: Paging, report_status: ReportStatus | None = ReportStatus.OPEN
) -> Page[AdminReportOut]:
    stmt = select(EventReport)
    if report_status:
        stmt = stmt.where(EventReport.status == report_status)
    reports, total = paginate(
        db, stmt.order_by(EventReport.created_at.desc()), paging.limit, paging.offset
    )
    return Page(
        items=[
            AdminReportOut(
                **ReportOut.model_validate(r).model_dump(),
                event_title=r.event.title,
                reporter_email=r.reporter.email,
            )
            for r in reports
        ],
        total=total,
        limit=paging.limit,
        offset=paging.offset,
    )


@router.patch("/reports/{report_id}", response_model=AdminReportOut)
def review_report(
    report_id: uuid.UUID, data: ReportUpdate, admin: AdminUser, db: DB
) -> AdminReportOut:
    report = db.get(EventReport, report_id)
    if report is None:
        raise not_found("Report")
    report.status = data.status
    report.reviewed_by_id = admin.id
    report.reviewed_at = utcnow()
    db.commit()
    return AdminReportOut(
        **ReportOut.model_validate(report).model_dump(),
        event_title=report.event.title,
        reporter_email=report.reporter.email,
    )


# ---------------------------------------------------------------- orders and promo activity


@router.get("/orders", response_model=Page[OrderOut])
def list_orders(
    _: AdminUser,
    db: DB,
    paging: Paging,
    q: str | None = None,
    order_status: OrderStatus | None = None,
) -> Page[OrderOut]:
    stmt = (
        select(Order).join(User, User.id == Order.user_id).join(Event, Event.id == Order.event_id)
    )
    if q:
        term = q.strip()
        pattern = f"%{term}%"
        stmt = stmt.where(
            or_(
                User.email.ilike(pattern),
                User.full_name.ilike(pattern),
                Event.title.ilike(pattern),
                cast(Order.id, String).ilike(f"{term}%"),
            )
        )
    if order_status:
        stmt = stmt.where(order_status_is(order_status, utcnow()))
    orders, total = paginate(
        db, stmt.order_by(Order.created_at.desc()), paging.limit, paging.offset
    )
    return Page(
        items=[order_out(db, o) for o in orders],
        total=total,
        limit=paging.limit,
        offset=paging.offset,
    )


@router.get("/campaigns", response_model=Page[AdminCampaignOut])
def list_campaigns(
    _: AdminUser, db: DB, paging: Paging, q: str | None = None
) -> Page[AdminCampaignOut]:
    stmt = select(PromoCampaign).join(Event, Event.id == PromoCampaign.event_id)
    if q:
        pattern = f"%{q.strip()}%"
        stmt = stmt.where(
            or_(
                PromoCampaign.code.ilike(pattern),
                PromoCampaign.name.ilike(pattern),
                Event.title.ilike(pattern),
            )
        )
    campaigns, total = paginate(
        db, stmt.order_by(PromoCampaign.created_at.desc()), paging.limit, paging.offset
    )
    return Page(
        items=[
            AdminCampaignOut(
                id=c.id,
                event_id=c.event_id,
                event_title=c.event.title,
                name=c.name,
                code=c.code,
                is_active=c.is_active,
                max_redemptions=c.max_redemptions,
                stats=campaign_stats(db, c.id),
                created_at=c.created_at,
            )
            for c in campaigns
        ],
        total=total,
        limit=paging.limit,
        offset=paging.offset,
    )


# ---------------------------------------------------------------- CSV reports


@router.get("/exports/events.csv")
def export_events(_: AdminUser, db: DB) -> Response:
    registered = (
        select(Ticket.event_id, func.count().label("n"))
        .where(Ticket.status.in_(ACTIVE_TICKET_STATUSES))
        .group_by(Ticket.event_id)
        .subquery()
    )
    rows = db.execute(
        select(Event, User.email, func.coalesce(registered.c.n, 0))
        .join(User, User.id == Event.organizer_id)
        .outerjoin(registered, registered.c.event_id == Event.id)
        .order_by(Event.starts_at)
    )
    return csv_response(
        "events.csv",
        [
            "event_id",
            "title",
            "organizer_email",
            "status",
            "suspended",
            "city",
            "starts_at",
            "registered",
        ],
        (
            [
                e.id,
                e.title,
                email,
                e.status,
                e.is_suspended,
                e.venue_city,
                e.starts_at.isoformat(),
                n,
            ]
            for e, email, n in rows
        ),
    )


@router.get("/exports/orders.csv")
def export_orders(_: AdminUser, db: DB) -> Response:
    rows = db.execute(
        select(Order, User.email, Event.title)
        .join(User, User.id == Order.user_id)
        .join(Event, Event.id == Order.event_id)
        .order_by(Order.created_at)
    )
    return csv_response(
        "orders.csv",
        [
            "order_id",
            "created_at",
            "buyer_email",
            "event",
            "status",
            "subtotal",
            "discount",
            "total",
            "currency",
        ],
        (
            [
                o.id,
                o.created_at.isoformat(),
                email,
                title,
                o.status,
                o.subtotal,
                o.discount_total,
                o.total,
                o.currency,
            ]
            for o, email, title in rows
        ),
    )
