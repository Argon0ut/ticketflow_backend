import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Query, UploadFile, status
from sqlalchemy import select

from app.core import audit
from app.core.config import settings
from app.core.deps import DB, CurrentUser, OptionalUser, OrganizerUser, Paging
from app.core.errors import AppError, conflict, not_found
from app.core.schemas import Page, paginate
from app.core.storage import save_image
from app.models import (
    Event,
    EventCategory,
    EventPhase,
    EventReport,
    StaffAssignment,
    User,
)
from app.modules.auth.service import normalize_email
from app.modules.events import service
from app.modules.events.schemas import (
    CancelIn,
    EventIn,
    EventSummaryOut,
    EventUpdate,
    OrganizerEventOut,
    PublicEventOut,
    ReportIn,
    ReportOut,
    StaffAssignmentIn,
    StaffAssignmentOut,
    StaffAssignmentUpdate,
    TicketTypeIn,
    TicketTypeOut,
    TicketTypeUpdate,
)

public_router = APIRouter(prefix="/events", tags=["events"])
router = APIRouter(prefix="/organizer/events", tags=["organizer events"])


def _summary(event: Event) -> EventSummaryOut:
    return EventSummaryOut.model_validate(event)


# ---------------------------------------------------------------- public


@public_router.get("", response_model=Page[EventSummaryOut])
def list_events(
    db: DB,
    paging: Paging,
    q: str | None = None,
    category: EventCategory | None = None,
    city: str | None = None,
    starts_from: datetime | None = None,
    starts_to: datetime | None = None,
) -> Page[EventSummaryOut]:
    stmt = service.public_events_query(q, category, city, starts_from, starts_to)
    events, total = paginate(db, stmt, paging.limit, paging.offset)
    return Page(
        items=[_summary(e) for e in events], total=total, limit=paging.limit, offset=paging.offset
    )


@public_router.get("/{event_id}", response_model=PublicEventOut)
def get_event(
    event_id: uuid.UUID, db: DB, user: OptionalUser, key: str | None = None
) -> PublicEventOut:
    """Event page. Organizers also use this to preview a draft (SRS 4.2)."""
    return service.public_event_out(db, service.get_visible_event(db, event_id, user, key))


@public_router.post("/{event_id}/reports", response_model=ReportOut, status_code=201)
def report_event(
    event_id: uuid.UUID, data: ReportIn, user: CurrentUser, db: DB, key: str | None = None
) -> EventReport:
    event = service.get_visible_event(db, event_id, user, key)
    report = EventReport(event_id=event.id, reporter_id=user.id, reason=data.reason)
    db.add(report)
    db.commit()
    return report


# ---------------------------------------------------------------- organizer events


@router.get("", response_model=Page[EventSummaryOut])
def list_my_events(
    user: OrganizerUser,
    db: DB,
    paging: Paging,
    phase: Annotated[EventPhase | None, Query()] = None,
    past: bool = False,
    q: str | None = None,
) -> Page[EventSummaryOut]:
    """Organizer dashboard list. `past=true` returns completed and cancelled events."""
    stmt = select(Event).where(Event.organizer_id == user.id)
    stmt = service.phase_filter(stmt, "past" if past else phase)
    if q:
        stmt = stmt.where(Event.title.ilike(f"%{q.strip()}%"))
    stmt = stmt.order_by(Event.starts_at.desc() if past else Event.starts_at, Event.id)
    events, total = paginate(db, stmt, paging.limit, paging.offset)
    return Page(
        items=[_summary(e) for e in events], total=total, limit=paging.limit, offset=paging.offset
    )


@router.post("", response_model=OrganizerEventOut, status_code=status.HTTP_201_CREATED)
def create_event(data: EventIn, user: OrganizerUser, db: DB) -> OrganizerEventOut:
    return service.organizer_event_out(db, service.create_event(db, user, data))


@router.get("/{event_id}", response_model=OrganizerEventOut)
def get_my_event(event_id: uuid.UUID, user: CurrentUser, db: DB) -> OrganizerEventOut:
    return service.organizer_event_out(db, service.get_managed_event(db, event_id, user))


@router.patch("/{event_id}", response_model=OrganizerEventOut)
def update_event(
    event_id: uuid.UUID, data: EventUpdate, user: CurrentUser, db: DB
) -> OrganizerEventOut:
    event = service.get_managed_event(db, event_id, user, lock=True)
    return service.organizer_event_out(db, service.update_event(db, event, user, data))


@router.post("/{event_id}/publish", response_model=OrganizerEventOut)
def publish_event(event_id: uuid.UUID, user: CurrentUser, db: DB) -> OrganizerEventOut:
    event = service.get_managed_event(db, event_id, user, lock=True)
    return service.organizer_event_out(db, service.publish_event(db, event, user))


@router.post("/{event_id}/unpublish", response_model=OrganizerEventOut)
def unpublish_event(event_id: uuid.UUID, user: CurrentUser, db: DB) -> OrganizerEventOut:
    event = service.get_managed_event(db, event_id, user, lock=True)
    return service.organizer_event_out(db, service.unpublish_event(db, event, user))


@router.post("/{event_id}/cancel", response_model=OrganizerEventOut)
def cancel_event(
    event_id: uuid.UUID, data: CancelIn, user: CurrentUser, db: DB
) -> OrganizerEventOut:
    event = service.get_managed_event(db, event_id, user, lock=True)
    return service.organizer_event_out(db, service.cancel_event(db, event, user, data.reason))


@router.post("/{event_id}/duplicate", response_model=OrganizerEventOut, status_code=201)
def duplicate_event(event_id: uuid.UUID, user: CurrentUser, db: DB) -> OrganizerEventOut:
    event = service.get_managed_event(db, event_id, user)
    return service.organizer_event_out(db, service.duplicate_event(db, event, user))


@router.post("/{event_id}/cover", response_model=OrganizerEventOut)
def upload_cover(
    event_id: uuid.UUID, file: UploadFile, user: CurrentUser, db: DB
) -> OrganizerEventOut:
    # Sync endpoint: FastAPI runs it in the threadpool, so the blocking DB and S3 calls
    # do not stall the event loop.
    event = service.get_managed_event(db, event_id, user)
    service.ensure_editable(event)
    # One byte past the limit is enough for save_image to reject an oversized upload.
    content = file.file.read(settings.max_upload_bytes + 1)
    event.cover_image_url = save_image(f"events/{event.id}", content)
    db.commit()
    return service.organizer_event_out(db, event)


# ---------------------------------------------------------------- ticket types


@router.get("/{event_id}/ticket-types", response_model=list[TicketTypeOut])
def list_ticket_types(event_id: uuid.UUID, user: CurrentUser, db: DB) -> list[TicketTypeOut]:
    return service.organizer_ticket_types(db, service.get_managed_event(db, event_id, user))


@router.post("/{event_id}/ticket-types", response_model=TicketTypeOut, status_code=201)
def create_ticket_type(
    event_id: uuid.UUID, data: TicketTypeIn, user: CurrentUser, db: DB
) -> TicketTypeOut:
    event = service.get_managed_event(db, event_id, user, lock=True)
    ticket_type = service.create_ticket_type(db, event, user, data)
    return next(t for t in service.organizer_ticket_types(db, event) if t.id == ticket_type.id)


@router.patch("/{event_id}/ticket-types/{ticket_type_id}", response_model=TicketTypeOut)
def update_ticket_type(
    event_id: uuid.UUID,
    ticket_type_id: uuid.UUID,
    data: TicketTypeUpdate,
    user: CurrentUser,
    db: DB,
) -> TicketTypeOut:
    # Locking the event serializes inventory changes with concurrent registrations.
    event = service.get_managed_event(db, event_id, user, lock=True)
    ticket_type = service.get_ticket_type(db, event, ticket_type_id)
    service.update_ticket_type(db, event, ticket_type, user, data)
    return next(t for t in service.organizer_ticket_types(db, event) if t.id == ticket_type.id)


@router.delete("/{event_id}/ticket-types/{ticket_type_id}", status_code=204)
def delete_ticket_type(
    event_id: uuid.UUID, ticket_type_id: uuid.UUID, user: CurrentUser, db: DB
) -> None:
    event = service.get_managed_event(db, event_id, user, lock=True)
    service.delete_ticket_type(db, event, service.get_ticket_type(db, event, ticket_type_id), user)


# ---------------------------------------------------------------- staff (Event Admins)


def _staff_out(assignment: StaffAssignment) -> StaffAssignmentOut:
    return StaffAssignmentOut(
        id=assignment.id,
        user_id=assignment.user_id,
        email=assignment.user.email,
        full_name=assignment.user.full_name,
        can_undo_check_in=assignment.can_undo_check_in,
        created_at=assignment.created_at,
    )


def _get_assignment(db: DB, event: Event, assignment_id: uuid.UUID) -> StaffAssignment:
    assignment = db.get(StaffAssignment, assignment_id)
    if assignment is None or assignment.event_id != event.id:
        raise not_found("Staff assignment")
    return assignment


@router.get("/{event_id}/staff", response_model=list[StaffAssignmentOut])
def list_staff(event_id: uuid.UUID, user: CurrentUser, db: DB) -> list[StaffAssignmentOut]:
    event = service.get_managed_event(db, event_id, user)
    assignments = db.scalars(
        select(StaffAssignment)
        .where(StaffAssignment.event_id == event.id)
        .order_by(StaffAssignment.created_at)
    )
    return [_staff_out(a) for a in assignments]


@router.post("/{event_id}/staff", response_model=StaffAssignmentOut, status_code=201)
def add_staff(
    event_id: uuid.UUID, data: StaffAssignmentIn, user: CurrentUser, db: DB
) -> StaffAssignmentOut:
    event = service.get_managed_event(db, event_id, user)
    staff_user = db.scalar(select(User).where(User.email == normalize_email(data.email)))
    if staff_user is None:
        raise AppError(404, "user_not_found", "No BiletFlow account uses this email")
    if staff_user.is_suspended:
        raise conflict("user_suspended", "This account is suspended")
    existing = db.scalar(
        select(StaffAssignment).where(
            StaffAssignment.event_id == event.id, StaffAssignment.user_id == staff_user.id
        )
    )
    if existing is not None:
        raise conflict("already_assigned", "This user is already assigned to the event")
    assignment = StaffAssignment(
        event_id=event.id,
        user_id=staff_user.id,
        can_undo_check_in=data.can_undo_check_in,
        created_by_id=user.id,
    )
    db.add(assignment)
    db.flush()
    audit.record(
        db,
        action="staff_assigned",
        description=f"{staff_user.full_name} assigned as event admin",
        actor=user,
        event_id=event.id,
        entity_type="staff_assignment",
        entity_id=assignment.id,
    )
    db.commit()
    return _staff_out(assignment)


@router.patch("/{event_id}/staff/{assignment_id}", response_model=StaffAssignmentOut)
def update_staff(
    event_id: uuid.UUID,
    assignment_id: uuid.UUID,
    data: StaffAssignmentUpdate,
    user: CurrentUser,
    db: DB,
) -> StaffAssignmentOut:
    event = service.get_managed_event(db, event_id, user)
    assignment = _get_assignment(db, event, assignment_id)
    assignment.can_undo_check_in = data.can_undo_check_in
    audit.record(
        db,
        action="staff_updated",
        description=f"{assignment.user.full_name}: undo check-in "
        f"{'allowed' if data.can_undo_check_in else 'not allowed'}",
        actor=user,
        event_id=event.id,
        entity_type="staff_assignment",
        entity_id=assignment.id,
    )
    db.commit()
    return _staff_out(assignment)


@router.delete("/{event_id}/staff/{assignment_id}", status_code=204)
def remove_staff(event_id: uuid.UUID, assignment_id: uuid.UUID, user: CurrentUser, db: DB) -> None:
    event = service.get_managed_event(db, event_id, user)
    assignment = _get_assignment(db, event, assignment_id)
    if assignment.user_id == event.organizer_id:
        raise conflict("cannot_remove_organizer", "The organizer always keeps check-in access")
    audit.record(
        db,
        action="staff_removed",
        description=f"{assignment.user.full_name} removed from event admins",
        actor=user,
        event_id=event.id,
        entity_type="staff_assignment",
        entity_id=assignment.id,
    )
    db.delete(assignment)
    db.commit()
