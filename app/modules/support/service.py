"""Asynchronous support cases (SRS 4.13). Delivery is REST + polling; no sockets needed."""

import uuid

from sqlalchemy import or_, select, true
from sqlalchemy.orm import Session

from app.core import audit
from app.core.config import settings
from app.core.db import utcnow
from app.core.errors import AppError, forbidden, not_found, unprocessable
from app.models import (
    CaseKind,
    CaseStatus,
    Event,
    Order,
    StaffAssignment,
    SupportCase,
    SupportMessage,
    Ticket,
    User,
)
from app.modules.events.service import get_visible_event
from app.modules.notifications.service import notify
from app.modules.notifications.templates import CASE_STATUS_LABELS
from app.modules.support.schemas import CaseIn, CaseOut, CaseUpdate, MessageOut, PersonOut


def case_link(case: SupportCase) -> str:
    return f"{settings.web_base_url}/support/{case.id}"


def can_manage(case: SupportCase, user: User) -> bool:
    """Staff side: organizer of the event for attendee cases, platform admins for all cases,
    and whoever the case is assigned to."""
    if user.is_platform_admin or case.assigned_to_id == user.id:
        return True
    return (
        case.kind == CaseKind.ATTENDEE
        and case.event is not None
        and case.event.organizer_id == user.id
    )


def can_view(case: SupportCase, user: User) -> bool:
    return case.requester_id == user.id or can_manage(case, user)


def visible_cases_filter(user: User):
    """SQL condition matching cases the user may see (mirrors can_view)."""
    if user.is_platform_admin:
        return true()
    managed_events = select(Event.id).where(Event.organizer_id == user.id)
    return or_(
        SupportCase.requester_id == user.id,
        SupportCase.assigned_to_id == user.id,
        (SupportCase.kind == CaseKind.ATTENDEE) & SupportCase.event_id.in_(managed_events),
    )


def get_case(db: Session, case_id: uuid.UUID, user: User) -> SupportCase:
    case = db.get(SupportCase, case_id)
    # 404 rather than 403 so users cannot probe for other people's cases.
    if case is None or not can_view(case, user):
        raise not_found("Support case")
    return case


def _person(user: User) -> PersonOut:
    return PersonOut(id=user.id, full_name=user.full_name)


def case_out(case: SupportCase, user: User) -> CaseOut:
    return CaseOut(
        id=case.id,
        kind=case.kind,
        category=case.category,
        subject=case.subject,
        status=case.status,
        requester=_person(case.requester),
        assigned_to=_person(case.assigned_to) if case.assigned_to else None,
        event_id=case.event_id,
        event_title=case.event.title if case.event else None,
        order_id=case.order_id,
        ticket_id=case.ticket_id,
        escalated=case.escalated,
        can_manage=can_manage(case, user),
        last_message_at=case.last_message_at,
        resolved_at=case.resolved_at,
        created_at=case.created_at,
    )


def message_out(message: SupportMessage) -> MessageOut:
    return MessageOut(
        id=message.id,
        author=_person(message.author),
        body=message.body,
        from_staff=message.from_staff,
        created_at=message.created_at,
    )


def _resolve_context(
    db: Session, user: User, data: CaseIn
) -> tuple[uuid.UUID | None, uuid.UUID | None, uuid.UUID | None]:
    """Fill in event/order from the most specific reference and check the requester's rights."""
    event_id, order_id, ticket_id = data.event_id, data.order_id, data.ticket_id
    if ticket_id:
        ticket = db.get(Ticket, ticket_id)
        if ticket is None or ticket.holder_user_id != user.id:
            raise not_found("Ticket")
        order_id, event_id = ticket.order_id, ticket.event_id
    if order_id:
        order = db.get(Order, order_id)
        if order is None or order.user_id != user.id:
            raise not_found("Order")
        if event_id and event_id != order.event_id:
            raise unprocessable("context_mismatch", "Order does not belong to this event")
        event_id = order.event_id
    if event_id:
        event = db.get(Event, event_id)
        if event is None:
            raise not_found("Event")
        if data.kind == CaseKind.ORGANIZER and event.organizer_id != user.id:
            raise forbidden("You can only open organizer cases about your own events")
        if data.kind == CaseKind.ATTENDEE and not (order_id or ticket_id):
            # Same visibility as the event page: no cases on drafts or hidden private events.
            get_visible_event(db, event_id, user, data.event_key)
    return event_id, order_id, ticket_id


def open_case(db: Session, user: User, data: CaseIn) -> SupportCase:
    if data.kind == CaseKind.ORGANIZER and not (user.is_organizer or user.is_platform_admin):
        raise AppError(403, "forbidden_role", "Only organizers can open platform-support cases")
    event_id, order_id, ticket_id = _resolve_context(db, user, data)
    if data.kind == CaseKind.ATTENDEE and event_id is None:
        raise unprocessable("event_required", "Open attendee cases from an event, order or ticket")

    case = SupportCase(
        kind=data.kind,
        category=data.category,
        subject=data.subject.strip(),
        requester_id=user.id,
        event_id=event_id,
        order_id=order_id,
        ticket_id=ticket_id,
    )
    db.add(case)
    db.flush()
    db.add(SupportMessage(case_id=case.id, author_id=user.id, body=data.message))
    if event_id:
        audit.record(
            db,
            action="support_case_opened",
            description=f"Support case opened: {case.subject}",
            actor=user,
            event_id=event_id,
            entity_type="support_case",
            entity_id=case.id,
        )
    db.commit()
    db.refresh(case)
    if case.kind == CaseKind.ATTENDEE and case.event.organizer_id != user.id:
        notify(
            db,
            case.event.organizer,
            "support_reply",
            subject=case.subject,
            link=case_link(case),
            data={"case_id": str(case.id)},
        )
        db.commit()
    return case


def add_message(db: Session, case: SupportCase, user: User, body: str) -> SupportMessage:
    from_staff = case.requester_id != user.id and can_manage(case, user)
    message = SupportMessage(case_id=case.id, author_id=user.id, body=body, from_staff=from_staff)
    db.add(message)
    case.last_message_at = utcnow()
    if not from_staff and case.status in (CaseStatus.WAITING_FOR_CUSTOMER, CaseStatus.RESOLVED):
        # A customer reply reopens the conversation.
        case.status = CaseStatus.IN_PROGRESS if case.assigned_to_id else CaseStatus.OPEN
        case.resolved_at = None

    if from_staff:
        recipients = [case.requester]
    elif case.assigned_to is not None:
        recipients = [case.assigned_to]
    elif case.kind == CaseKind.ATTENDEE and case.event is not None:
        recipients = [case.event.organizer]
    else:
        recipients = []
    for recipient in recipients:
        if recipient.id != user.id:
            notify(
                db,
                recipient,
                "support_reply",
                subject=case.subject,
                link=case_link(case),
                data={"case_id": str(case.id)},
            )
    db.commit()
    db.refresh(message)
    return message


def _check_assignee(db: Session, case: SupportCase, assignee: User) -> None:
    if assignee.is_platform_admin:
        return
    if case.kind == CaseKind.ORGANIZER:
        raise unprocessable("invalid_assignee", "Organizer cases are handled by platform admins")
    event = case.event
    is_staff = event.organizer_id == assignee.id or db.scalar(
        select(StaffAssignment.id).where(
            StaffAssignment.event_id == event.id, StaffAssignment.user_id == assignee.id
        )
    )
    if not is_staff:
        raise unprocessable("invalid_assignee", "Assign the case to the organizer or event staff")


def update_case(db: Session, case: SupportCase, user: User, data: CaseUpdate) -> SupportCase:
    values = data.model_dump(exclude_unset=True)
    is_requester = case.requester_id == user.id
    manager = can_manage(case, user)

    if values.get("escalated") is not None:
        # Either side may ask platform admins to step in; only admins can de-escalate.
        if not data.escalated and not user.is_platform_admin:
            raise forbidden("Only platform admins can de-escalate a case")
        if data.escalated and not (manager or is_requester):
            raise forbidden()
        case.escalated = data.escalated
    if ("status" in values or "assigned_to_id" in values or data.unassign) and not manager:
        raise forbidden("Only support staff can change status or assignment")

    if data.unassign:
        case.assigned_to_id = None
    elif data.assigned_to_id is not None and data.assigned_to_id != case.assigned_to_id:
        assignee = db.get(User, data.assigned_to_id)
        if assignee is None:
            raise not_found("User")
        _check_assignee(db, case, assignee)
        case.assigned_to_id = assignee.id
        if case.status == CaseStatus.OPEN:
            case.status = CaseStatus.IN_PROGRESS
        if assignee.id != user.id:
            notify(
                db,
                assignee,
                "support_assigned",
                subject=case.subject,
                link=case_link(case),
                data={"case_id": str(case.id)},
            )

    if data.status is not None and data.status != case.status:
        old = case.status
        case.status = data.status
        case.resolved_at = utcnow() if data.status == CaseStatus.RESOLVED else None
        if case.event_id:
            audit.record(
                db,
                action="support_case_status_changed",
                description=f"Support case “{case.subject}”: {old} → {data.status}",
                actor=user,
                event_id=case.event_id,
                entity_type="support_case",
                entity_id=case.id,
            )
        if case.requester_id != user.id:
            requester = case.requester
            notify(
                db,
                requester,
                "support_status",
                subject=case.subject,
                status=CASE_STATUS_LABELS[data.status][str(requester.locale)],
                link=case_link(case),
                data={"case_id": str(case.id)},
            )
    db.commit()
    db.refresh(case)
    return case
