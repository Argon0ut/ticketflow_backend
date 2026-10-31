"""Ticket verification and check-in for the Event Admin app (SRS 4.8, staff API contract)."""

import uuid
from urllib.parse import parse_qs, urlsplit

from sqlalchemy import exists, func, select, update
from sqlalchemy.orm import Session

from app.core import audit
from app.core.db import utcnow
from app.core.errors import AppError, conflict, forbidden, not_found
from app.core.security import parse_ticket_qr_payload
from app.models import (
    ACTIVE_TICKET_STATUSES,
    CheckInAction,
    CheckInRecord,
    Event,
    Role,
    StaffAssignment,
    Ticket,
    TicketStatus,
    User,
)
from app.modules.staff.schemas import CheckInRecordOut, EventStatsOut, ScanOutcome

MESSAGES = {
    ScanOutcome.ADMITTED: "Valid ticket. Admit the attendee.",
    ScanOutcome.ALREADY_USED: "This ticket has already been used.",
    ScanOutcome.INVALID: "Not a valid BiletFlow ticket.",
    ScanOutcome.WRONG_EVENT: "This ticket is for a different event.",
    ScanOutcome.CANCELLED: "This ticket has been cancelled.",
    ScanOutcome.REFUNDED: "This ticket has been refunded.",
    ScanOutcome.CAMPAIGN_QR: "This is a promotional QR code, not a ticket. Do not admit.",
}


def require_staff_role(db: Session, user: User) -> None:
    if user.has_role(Role.ORGANIZER):
        return
    if not db.scalar(select(exists().where(StaffAssignment.user_id == user.id))):
        raise AppError(403, "forbidden_role", "This account is not an event admin or organizer")


def get_assignment(db: Session, user: User, event_id: uuid.UUID) -> tuple[Event, StaffAssignment]:
    event = db.get(Event, event_id)
    if event is None:
        raise not_found("Event")
    assignment = db.scalar(
        select(StaffAssignment).where(
            StaffAssignment.event_id == event_id, StaffAssignment.user_id == user.id
        )
    )
    if assignment is None:
        raise forbidden("You are not assigned to this event")
    return event, assignment


def event_stats(db: Session, event_id: uuid.UUID) -> EventStatsOut:
    rows = dict(
        db.execute(
            select(Ticket.status, func.count())
            .where(Ticket.event_id == event_id, Ticket.status.in_(ACTIVE_TICKET_STATUSES))
            .group_by(Ticket.status)
        ).all()
    )
    checked_in = rows.get(TicketStatus.CHECKED_IN, 0)
    registered = checked_in + rows.get(TicketStatus.VALID, 0)
    percentage = round(checked_in * 100 / registered, 1) if registered else 0.0
    return EventStatsOut(
        registered=registered,
        checked_in=checked_in,
        remaining=registered - checked_in,
        check_in_percentage=percentage,
    )


def record_out(record: CheckInRecord) -> CheckInRecordOut:
    return CheckInRecordOut(
        id=record.id,
        action=record.action,
        staff_user_id=record.staff_user_id,
        staff_name=record.staff_user.full_name,
        gate=record.gate,
        created_at=record.created_at,
    )


def _latest_check_in(db: Session, ticket_id: uuid.UUID) -> CheckInRecord | None:
    return db.scalar(
        select(CheckInRecord)
        .where(CheckInRecord.ticket_id == ticket_id, CheckInRecord.action == CheckInAction.CHECK_IN)
        .order_by(CheckInRecord.created_at.desc())
        .limit(1)
    )


def _is_campaign_link(payload: str) -> bool:
    parts = urlsplit(payload.strip())
    return parts.scheme in ("https", "http") and "c" in parse_qs(parts.query)


def _admit(
    db: Session, event: Event, ticket: Ticket, user: User, gate: str | None
) -> tuple[ScanOutcome, Ticket | None, CheckInRecord | None]:
    if ticket.status == TicketStatus.CANCELLED:
        return ScanOutcome.CANCELLED, ticket, None
    if ticket.status == TicketStatus.REFUNDED:
        return ScanOutcome.REFUNDED, ticket, None

    # Conditional update: of two concurrent scans only one can move the ticket out of `valid`.
    updated = db.execute(
        update(Ticket)
        .where(
            Ticket.id == ticket.id, Ticket.event_id == event.id, Ticket.status == TicketStatus.VALID
        )
        .values(status=TicketStatus.CHECKED_IN, checked_in_at=utcnow())
        .returning(Ticket.id)
    ).first()
    if updated is None:
        # Read committed: the refresh sees whatever the competing transaction committed.
        db.refresh(ticket)
        if ticket.status != TicketStatus.CHECKED_IN:
            return _admit(db, event, ticket, user, gate)
        return ScanOutcome.ALREADY_USED, ticket, _latest_check_in(db, ticket.id)

    db.add(
        CheckInRecord(
            ticket_id=ticket.id,
            event_id=event.id,
            staff_user_id=user.id,
            action=CheckInAction.CHECK_IN,
            gate=gate,
        )
    )
    audit.record(
        db,
        action="check_in",
        description=f"{ticket.attendee_name} checked in" + (f" at {gate}" if gate else ""),
        actor=user,
        event_id=event.id,
        entity_type="ticket",
        entity_id=ticket.id,
    )
    db.commit()
    db.refresh(ticket)
    return ScanOutcome.ADMITTED, ticket, None


def scan(
    db: Session, event: Event, user: User, payload: str, gate: str | None
) -> tuple[ScanOutcome, Ticket | None, CheckInRecord | None]:
    """Apply the scan rules in contract order."""
    if _is_campaign_link(payload):
        return ScanOutcome.CAMPAIGN_QR, None, None
    ticket_id = parse_ticket_qr_payload(payload)
    ticket = db.get(Ticket, ticket_id) if ticket_id else None
    if ticket is None:
        return ScanOutcome.INVALID, None, None
    if ticket.event_id != event.id:
        # Do not reveal another event's attendee data.
        return ScanOutcome.WRONG_EVENT, None, None
    return _admit(db, event, ticket, user, gate)


def get_event_ticket(db: Session, event: Event, ticket_id: uuid.UUID) -> Ticket:
    ticket = db.get(Ticket, ticket_id)
    if ticket is None or ticket.event_id != event.id:
        raise not_found("Ticket")
    return ticket


def manual_check_in(
    db: Session, event: Event, user: User, ticket_id: uuid.UUID, gate: str | None
) -> tuple[ScanOutcome, Ticket | None, CheckInRecord | None]:
    return _admit(db, event, get_event_ticket(db, event, ticket_id), user, gate)


def undo_check_in(
    db: Session, event: Event, user: User, assignment: StaffAssignment, ticket_id: uuid.UUID
) -> Ticket:
    if not assignment.can_undo_check_in:
        raise forbidden("You are not allowed to undo check-ins")
    ticket = get_event_ticket(db, event, ticket_id)
    updated = db.execute(
        update(Ticket)
        .where(Ticket.id == ticket.id, Ticket.status == TicketStatus.CHECKED_IN)
        .values(status=TicketStatus.VALID, checked_in_at=None)
        .returning(Ticket.id)
    ).first()
    if updated is None:
        raise conflict("not_checked_in", "This ticket is not checked in")
    db.add(
        CheckInRecord(
            ticket_id=ticket.id, event_id=event.id, staff_user_id=user.id, action=CheckInAction.UNDO
        )
    )
    audit.record(
        db,
        action="check_in_undone",
        description=f"Check-in of {ticket.attendee_name} reversed",
        actor=user,
        event_id=event.id,
        entity_type="ticket",
        entity_id=ticket.id,
    )
    db.commit()
    db.refresh(ticket)
    return ticket
