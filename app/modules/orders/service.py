import uuid
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import audit
from app.core.config import settings
from app.core.db import run_after_commit, utcnow
from app.core.errors import conflict, not_found, unprocessable
from app.core.security import ticket_qr_payload
from app.models import (
    ACTIVE_TICKET_STATUSES,
    Event,
    EventStatus,
    Order,
    OrderItem,
    OrderStatus,
    Payment,
    PaymentKind,
    PaymentStatus,
    PromoCampaign,
    PromoRedemption,
    Ticket,
    TicketStatus,
    TicketType,
    User,
)
from app.modules.campaigns import service as campaigns
from app.modules.events import service as events
from app.modules.events.schemas import EventSummaryOut
from app.modules.notifications.service import notify
from app.modules.orders.schemas import (
    AttendeeTicketOut,
    OrderIn,
    OrderLineOut,
    OrderOut,
    OrderPreviewOut,
    TicketOut,
)
from app.modules.payments import service as payments
from app.modules.payments.provider import SimulatedOutcome


@dataclass
class _Line:
    ticket_type: TicketType
    quantity: int
    attendees: list[tuple[str, str]] = field(default_factory=list)

    @property
    def total(self) -> int:
        return self.ticket_type.price * self.quantity


@dataclass
class _Quote:
    event: Event
    lines: list[_Line]
    campaign: PromoCampaign | None
    subtotal: int
    discount: int

    @property
    def total(self) -> int:
        return self.subtotal - self.discount


def _quote(db: Session, user: User, event_id: uuid.UUID, data: OrderIn, *, lock: bool) -> _Quote:
    """Validate a registration and price it. With lock=True the rows stay locked until commit,
    which makes the inventory, capacity and promo-limit checks atomic (no overselling)."""
    events.get_visible_event(db, event_id, user, data.key)
    event = events.get_event(db, event_id, lock=lock)
    now = utcnow()
    if event.status == EventStatus.CANCELLED:
        raise conflict("event_cancelled", "This event has been cancelled")
    if not events.registration_open(event, now):
        raise conflict("registration_closed", "Registration for this event is not open")

    requested = Counter()
    attendees: dict[uuid.UUID, list[tuple[str, str]]] = {}
    for item in data.items:
        requested[item.ticket_type_id] += item.quantity
        if item.attendees is None:
            names = [(user.full_name, user.email)] * item.quantity
        elif len(item.attendees) != item.quantity:
            raise unprocessable("attendees_mismatch", "Provide one attendee per ticket")
        else:
            names = [(a.name.strip(), str(a.email).lower()) for a in item.attendees]
        # Several items may share a ticket type; every unit gets exactly one attendee.
        attendees.setdefault(item.ticket_type_id, []).extend(names)

    stmt = (
        select(TicketType)
        .where(TicketType.id.in_(requested), TicketType.event_id == event.id)
        .order_by(TicketType.id)
    )
    if lock:
        stmt = stmt.with_for_update(key_share=True)
    ticket_types = {t.id: t for t in db.scalars(stmt)}
    if len(ticket_types) != len(requested):
        raise unprocessable("invalid_ticket_type", "A selected ticket type does not exist")

    counts = events.ticket_counts(db, event.id)
    lines = []
    for type_id, quantity in requested.items():
        ticket_type = ticket_types[type_id]
        if not events.ticket_type_on_sale(ticket_type, now):
            raise conflict("sales_closed", f"“{ticket_type.name}” is not on sale")
        if ticket_type.price > 0:
            payments.ensure_paid_sales_open(event)
        if quantity > ticket_type.max_per_order:
            raise unprocessable(
                "order_limit_exceeded",
                f"At most {ticket_type.max_per_order} “{ticket_type.name}” tickets per order",
            )
        if events.taken(counts.get(type_id, {})) + quantity > ticket_type.quantity:
            raise conflict("sold_out", f"Not enough “{ticket_type.name}” tickets left")
        lines.append(_Line(ticket_type, quantity, attendees[type_id]))

    if event.capacity is not None:
        registered = sum(events.taken(c) for c in counts.values())
        if registered + sum(requested.values()) > event.capacity:
            raise conflict("sold_out", "The event has reached its capacity")

    campaign = None
    discount = 0
    if data.campaign_token or data.promo_code:
        campaign = campaigns.find_campaign(
            db, event.id, code=data.promo_code, token=data.campaign_token, lock=lock
        )
        campaigns.ensure_usable(db, campaign, now)
        discount = campaigns.discount_for(
            campaign, [(line.ticket_type.id, line.total) for line in lines]
        )

    subtotal = sum(line.total for line in lines)
    return _Quote(event, lines, campaign, subtotal, discount)


def _line_out(ticket_type: TicketType, quantity: int, unit_price: int) -> OrderLineOut:
    return OrderLineOut(
        ticket_type_id=ticket_type.id,
        ticket_type_name=ticket_type.name,
        quantity=quantity,
        unit_price=unit_price,
        line_total=unit_price * quantity,
    )


def preview_order(db: Session, user: User, event_id: uuid.UUID, data: OrderIn) -> OrderPreviewOut:
    quote = _quote(db, user, event_id, data, lock=False)
    return OrderPreviewOut(
        items=[
            _line_out(line.ticket_type, line.quantity, line.ticket_type.price)
            for line in quote.lines
        ],
        subtotal=quote.subtotal,
        discount_total=quote.discount,
        total=quote.total,
        currency="KZT",
        promo=campaigns.promo_out(quote.campaign) if quote.campaign else None,
    )


def create_order(db: Session, user: User, event_id: uuid.UUID, data: OrderIn) -> Order:
    """Place an order (SRS 4.4, 4.6).

    Free orders are confirmed and ticketed at once. Paid orders hold their tickets for
    `checkout_hold_minutes` while awaiting payment: tickets are issued only once paid."""
    quote = _quote(db, user, event_id, data, lock=True)
    paid = quote.total > 0
    order = Order(
        user_id=user.id,
        event_id=quote.event.id,
        status=OrderStatus.PENDING_PAYMENT if paid else OrderStatus.CONFIRMED,
        subtotal=quote.subtotal,
        discount_total=quote.discount,
        total=quote.total,
        campaign_id=quote.campaign.id if quote.campaign else None,
        expires_at=utcnow() + timedelta(minutes=settings.checkout_hold_minutes) if paid else None,
    )
    for line in quote.lines:
        order.items.append(
            OrderItem(
                ticket_type_id=line.ticket_type.id,
                quantity=line.quantity,
                unit_price=line.ticket_type.price,
                line_total=line.total,
                attendees=[{"name": name, "email": email} for name, email in line.attendees],
            )
        )
    db.add(order)
    db.flush()
    if quote.campaign:
        db.add(
            PromoRedemption(
                campaign_id=quote.campaign.id,
                order_id=order.id,
                user_id=user.id,
                discount_amount=quote.discount,
            )
        )
    if not paid:
        _issue_tickets(db, order)
    db.commit()
    db.refresh(order)
    return order


def _order_link(order: Order) -> str:
    return f"{settings.web_base_url}/orders/{order.id}"


def _issue_tickets(db: Session, order: Order) -> None:
    """Issue one ticket per attendee and queue the confirmation email with the tickets."""
    for item in order.items:
        for attendee in item.attendees:
            db.add(
                Ticket(
                    order_id=order.id,
                    order_item_id=item.id,
                    event_id=order.event_id,
                    ticket_type_id=item.ticket_type_id,
                    holder_user_id=order.user_id,
                    attendee_name=attendee["name"],
                    attendee_email=attendee["email"],
                )
            )
    link = _order_link(order)
    # The ticket email (with PDFs) is sent by a dedicated task below.
    notify(
        db,
        order.user,
        "order_confirmed",
        email=False,
        event=order.event.title,
        count=sum(item.quantity for item in order.items),
        link=link,
        data={"order_id": str(order.id), "event_id": str(order.event_id)},
    )
    from app.workers.tasks import send_order_tickets

    order_id = str(order.id)
    run_after_commit(db, lambda: send_order_tickets.delay(order_id, link))


# ---------------------------------------------------------------- payment


def pay_order(db: Session, order: Order, outcome: SimulatedOutcome) -> Order:
    """Pay a held checkout through the simulated provider (SRS 4.6).

    A decline is recorded and keeps the hold, so the attendee can retry until it expires."""
    # Event before order, like checkout: payments serialize with new holds and suspensions.
    event = events.get_event(db, order.event_id, lock=True)
    db.refresh(order, with_for_update={"key_share": True})
    if order.status != OrderStatus.PENDING_PAYMENT:
        raise conflict("order_not_payable", "This order is not awaiting payment")
    now = utcnow()
    if order.expires_at is None or order.expires_at <= now:
        order.status = OrderStatus.EXPIRED
        db.commit()
        raise conflict("checkout_expired", "The checkout expired and its tickets were released")
    if not events.registration_open(event, now):
        raise conflict("registration_closed", "Registration for this event is not open")
    payments.ensure_paid_sales_open(event)

    payment = payments.charge(
        db,
        kind=PaymentKind.ORDER,
        payer=order.user,
        event=event,
        amount=order.total,
        outcome=outcome,
        order=order,
        fee=payments.processing_fee(db, order.total),
    )
    if payment.status == PaymentStatus.FAILED:
        audit.record(
            db,
            action="payment_failed",
            description=f"Payment of {order.total} KZT declined ({payment.reference}, simulated)",
            actor=order.user,
            event_id=event.id,
            entity_type="payment",
            entity_id=payment.id,
            data={"order_id": str(order.id)},
        )
        notify(
            db,
            order.user,
            "payment_failed",
            event=event.title,
            amount=order.total,
            link=_order_link(order),
            data={"order_id": str(order.id), "payment_id": str(payment.id)},
        )
        db.commit()
        raise payments.payment_declined(payment)

    order.status = OrderStatus.CONFIRMED
    order.paid_at = now
    _issue_tickets(db, order)
    audit.record(
        db,
        action="payment_succeeded",
        description=f"Payment of {order.total} KZT received ({payment.reference}, simulated)",
        actor=order.user,
        event_id=event.id,
        entity_type="payment",
        entity_id=payment.id,
        data={"order_id": str(order.id)},
    )
    db.commit()
    db.refresh(order)
    return order


# ---------------------------------------------------------------- cancellation


def lock_tickets(db: Session, order: Order) -> list[Ticket]:
    """Lock the order's tickets (in id order, like every other ticket lock) and reload them."""
    return list(
        db.scalars(
            select(Ticket)
            .where(Ticket.order_id == order.id)
            .order_by(Ticket.id)
            .with_for_update(key_share=True)
            .execution_options(populate_existing=True)
        )
    )


def cancel_order_records(order: Order, actor: User, reason: str | None) -> None:
    """Mark the order and its tickets cancelled. Callers must hold the ticket locks."""
    now = utcnow()
    order.status = OrderStatus.CANCELLED
    order.cancelled_at = now
    order.cancelled_by_id = actor.id
    order.cancel_reason = reason
    for ticket in order.tickets:
        if ticket.status in ACTIVE_TICKET_STATUSES:
            ticket.status = TicketStatus.CANCELLED
            ticket.cancelled_at = now


def cancel_order(
    db: Session, order: Order, actor: User, reason: str | None, *, by_organizer: bool
) -> Order:
    """Cancel a free registration, or abandon a checkout that is still awaiting payment."""
    db.refresh(order, with_for_update={"key_share": True})
    if order.status == OrderStatus.CANCELLED:
        raise conflict("order_cancelled", "This order is already cancelled")
    if order.status not in (OrderStatus.CONFIRMED, OrderStatus.PENDING_PAYMENT):
        raise conflict("order_closed", "This order can no longer be cancelled")
    unpaid = order.status == OrderStatus.PENDING_PAYMENT
    if not unpaid:
        # A concurrent scan either committed before this lock (seen below) or waits for it.
        tickets = lock_tickets(db, order)
        if any(t.status == TicketStatus.CHECKED_IN for t in tickets):
            raise conflict("ticket_checked_in", "A ticket in this order has already been used")
        if not by_organizer and order.event.starts_at <= utcnow():
            raise conflict(
                "event_started", "Registrations cannot be cancelled after the event starts"
            )
        if order.total > 0:
            raise conflict("refund_required", "Paid orders are refunded by the organizer")

    cancel_order_records(order, actor, reason)
    who = "organizer" if by_organizer else "attendee"
    what = "Unpaid checkout" if unpaid else "Order"
    audit.record(
        db,
        action="order_cancelled",
        description=f"{what} of {order.user.full_name} cancelled by {who}"
        + (f": {reason}" if reason else ""),
        actor=actor,
        event_id=order.event_id,
        entity_type="order",
        entity_id=order.id,
    )
    if by_organizer:
        notify(
            db,
            order.user,
            "order_cancelled",
            event=order.event.title,
            reason=reason or "",
            link=_order_link(order),
            data={"order_id": str(order.id)},
        )
    db.commit()
    return order


def _refund_order_records(
    db: Session, order: Order, payment: Payment, actor: User, reason: str | None
) -> None:
    """Refund the payment in full and invalidate the tickets. Callers hold the ticket locks."""
    refund = payments.refund_payment(db, order, payment, actor, reason)
    now = utcnow()
    order.status = OrderStatus.REFUNDED
    order.cancelled_at = now
    order.cancelled_by_id = actor.id
    order.cancel_reason = reason
    for ticket in order.tickets:
        if ticket.status in ACTIVE_TICKET_STATUSES:
            ticket.status = TicketStatus.REFUNDED
            ticket.cancelled_at = now
    audit.record(
        db,
        action="order_refunded",
        description=(
            f"Order of {order.user.full_name} refunded: {refund.amount} KZT "
            f"({refund.reference}, simulated)" + (f": {reason}" if reason else "")
        ),
        actor=actor,
        event_id=order.event_id,
        entity_type="order",
        entity_id=order.id,
        data={"refund_id": str(refund.id), "payment_id": str(payment.id)},
    )
    notify(
        db,
        order.user,
        "refund_completed",
        event=order.event.title,
        amount=refund.amount,
        link=_order_link(order),
        data={"order_id": str(order.id)},
    )


def refund_order(db: Session, order: Order, actor: User, reason: str | None) -> Order:
    """Full refund of a paid order, initiated by its organizer or a platform admin (SRS 4.9)."""
    db.refresh(order, with_for_update={"key_share": True})
    if order.status == OrderStatus.REFUNDED:
        raise conflict("order_refunded", "This order is already refunded")
    if order.status != OrderStatus.CONFIRMED:
        raise conflict("order_not_refundable", "Only confirmed orders can be refunded")
    payment = payments.order_payment(db, order)
    if payment is None:
        raise conflict("nothing_to_refund", "This order was free; cancel it instead")
    tickets = lock_tickets(db, order)
    if any(t.status == TicketStatus.CHECKED_IN for t in tickets):
        raise conflict("ticket_checked_in", "A ticket in this order has already been used")
    _refund_order_records(db, order, payment, actor, reason)
    db.commit()
    return order


def close_event_orders(db: Session, event: Event, actor: User) -> None:
    """Close every live order of an event being cancelled; paid orders are refunded in full."""
    orders = db.scalars(
        select(Order)
        .where(
            Order.event_id == event.id,
            Order.status.in_((OrderStatus.CONFIRMED, OrderStatus.PENDING_PAYMENT)),
        )
        .order_by(Order.id)
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    ).all()
    for order in orders:
        lock_tickets(db, order)
        payment = payments.order_payment(db, order)
        if order.status == OrderStatus.CONFIRMED and payment is not None:
            _refund_order_records(db, order, payment, actor, "Event cancelled")
        else:
            cancel_order_records(order, actor, "Event cancelled")


# ---------------------------------------------------------------- serialization


def ticket_out(ticket: Ticket) -> TicketOut:
    return TicketOut(
        id=ticket.id,
        event_id=ticket.event_id,
        order_id=ticket.order_id,
        ticket_type_id=ticket.ticket_type_id,
        ticket_type_name=ticket.ticket_type.name,
        attendee_name=ticket.attendee_name,
        attendee_email=ticket.attendee_email,
        status=ticket.status,
        issued_at=ticket.issued_at,
        checked_in_at=ticket.checked_in_at,
    )


def attendee_ticket_out(ticket: Ticket) -> AttendeeTicketOut:
    usable = ticket.status in ACTIVE_TICKET_STATUSES
    return AttendeeTicketOut(
        **ticket_out(ticket).model_dump(),
        event=EventSummaryOut.model_validate(ticket.event),
        qr_payload=ticket_qr_payload(ticket.id) if usable else None,
        pdf_url=f"{settings.api_base_url}/api/v1/me/tickets/{ticket.id}/pdf",
    )


def _status(order: Order, now: datetime) -> OrderStatus:
    """Holds lapse without a cleanup job, so an overdue checkout reads as expired."""
    if order.status == OrderStatus.PENDING_PAYMENT and order.expires_at <= now:
        return OrderStatus.EXPIRED
    return order.status


def order_out(db: Session, order: Order) -> OrderOut:
    promo_code = db.scalar(select(PromoCampaign.code).where(PromoCampaign.id == order.campaign_id))
    payment = payments.latest_order_payment(db, order)
    refund = payments.order_refund(db, order)
    return OrderOut(
        id=order.id,
        event=EventSummaryOut.model_validate(order.event),
        status=_status(order, utcnow()),
        buyer_name=order.user.full_name,
        buyer_email=order.user.email,
        subtotal=order.subtotal,
        discount_total=order.discount_total,
        total=order.total,
        currency=order.currency,
        promo_code=promo_code,
        items=[_line_out(i.ticket_type, i.quantity, i.unit_price) for i in order.items],
        tickets=[ticket_out(t) for t in order.tickets],
        created_at=order.created_at,
        expires_at=order.expires_at,
        paid_at=order.paid_at,
        cancelled_at=order.cancelled_at,
        cancel_reason=order.cancel_reason,
        payment=payments.order_payment_out(payment) if payment else None,
        refund=payments.refund_out(refund) if refund else None,
    )


def get_own_order(db: Session, user: User, order_id: uuid.UUID) -> Order:
    order = db.get(Order, order_id)
    if order is None or order.user_id != user.id:
        raise not_found("Order")
    return order


def get_own_ticket(db: Session, user: User, ticket_id: uuid.UUID) -> Ticket:
    ticket = db.get(Ticket, ticket_id)
    if ticket is None or ticket.holder_user_id != user.id:
        raise not_found("Ticket")
    return ticket


def get_event_order(db: Session, event: Event, order_id: uuid.UUID) -> Order:
    order = db.get(Order, order_id)
    if order is None or order.event_id != event.id:
        raise not_found("Order")
    return order
