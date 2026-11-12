import uuid

from fastapi import APIRouter, Response, status
from sqlalchemy import String, cast, or_, select

from app.core.csv_export import csv_response
from app.core.db import utcnow
from app.core.deps import DB, CurrentUser, Paging
from app.core.errors import conflict
from app.core.schemas import Page, paginate
from app.core.security import ticket_qr_payload
from app.models import Event, Order, OrderStatus, Ticket, TicketStatus, User, order_status_is
from app.modules.events.service import get_managed_event
from app.modules.orders import service
from app.modules.orders.schemas import (
    AttendeeTicketOut,
    CancelOrderIn,
    OrderIn,
    OrderOut,
    OrderPreviewOut,
    TicketOut,
)
from app.modules.payments.schemas import RefundIn, SimulatedPaymentIn
from app.modules.tickets.rendering import qr_svg, tickets_pdf

checkout_router = APIRouter(prefix="/events/{event_id}/orders", tags=["registration"])
me_router = APIRouter(prefix="/me", tags=["my orders and tickets"])
organizer_router = APIRouter(prefix="/organizer/events/{event_id}", tags=["organizer attendees"])


def _pdf_response(content: bytes, filename: str) -> Response:
    return Response(
        content,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# ---------------------------------------------------------------- registration


@checkout_router.post("/preview", response_model=OrderPreviewOut)
def preview_order(event_id: uuid.UUID, data: OrderIn, user: CurrentUser, db: DB) -> OrderPreviewOut:
    """Validate the selection and promo code and show totals without registering."""
    return service.preview_order(db, user, event_id, data)


@checkout_router.post("", response_model=OrderOut, status_code=status.HTTP_201_CREATED)
def create_order(event_id: uuid.UUID, data: OrderIn, user: CurrentUser, db: DB) -> OrderOut:
    """Free orders are confirmed at once; paid orders hold their tickets awaiting payment."""
    return service.order_out(db, service.create_order(db, user, event_id, data))


# ---------------------------------------------------------------- attendee


@me_router.get("/orders", response_model=Page[OrderOut])
def my_orders(user: CurrentUser, db: DB, paging: Paging) -> Page[OrderOut]:
    stmt = select(Order).where(Order.user_id == user.id).order_by(Order.created_at.desc())
    orders, total = paginate(db, stmt, paging.limit, paging.offset)
    return Page(
        items=[service.order_out(db, o) for o in orders],
        total=total,
        limit=paging.limit,
        offset=paging.offset,
    )


@me_router.get("/orders/{order_id}", response_model=OrderOut)
def my_order(order_id: uuid.UUID, user: CurrentUser, db: DB) -> OrderOut:
    return service.order_out(db, service.get_own_order(db, user, order_id))


@me_router.post("/orders/{order_id}/cancel", response_model=OrderOut)
def cancel_my_order(
    order_id: uuid.UUID, data: CancelOrderIn, user: CurrentUser, db: DB
) -> OrderOut:
    order = service.get_own_order(db, user, order_id)
    return service.order_out(
        db, service.cancel_order(db, order, user, data.reason, by_organizer=False)
    )


@me_router.post("/orders/{order_id}/pay", response_model=OrderOut)
def pay_my_order(
    order_id: uuid.UUID, data: SimulatedPaymentIn, user: CurrentUser, db: DB
) -> OrderOut:
    """Simulated card payment: no card details, the outcome is chosen. Declines answer 402."""
    order = service.get_own_order(db, user, order_id)
    return service.order_out(db, service.pay_order(db, order, data.outcome))


@me_router.get("/orders/{order_id}/pdf")
def my_order_pdf(order_id: uuid.UUID, user: CurrentUser, db: DB) -> Response:
    order = service.get_own_order(db, user, order_id)
    if not order.tickets:
        raise conflict("no_tickets", "Tickets are issued once the payment succeeds")
    return _pdf_response(tickets_pdf(order.tickets, str(user.locale)), f"tickets-{order.id}.pdf")


@me_router.get("/tickets", response_model=Page[AttendeeTicketOut])
def my_tickets(
    user: CurrentUser, db: DB, paging: Paging, upcoming: bool = False
) -> Page[AttendeeTicketOut]:
    stmt = select(Ticket).join(Event).where(Ticket.holder_user_id == user.id)
    if upcoming:
        stmt = stmt.where(Event.ends_at > utcnow())
    stmt = stmt.order_by(Event.starts_at, Ticket.issued_at)
    tickets, total = paginate(db, stmt, paging.limit, paging.offset)
    return Page(
        items=[service.attendee_ticket_out(t) for t in tickets],
        total=total,
        limit=paging.limit,
        offset=paging.offset,
    )


@me_router.get("/tickets/{ticket_id}", response_model=AttendeeTicketOut)
def my_ticket(ticket_id: uuid.UUID, user: CurrentUser, db: DB) -> AttendeeTicketOut:
    return service.attendee_ticket_out(service.get_own_ticket(db, user, ticket_id))


@me_router.get("/tickets/{ticket_id}/pdf")
def my_ticket_pdf(ticket_id: uuid.UUID, user: CurrentUser, db: DB) -> Response:
    ticket = service.get_own_ticket(db, user, ticket_id)
    return _pdf_response(tickets_pdf([ticket], str(user.locale)), f"ticket-{ticket.id}.pdf")


@me_router.get("/tickets/{ticket_id}/qr.svg")
def my_ticket_qr(ticket_id: uuid.UUID, user: CurrentUser, db: DB) -> Response:
    ticket = service.get_own_ticket(db, user, ticket_id)
    if ticket.status not in (TicketStatus.VALID, TicketStatus.CHECKED_IN):
        raise conflict("ticket_not_valid", "This ticket is no longer valid")
    return Response(qr_svg(ticket_qr_payload(ticket.id)), media_type="image/svg+xml")


# ---------------------------------------------------------------- organizer


@organizer_router.get("/orders", response_model=Page[OrderOut])
def event_orders(
    event_id: uuid.UUID,
    user: CurrentUser,
    db: DB,
    paging: Paging,
    q: str | None = None,
    order_status: OrderStatus | None = None,
) -> Page[OrderOut]:
    event = get_managed_event(db, event_id, user)
    stmt = select(Order).join(User, User.id == Order.user_id).where(Order.event_id == event.id)
    if q:
        pattern = f"%{q.strip()}%"
        stmt = stmt.where(or_(User.full_name.ilike(pattern), User.email.ilike(pattern)))
    if order_status:
        stmt = stmt.where(order_status_is(order_status, utcnow()))
    orders, total = paginate(
        db, stmt.order_by(Order.created_at.desc()), paging.limit, paging.offset
    )
    return Page(
        items=[service.order_out(db, o) for o in orders],
        total=total,
        limit=paging.limit,
        offset=paging.offset,
    )


@organizer_router.post("/orders/{order_id}/cancel", response_model=OrderOut)
def cancel_event_order(
    event_id: uuid.UUID, order_id: uuid.UUID, data: CancelOrderIn, user: CurrentUser, db: DB
) -> OrderOut:
    event = get_managed_event(db, event_id, user)
    order = service.get_event_order(db, event, order_id)
    return service.order_out(
        db, service.cancel_order(db, order, user, data.reason, by_organizer=True)
    )


@organizer_router.post("/orders/{order_id}/refund", response_model=OrderOut)
def refund_event_order(
    event_id: uuid.UUID, order_id: uuid.UUID, data: RefundIn, user: CurrentUser, db: DB
) -> OrderOut:
    """Full refund of a paid order (simulated); its tickets become invalid."""
    event = get_managed_event(db, event_id, user)
    order = service.get_event_order(db, event, order_id)
    return service.order_out(db, service.refund_order(db, order, user, data.reason))


def _attendee_query(
    event: Event, q: str | None, ticket_status: TicketStatus | None, ticket_type_id
):
    stmt = select(Ticket).where(Ticket.event_id == event.id)
    if q:
        pattern = f"%{q.strip()}%"
        stmt = stmt.where(
            or_(
                Ticket.attendee_name.ilike(pattern),
                Ticket.attendee_email.ilike(pattern),
                cast(Ticket.id, String).ilike(f"{q.strip()}%"),
            )
        )
    if ticket_status:
        stmt = stmt.where(Ticket.status == ticket_status)
    if ticket_type_id:
        stmt = stmt.where(Ticket.ticket_type_id == ticket_type_id)
    return stmt.order_by(Ticket.attendee_name, Ticket.id)


@organizer_router.get("/attendees", response_model=Page[TicketOut])
def event_attendees(
    event_id: uuid.UUID,
    user: CurrentUser,
    db: DB,
    paging: Paging,
    q: str | None = None,
    ticket_status: TicketStatus | None = None,
    ticket_type_id: uuid.UUID | None = None,
) -> Page[TicketOut]:
    event = get_managed_event(db, event_id, user)
    stmt = _attendee_query(event, q, ticket_status, ticket_type_id)
    tickets, total = paginate(db, stmt, paging.limit, paging.offset)
    return Page(
        items=[service.ticket_out(t) for t in tickets],
        total=total,
        limit=paging.limit,
        offset=paging.offset,
    )


@organizer_router.get("/attendees.csv")
def export_attendees(event_id: uuid.UUID, user: CurrentUser, db: DB) -> Response:
    event = get_managed_event(db, event_id, user)
    tickets = db.scalars(_attendee_query(event, None, None, None))
    return csv_response(
        f"attendees-{event.id}.csv",
        [
            "ticket_id",
            "attendee_name",
            "attendee_email",
            "ticket_type",
            "status",
            "issued_at",
            "checked_in_at",
        ],
        (
            [
                t.id,
                t.attendee_name,
                t.attendee_email,
                t.ticket_type.name,
                t.status,
                t.issued_at.isoformat(),
                t.checked_in_at.isoformat() if t.checked_in_at else "",
            ]
            for t in tickets
        ),
    )
