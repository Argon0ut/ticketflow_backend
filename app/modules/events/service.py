import uuid
from collections import defaultdict
from datetime import datetime
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core import audit
from app.core.config import settings
from app.core.db import utcnow
from app.core.errors import AppError, conflict, forbidden, not_found, unprocessable
from app.core.security import random_token
from app.models import (
    Event,
    EventStatus,
    Order,
    OrderItem,
    OrderStatus,
    OrganizerProfile,
    PaidSalesStatus,
    StaffAssignment,
    Ticket,
    TicketStatus,
    TicketType,
    User,
    Visibility,
)
from app.modules.events.schemas import (
    EventIn,
    EventUpdate,
    OrganizerEventOut,
    OrganizerSummary,
    PublicEventOut,
    PublicTicketTypeOut,
    TicketTypeIn,
    TicketTypeOut,
    TicketTypeUpdate,
)
from app.modules.notifications.service import notify

# Changing these on a published event notifies ticket holders (SRS 4.10 "Event updates").
NOTIFY_FIELDS = {"starts_at", "ends_at", "timezone", "venue_name", "venue_address", "venue_city"}


def event_url(event: Event) -> str:
    url = f"{settings.web_base_url}/events/{event.id}"
    if event.visibility == Visibility.PRIVATE:
        url += f"?key={event.access_key}"
    return url


# ---------------------------------------------------------------- access


def get_event(db: Session, event_id: uuid.UUID, *, lock: bool = False) -> Event:
    stmt = select(Event).where(Event.id == event_id)
    if lock:
        # FOR NO KEY UPDATE: serializes writers of this event without blocking inserts that
        # only reference it (check-ins, audit entries). populate_existing reloads a cached
        # instance with the locked row.
        stmt = stmt.with_for_update(key_share=True).execution_options(populate_existing=True)
    event = db.scalar(stmt)
    if event is None:
        raise not_found("Event")
    return event


def can_manage(event: Event, user: User) -> bool:
    return event.organizer_id == user.id or user.is_platform_admin


def get_managed_event(db: Session, event_id: uuid.UUID, user: User, *, lock: bool = False) -> Event:
    """Event the user organizes (platform admins may act on any event)."""
    event = get_event(db, event_id, lock=lock)
    if not can_manage(event, user):
        raise forbidden("You do not manage this event")
    return event


def ensure_editable(event: Event) -> None:
    if event.status == EventStatus.CANCELLED:
        raise conflict("event_cancelled", "Cancelled events cannot be changed")


def get_visible_event(
    db: Session, event_id: uuid.UUID, user: User | None, key: str | None
) -> Event:
    """Event as seen by attendees: published (or cancelled after publishing) and reachable."""
    event = get_event(db, event_id)
    if user is not None and can_manage(event, user):
        return event
    if event.status == EventStatus.DRAFT or event.published_at is None or event.is_suspended:
        raise not_found("Event")
    if event.visibility == Visibility.PRIVATE and key != event.access_key:
        has_ticket = user is not None and db.scalar(
            select(func.count())
            .select_from(Ticket)
            .where(Ticket.event_id == event.id, Ticket.holder_user_id == user.id)
        )
        if not has_ticket:
            raise not_found("Event")
    return event


# ---------------------------------------------------------------- inventory


# Pseudo-status in ticket_counts: units held by unpaid checkouts (SRS 4.6).
RESERVED = "reserved"


def ticket_counts(db: Session, event_id: uuid.UUID) -> dict[uuid.UUID, dict[str, int]]:
    """Tickets per type and status, plus RESERVED units of checkouts awaiting payment."""
    rows = db.execute(
        select(Ticket.ticket_type_id, Ticket.status, func.count())
        .where(Ticket.event_id == event_id)
        .group_by(Ticket.ticket_type_id, Ticket.status)
    )
    counts: dict[uuid.UUID, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for ticket_type_id, status, count in rows:
        counts[ticket_type_id][str(status)] = count
    # Expired holds stop counting at once, without a cleanup job.
    held = db.execute(
        select(OrderItem.ticket_type_id, func.sum(OrderItem.quantity))
        .join(Order, Order.id == OrderItem.order_id)
        .where(
            Order.event_id == event_id,
            Order.status == OrderStatus.PENDING_PAYMENT,
            Order.expires_at > utcnow(),
        )
        .group_by(OrderItem.ticket_type_id)
    )
    for ticket_type_id, quantity in held:
        counts[ticket_type_id][RESERVED] = quantity
    return counts


def _issued(counts: dict[str, int]) -> int:
    return counts.get(TicketStatus.VALID, 0) + counts.get(TicketStatus.CHECKED_IN, 0)


def taken(counts: dict[str, int]) -> int:
    """Units no longer available: issued tickets plus checkout holds."""
    return _issued(counts) + counts.get(RESERVED, 0)


def registration_open(event: Event, now: datetime | None = None) -> bool:
    now = now or utcnow()
    return (
        event.status == EventStatus.PUBLISHED
        and not event.is_suspended
        and event.ends_at > now
        and (event.registration_opens_at is None or event.registration_opens_at <= now)
        and (event.registration_closes_at is None or event.registration_closes_at > now)
    )


def ticket_type_on_sale(ticket_type: TicketType, now: datetime | None = None) -> bool:
    now = now or utcnow()
    return (
        not ticket_type.is_hidden
        and (ticket_type.sales_start_at is None or ticket_type.sales_start_at <= now)
        and (ticket_type.sales_end_at is None or ticket_type.sales_end_at > now)
    )


def _event_room(event: Event, counts: dict[uuid.UUID, dict[str, int]]) -> int | None:
    if event.capacity is None:
        return None
    return max(event.capacity - sum(taken(c) for c in counts.values()), 0)


def organizer_ticket_types(db: Session, event: Event) -> list[TicketTypeOut]:
    counts = ticket_counts(db, event.id)
    room = _event_room(event, counts)
    result = []
    for ticket_type in event.ticket_types:
        c = counts.get(ticket_type.id, {})
        available = max(ticket_type.quantity - taken(c), 0)
        if room is not None:
            available = min(available, room)
        result.append(
            TicketTypeOut.model_validate(
                {
                    **_ticket_type_fields(ticket_type),
                    "quantity": ticket_type.quantity,
                    "is_hidden": ticket_type.is_hidden,
                    "sort_order": ticket_type.sort_order,
                    "available": available,
                    "reserved": c.get(RESERVED, 0),
                    "sold": _issued(c),
                    "checked_in": c.get(TicketStatus.CHECKED_IN, 0),
                    "cancelled": c.get(TicketStatus.CANCELLED, 0),
                    "refunded": c.get(TicketStatus.REFUNDED, 0),
                }
            )
        )
    return result


def _ticket_type_fields(ticket_type: TicketType) -> dict[str, Any]:
    return {
        "id": ticket_type.id,
        "name": ticket_type.name,
        "description": ticket_type.description,
        "price": ticket_type.price,
        "currency": ticket_type.currency,
        "max_per_order": ticket_type.max_per_order,
        "sales_start_at": ticket_type.sales_start_at,
        "sales_end_at": ticket_type.sales_end_at,
    }


def _event_fields(event: Event) -> dict[str, Any]:
    return {
        "id": event.id,
        "title": event.title,
        "description": event.description,
        "category": event.category,
        "cover_image_url": event.cover_image_url,
        "venue_name": event.venue_name,
        "venue_address": event.venue_address,
        "venue_city": event.venue_city,
        "starts_at": event.starts_at,
        "ends_at": event.ends_at,
        "timezone": event.timezone,
        "visibility": event.visibility,
        "status": event.status,
        "phase": event.phase,
        "registration_opens_at": event.registration_opens_at,
        "registration_closes_at": event.registration_closes_at,
        "capacity": event.capacity,
        "refund_policy": event.refund_policy,
        "url": event_url(event),
    }


def public_event_out(db: Session, event: Event) -> PublicEventOut:
    counts = ticket_counts(db, event.id)
    room = _event_room(event, counts)
    is_open = registration_open(event)
    ticket_types = []
    for ticket_type in event.ticket_types:
        if ticket_type.is_hidden:
            continue
        available = max(ticket_type.quantity - taken(counts.get(ticket_type.id, {})), 0)
        if room is not None:
            available = min(available, room)
        ticket_types.append(
            PublicTicketTypeOut(
                **_ticket_type_fields(ticket_type),
                available=available,
                sold_out=available == 0,
                on_sale=(
                    is_open
                    and ticket_type_on_sale(ticket_type)
                    and available > 0
                    and (ticket_type.price == 0 or event.paid_sales_open)
                ),
            )
        )
    profile = event.organizer.organizer_profile
    return PublicEventOut(
        **_event_fields(event),
        organizer=OrganizerSummary(
            id=event.organizer_id,
            display_name=profile.display_name if profile else event.organizer.full_name,
        ),
        on_sale=is_open,
        paid_sales_open=event.paid_sales_open,
        ticket_types=ticket_types,
    )


def organizer_event_out(db: Session, event: Event) -> OrganizerEventOut:
    ticket_types = organizer_ticket_types(db, event)
    return OrganizerEventOut(
        **_event_fields(event),
        access_key=event.access_key,
        published_at=event.published_at,
        cancelled_at=event.cancelled_at,
        cancel_reason=event.cancel_reason,
        is_suspended=event.is_suspended,
        suspended_reason=event.suspended_reason,
        duplicated_from_id=event.duplicated_from_id,
        created_at=event.created_at,
        updated_at=event.updated_at,
        registered=sum(t.sold for t in ticket_types),
        checked_in=sum(t.checked_in for t in ticket_types),
        paid_sales_status=(
            event.paid_sales.status if event.paid_sales else PaidSalesStatus.NOT_ACTIVATED
        ),
        ticket_types=ticket_types,
    )


# ---------------------------------------------------------------- event lifecycle


def _validate_schedule(event: Event) -> None:
    if event.ends_at <= event.starts_at:
        raise unprocessable("invalid_schedule", "The event must end after it starts")
    opens, closes = event.registration_opens_at, event.registration_closes_at
    if opens and closes and closes <= opens:
        raise unprocessable("invalid_schedule", "Registration must close after it opens")
    if closes and closes > event.ends_at:
        raise unprocessable("invalid_schedule", "Registration cannot close after the event ends")


def create_event(db: Session, user: User, data: EventIn) -> Event:
    if db.get(OrganizerProfile, user.id) is None and not user.is_platform_admin:
        raise AppError(403, "forbidden_role", "Create an organizer profile first")
    event = Event(organizer_id=user.id, access_key=random_token(16), **data.model_dump())
    _validate_schedule(event)
    db.add(event)
    db.flush()
    # The organizer can always check attendees in at their own event.
    db.add(StaffAssignment(event_id=event.id, user_id=user.id, can_undo_check_in=True))
    audit.record(
        db,
        action="event_created",
        description=f"Event “{event.title}” created",
        actor=user,
        event_id=event.id,
        entity_type="event",
        entity_id=event.id,
    )
    db.commit()
    return event


def ticket_holders(db: Session, event_id: uuid.UUID) -> list[User]:
    return list(
        db.scalars(
            select(User)
            .join(Order, Order.user_id == User.id)
            .where(Order.event_id == event_id, Order.status == OrderStatus.CONFIRMED)
            .distinct()
        )
    )


def update_event(db: Session, event: Event, user: User, data: EventUpdate) -> Event:
    ensure_editable(event)
    changes = {}
    for field, value in data.model_dump(exclude_unset=True).items():
        nullable = field in ("registration_opens_at", "registration_closes_at", "capacity")
        if value is None and not nullable:
            continue
        if getattr(event, field) != value:
            changes[field] = value
            setattr(event, field, value)
    if not changes:
        return event
    _validate_schedule(event)
    if "capacity" in changes and event.capacity is not None:
        if event.capacity < sum(taken(c) for c in ticket_counts(db, event.id).values()):
            raise conflict("capacity_below_registered", "Capacity is below current registrations")

    changed = sorted(changes)
    audit.record(
        db,
        action="event_updated",
        description=f"Event details changed: {', '.join(changed)}",
        actor=user,
        event_id=event.id,
        entity_type="event",
        entity_id=event.id,
        data={k: str(v) if v is not None else None for k, v in changes.items()},
    )
    notify_changes = NOTIFY_FIELDS & changes.keys()
    if event.status == EventStatus.PUBLISHED and notify_changes:
        for holder in ticket_holders(db, event.id):
            notify(
                db,
                holder,
                "event_updated",
                event=event.title,
                changes=", ".join(sorted(notify_changes)),
                link=event_url(event),
                data={"event_id": str(event.id)},
            )
    db.commit()
    return event


def publish_event(db: Session, event: Event, user: User) -> Event:
    ensure_editable(event)
    if event.status == EventStatus.PUBLISHED:
        return event
    if event.organizer.email_verified_at is None:
        raise AppError(403, "email_not_verified", "Verify your email address before publishing")
    if event.is_suspended:
        raise conflict("event_suspended", "This event is suspended by a platform administrator")
    if event.ends_at <= utcnow():
        raise conflict("event_ended", "Events that already ended cannot be published")
    if not any(not t.is_hidden for t in event.ticket_types):
        raise conflict("no_ticket_types", "Add at least one visible ticket type before publishing")
    event.status = EventStatus.PUBLISHED
    event.published_at = event.published_at or utcnow()
    audit.record(
        db,
        action="event_published",
        description="Event published",
        actor=user,
        event_id=event.id,
        entity_type="event",
        entity_id=event.id,
    )
    db.commit()
    return event


def unpublish_event(db: Session, event: Event, user: User) -> Event:
    ensure_editable(event)
    if event.status != EventStatus.PUBLISHED:
        raise conflict("not_published", "Event is not published")
    event.status = EventStatus.DRAFT
    audit.record(
        db,
        action="event_unpublished",
        description="Event unpublished; registration is closed",
        actor=user,
        event_id=event.id,
        entity_type="event",
        entity_id=event.id,
    )
    db.commit()
    return event


def cancel_event(db: Session, event: Event, user: User, reason: str | None) -> Event:
    from app.modules.orders.service import close_event_orders

    ensure_editable(event)
    holders = ticket_holders(db, event.id)
    close_event_orders(db, event, user)
    event.status = EventStatus.CANCELLED
    event.cancelled_at = utcnow()
    event.cancel_reason = reason
    audit.record(
        db,
        action="event_cancelled",
        description=f"Event cancelled{': ' + reason if reason else ''}",
        actor=user,
        event_id=event.id,
        entity_type="event",
        entity_id=event.id,
    )
    for holder in holders:
        notify(
            db,
            holder,
            "event_cancelled",
            event=event.title,
            reason=reason or "",
            link=event_url(event),
            data={"event_id": str(event.id)},
        )
    db.commit()
    return event


def duplicate_event(db: Session, source: Event, user: User) -> Event:
    """Copy configuration into a new draft, never orders, tickets, check-ins or cases."""
    copied = {
        field: getattr(source, field)
        for field in (
            "description",
            "category",
            "cover_image_url",
            "venue_name",
            "venue_address",
            "venue_city",
            "starts_at",
            "ends_at",
            "timezone",
            "visibility",
            "registration_opens_at",
            "registration_closes_at",
            "capacity",
            "refund_policy",
        )
    }
    event = Event(
        organizer_id=source.organizer_id,
        title=f"{source.title} (copy)"[:200],
        access_key=random_token(16),
        duplicated_from_id=source.id,
        **copied,
    )
    db.add(event)
    db.flush()
    for ticket_type in source.ticket_types:
        db.add(
            TicketType(
                event_id=event.id,
                name=ticket_type.name,
                description=ticket_type.description,
                price=ticket_type.price,
                currency=ticket_type.currency,
                quantity=ticket_type.quantity,
                max_per_order=ticket_type.max_per_order,
                sales_start_at=ticket_type.sales_start_at,
                sales_end_at=ticket_type.sales_end_at,
                is_hidden=ticket_type.is_hidden,
                sort_order=ticket_type.sort_order,
            )
        )
    db.add(StaffAssignment(event_id=event.id, user_id=source.organizer_id, can_undo_check_in=True))
    audit.record(
        db,
        action="event_created",
        description=f"Draft duplicated from “{source.title}”",
        actor=user,
        event_id=event.id,
        entity_type="event",
        entity_id=event.id,
        data={"duplicated_from_id": str(source.id)},
    )
    audit.record(
        db,
        action="event_duplicated",
        description=f"Duplicated into a new draft ({event.id})",
        actor=user,
        event_id=source.id,
        entity_type="event",
        entity_id=event.id,
    )
    db.commit()
    db.refresh(event)
    return event


# ---------------------------------------------------------------- ticket types


def get_ticket_type(db: Session, event: Event, ticket_type_id: uuid.UUID) -> TicketType:
    ticket_type = db.get(TicketType, ticket_type_id)
    if ticket_type is None or ticket_type.event_id != event.id:
        raise not_found("Ticket type")
    return ticket_type


def create_ticket_type(db: Session, event: Event, user: User, data: TicketTypeIn) -> TicketType:
    ensure_editable(event)
    ticket_type = TicketType(event_id=event.id, **data.model_dump())
    db.add(ticket_type)
    db.flush()
    audit.record(
        db,
        action="ticket_type_created",
        description=f"Ticket type “{ticket_type.name}” added ({ticket_type.quantity} tickets)",
        actor=user,
        event_id=event.id,
        entity_type="ticket_type",
        entity_id=ticket_type.id,
    )
    db.commit()
    db.refresh(event)
    return ticket_type


def update_ticket_type(
    db: Session, event: Event, ticket_type: TicketType, user: User, data: TicketTypeUpdate
) -> TicketType:
    ensure_editable(event)
    values = data.model_dump(exclude_unset=True)
    nullable = ("description", "sales_start_at", "sales_end_at")
    changes = {}
    for field, value in values.items():
        if value is None and field not in nullable:
            continue
        if getattr(ticket_type, field) != value:
            changes[field] = value
            setattr(ticket_type, field, value)
    if not changes:
        return ticket_type
    start, end = ticket_type.sales_start_at, ticket_type.sales_end_at
    if start and end and end <= start:
        raise unprocessable("invalid_schedule", "sales_end_at must be after sales_start_at")
    if "quantity" in changes:
        held = taken(ticket_counts(db, event.id).get(ticket_type.id, {}))
        if ticket_type.quantity < held:
            raise conflict(
                "quantity_below_sold", f"{held} tickets of this type are issued or reserved"
            )
    audit.record(
        db,
        action="ticket_type_updated",
        description=f"Ticket type “{ticket_type.name}” changed: {', '.join(sorted(changes))}",
        actor=user,
        event_id=event.id,
        entity_type="ticket_type",
        entity_id=ticket_type.id,
        data={k: str(v) if v is not None else None for k, v in changes.items()},
    )
    db.commit()
    return ticket_type


def delete_ticket_type(db: Session, event: Event, ticket_type: TicketType, user: User) -> None:
    ensure_editable(event)
    # Every ticket comes from an order item, and unpaid, expired or cancelled checkouts keep
    # their order items without tickets, so any order line pins the type.
    in_use = db.scalar(
        select(func.count())
        .select_from(OrderItem)
        .where(OrderItem.ticket_type_id == ticket_type.id)
    )
    if in_use:
        raise conflict("ticket_type_in_use", "This type has orders; hide it instead")
    audit.record(
        db,
        action="ticket_type_deleted",
        description=f"Ticket type “{ticket_type.name}” deleted",
        actor=user,
        event_id=event.id,
        entity_type="ticket_type",
        entity_id=ticket_type.id,
    )
    db.delete(ticket_type)
    db.commit()


# ---------------------------------------------------------------- listing


def public_events_query(
    q: str | None,
    category: str | None,
    city: str | None,
    starts_from: datetime | None,
    starts_to: datetime | None,
):
    now = utcnow()
    stmt = select(Event).where(
        Event.status == EventStatus.PUBLISHED,
        Event.visibility == Visibility.PUBLIC,
        Event.is_suspended.is_(False),
        Event.ends_at > now,
    )
    if q:
        pattern = f"%{q.strip()}%"
        stmt = stmt.where(
            or_(
                Event.title.ilike(pattern),
                Event.description.ilike(pattern),
                Event.venue_name.ilike(pattern),
            )
        )
    if category:
        stmt = stmt.where(Event.category == category)
    if city:
        stmt = stmt.where(Event.venue_city.ilike(city.strip()))
    if starts_from:
        stmt = stmt.where(Event.starts_at >= starts_from)
    if starts_to:
        stmt = stmt.where(Event.starts_at <= starts_to)
    return stmt.order_by(Event.starts_at, Event.id)


def phase_filter(stmt, phase: str | None):
    now = utcnow()
    match phase:
        case "draft":
            return stmt.where(Event.status == EventStatus.DRAFT)
        case "cancelled":
            return stmt.where(Event.status == EventStatus.CANCELLED)
        case "upcoming":
            return stmt.where(Event.status == EventStatus.PUBLISHED, Event.starts_at > now)
        case "active":
            return stmt.where(
                Event.status == EventStatus.PUBLISHED, Event.starts_at <= now, Event.ends_at > now
            )
        case "completed":
            return stmt.where(Event.status == EventStatus.PUBLISHED, Event.ends_at <= now)
        case "past":
            return stmt.where(
                or_(
                    Event.status == EventStatus.CANCELLED,
                    (Event.status == EventStatus.PUBLISHED) & (Event.ends_at <= now),
                )
            )
    return stmt
