import time
import uuid
from typing import Annotated

from fastapi import APIRouter, Body, Depends
from sqlalchemy import String, cast, or_, select

from app.core.deps import DB, CurrentUser
from app.models import Event, StaffAssignment, Ticket, User
from app.modules.orders.schemas import TicketOut
from app.modules.orders.service import ticket_out
from app.modules.staff import service
from app.modules.staff.schemas import (
    CheckInIn,
    EventStatsOut,
    ScanIn,
    ScanMeta,
    ScanOutcome,
    ScanResultOut,
    StaffEventOut,
)

router = APIRouter(prefix="/staff", tags=["staff (event admin app)"])


def staff_user(user: CurrentUser, db: DB) -> User:
    service.require_staff_role(db, user)
    return user


StaffUser = Annotated[User, Depends(staff_user)]


def _event_out(event: Event, assignment: StaffAssignment) -> StaffEventOut:
    return StaffEventOut(
        id=event.id,
        title=event.title,
        starts_at=event.starts_at,
        ends_at=event.ends_at,
        timezone=event.timezone,
        venue_name=event.venue_name,
        venue_address=event.venue_address,
        venue_city=event.venue_city,
        cover_image_url=event.cover_image_url,
        status=event.status,
        phase=event.phase,
        can_undo_check_in=assignment.can_undo_check_in,
    )


def _scan_result(
    db: DB,
    event: Event,
    started: float,
    outcome: tuple[ScanOutcome, Ticket | None, object],
) -> ScanResultOut:
    result, ticket, previous = outcome
    return ScanResultOut(
        result=result,
        message=service.MESSAGES[result],
        ticket=ticket_out(ticket) if ticket else None,
        previous_check_in=service.record_out(previous) if previous else None,
        stats=service.event_stats(db, event.id),
        meta=ScanMeta(duration_ms=round((time.perf_counter() - started) * 1000)),
    )


@router.get("/events", response_model=list[StaffEventOut])
def list_events(user: StaffUser, db: DB) -> list[StaffEventOut]:
    rows = db.execute(
        select(Event, StaffAssignment)
        .join(StaffAssignment, StaffAssignment.event_id == Event.id)
        .where(StaffAssignment.user_id == user.id)
        .order_by(Event.starts_at, Event.id)
    )
    return [_event_out(event, assignment) for event, assignment in rows]


@router.get("/events/{event_id}", response_model=StaffEventOut)
def get_event(event_id: uuid.UUID, user: StaffUser, db: DB) -> StaffEventOut:
    return _event_out(*service.get_assignment(db, user, event_id))


@router.get("/events/{event_id}/stats", response_model=EventStatsOut)
def get_stats(event_id: uuid.UUID, user: StaffUser, db: DB) -> EventStatsOut:
    event, _ = service.get_assignment(db, user, event_id)
    return service.event_stats(db, event.id)


@router.post("/events/{event_id}/scan", response_model=ScanResultOut)
def scan(event_id: uuid.UUID, data: ScanIn, user: StaffUser, db: DB) -> ScanResultOut:
    started = time.perf_counter()
    event, _ = service.get_assignment(db, user, event_id)
    outcome = service.scan(db, event, user, data.qr_payload, data.gate)
    return _scan_result(db, event, started, outcome)


@router.get("/events/{event_id}/attendees", response_model=list[TicketOut])
def search_attendees(event_id: uuid.UUID, user: StaffUser, db: DB, q: str = "") -> list[TicketOut]:
    """Match name, email or ticket ID; at most 50 results."""
    event, _ = service.get_assignment(db, user, event_id)
    stmt = select(Ticket).where(Ticket.event_id == event.id)
    term = q.strip()
    if term:
        pattern = f"%{term}%"
        stmt = stmt.where(
            or_(
                Ticket.attendee_name.ilike(pattern),
                Ticket.attendee_email.ilike(pattern),
                cast(Ticket.id, String).ilike(f"{term}%"),
            )
        )
    tickets = db.scalars(stmt.order_by(Ticket.attendee_name, Ticket.id).limit(50))
    return [ticket_out(t) for t in tickets]


@router.get("/events/{event_id}/tickets/{ticket_id}", response_model=TicketOut)
def get_ticket(event_id: uuid.UUID, ticket_id: uuid.UUID, user: StaffUser, db: DB) -> TicketOut:
    event, _ = service.get_assignment(db, user, event_id)
    return ticket_out(service.get_event_ticket(db, event, ticket_id))


@router.post("/events/{event_id}/tickets/{ticket_id}/check-in", response_model=ScanResultOut)
def check_in(
    event_id: uuid.UUID,
    ticket_id: uuid.UUID,
    user: StaffUser,
    db: DB,
    data: Annotated[CheckInIn | None, Body()] = None,
) -> ScanResultOut:
    started = time.perf_counter()
    event, _ = service.get_assignment(db, user, event_id)
    outcome = service.manual_check_in(db, event, user, ticket_id, data.gate if data else None)
    return _scan_result(db, event, started, outcome)


@router.post("/events/{event_id}/tickets/{ticket_id}/undo-check-in", response_model=TicketOut)
def undo_check_in(event_id: uuid.UUID, ticket_id: uuid.UUID, user: StaffUser, db: DB) -> TicketOut:
    event, assignment = service.get_assignment(db, user, event_id)
    return ticket_out(service.undo_check_in(db, event, user, assignment, ticket_id))
