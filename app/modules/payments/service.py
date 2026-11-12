"""Paid sales activation, simulated charges and refunds, payout accounts (SRS 3.2, 4.5, 4.6)."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import audit
from app.core.config import settings
from app.core.db import utcnow
from app.core.errors import AppError, conflict, unprocessable
from app.models import (
    Event,
    Order,
    PaidSalesActivation,
    PaidSalesStatus,
    Payment,
    PaymentKind,
    PaymentStatus,
    PayoutAccount,
    PlatformSettings,
    Refund,
    User,
)
from app.models.payment import DEFAULT_ACTIVATION_FEE, DEFAULT_PROCESSING_FEE_BPS
from app.modules.notifications.service import notify
from app.modules.payments import provider
from app.modules.payments.provider import SimulatedOutcome
from app.modules.payments.schemas import (
    ActivationChecklist,
    OrderPaymentOut,
    PaidSalesOut,
    PaymentOut,
    PayoutAccountIn,
    PayoutAccountOut,
    PlatformSettingsIn,
    PlatformSettingsOut,
    RefundOut,
)

# ---------------------------------------------------------------- platform settings


def get_platform_settings(db: Session) -> PlatformSettings:
    """The settings row, or the defaults while no admin has changed them (not persisted)."""
    return db.get(PlatformSettings, 1) or PlatformSettings(
        id=1,
        activation_fee=DEFAULT_ACTIVATION_FEE,
        processing_fee_bps=DEFAULT_PROCESSING_FEE_BPS,
    )


def platform_settings_out(row: PlatformSettings) -> PlatformSettingsOut:
    return PlatformSettingsOut(
        activation_fee=row.activation_fee,
        processing_fee_bps=row.processing_fee_bps,
        updated_at=row.updated_at,
    )


def update_platform_settings(
    db: Session, admin: User, data: PlatformSettingsIn
) -> PlatformSettings:
    row = db.get(PlatformSettings, 1, with_for_update={"key_share": True})
    if row is None:
        row = PlatformSettings(id=1)
        db.add(row)
    before = {"activation_fee": row.activation_fee, "processing_fee_bps": row.processing_fee_bps}
    row.activation_fee = data.activation_fee
    row.processing_fee_bps = data.processing_fee_bps
    row.updated_by_id = admin.id
    audit.record(
        db,
        action="platform_settings_updated",
        description=(
            f"Activation fee {data.activation_fee} KZT, "
            f"processing fee {data.processing_fee_bps / 100:g} %"
        ),
        actor=admin,
        entity_type="platform_settings",
        data={"before": before, "after": data.model_dump()},
    )
    db.commit()
    db.refresh(row)
    return row


def processing_fee(db: Session, amount: int) -> int:
    """Payment-processing charge on a ticket payment, deducted from the payout (SRS 3.3)."""
    return round(amount * get_platform_settings(db).processing_fee_bps / 10_000)


# ---------------------------------------------------------------- charges and refunds


def charge(
    db: Session,
    *,
    kind: PaymentKind,
    payer: User,
    event: Event,
    amount: int,
    outcome: SimulatedOutcome,
    order: Order | None = None,
    fee: int = 0,
) -> Payment:
    """Charge through the simulated provider and record the attempt, successful or not."""
    result = provider.charge(amount, outcome)
    payment = Payment(
        kind=kind,
        status=PaymentStatus.SUCCEEDED if result.succeeded else PaymentStatus.FAILED,
        user_id=payer.id,
        event_id=event.id,
        order_id=order.id if order else None,
        amount=amount,
        processing_fee=fee if result.succeeded else 0,
        provider=provider.PROVIDER,
        reference=result.reference,
        failure_reason=result.failure_reason,
    )
    db.add(payment)
    db.flush()
    return payment


def payment_declined(payment: Payment) -> AppError:
    return AppError(402, "payment_declined", payment.failure_reason or "The payment was declined")


def order_payment(db: Session, order: Order) -> Payment | None:
    """The successful payment of an order, if it was paid."""
    return db.scalar(
        select(Payment).where(
            Payment.order_id == order.id,
            Payment.kind == PaymentKind.ORDER,
            Payment.status == PaymentStatus.SUCCEEDED,
        )
    )


def latest_order_payment(db: Session, order: Order) -> Payment | None:
    """The last payment attempt: the successful one once paid, else the latest decline."""
    return db.scalar(
        select(Payment)
        .where(Payment.order_id == order.id, Payment.kind == PaymentKind.ORDER)
        .order_by(Payment.created_at.desc())
        .limit(1)
    )


def order_refund(db: Session, order: Order) -> Refund | None:
    return db.scalar(select(Refund).where(Refund.order_id == order.id))


def refund_payment(
    db: Session, order: Order, payment: Payment, actor: User, reason: str | None
) -> Refund:
    """Return the full amount of `payment` to the buyer and record the refund."""
    refund = Refund(
        order_id=order.id,
        payment_id=payment.id,
        event_id=order.event_id,
        amount=payment.amount,
        currency=payment.currency,
        provider=provider.PROVIDER,
        reference=provider.refund(payment.amount),
        reason=reason,
        created_by_id=actor.id,
    )
    db.add(refund)
    db.flush()
    return refund


# ---------------------------------------------------------------- paid sales gate


def ensure_paid_sales_open(event: Event) -> None:
    """Paid tickets are sold only while the event's paid sales are active (SRS 4.5)."""
    activation = event.paid_sales
    if activation is not None and activation.status == PaidSalesStatus.SUSPENDED:
        raise conflict("paid_sales_suspended", "Paid ticket sales for this event are suspended")
    if activation is None or not activation.is_active:
        raise conflict("paid_sales_inactive", "Paid tickets for this event are not on sale yet")


def _has_paid_ticket_type(event: Event) -> bool:
    return any(t.price > 0 for t in event.ticket_types)


def _checklist(event: Event, account: PayoutAccount | None) -> ActivationChecklist:
    activation = event.paid_sales
    return ActivationChecklist(
        paid_ticket_type=_has_paid_ticket_type(event),
        identity_verified=(
            event.organizer.email_verified_at is not None
            and account is not None
            and account.verified_at is not None
        ),
        payout_account=account is not None,
        terms_accepted=activation is not None and activation.terms_accepted_at is not None,
        fee_paid=activation is not None and activation.activated_at is not None,
    )


def paid_sales_out(db: Session, event: Event) -> PaidSalesOut:
    activation = event.paid_sales
    fee_payment = activation.fee_payment if activation else None
    return PaidSalesOut(
        event_id=event.id,
        status=activation.status if activation else PaidSalesStatus.NOT_ACTIVATED,
        fee_amount=(
            activation.fee_amount
            if activation and activation.activated_at
            else get_platform_settings(db).activation_fee
        ),
        checklist=_checklist(event, db.get(PayoutAccount, event.organizer_id)),
        activated_at=activation.activated_at if activation else None,
        suspended_at=activation.suspended_at if activation else None,
        suspended_reason=activation.suspended_reason if activation else None,
        fee_payment=payment_out(fee_payment) if fee_payment else None,
    )


def activate_paid_sales(
    db: Session, event: Event, user: User, *, accept_terms: bool, outcome: SimulatedOutcome
) -> PaidSalesActivation:
    """Run the SRS 3.2 checklist for one event and charge its activation fee.

    The caller must hold the event lock, so two activations of one event cannot both charge."""
    activation = event.paid_sales
    if activation is not None and activation.status != PaidSalesStatus.NOT_ACTIVATED:
        raise conflict("already_activated", "Paid sales were already activated for this event")
    if not _has_paid_ticket_type(event):
        raise conflict("no_paid_ticket_type", "Add a ticket type with a price first")
    checklist = _checklist(event, db.get(PayoutAccount, event.organizer_id))
    if not (checklist.identity_verified and checklist.payout_account):
        raise conflict("payout_account_required", "Complete identity and payout verification first")
    if not accept_terms:
        raise unprocessable("terms_not_accepted", "Accept the paid-event terms to continue")

    fee = get_platform_settings(db).activation_fee
    now = utcnow()
    if activation is None:
        # Through the relationship, so event.paid_sales is current right away.
        activation = PaidSalesActivation(event=event, fee_amount=fee)
        db.add(activation)
        db.flush()
    activation.fee_amount = fee
    activation.terms_accepted_at = now
    if fee > 0:
        payment = charge(
            db,
            kind=PaymentKind.ACTIVATION_FEE,
            payer=user,
            event=event,
            amount=fee,
            outcome=outcome,
        )
        if payment.status == PaymentStatus.FAILED:
            audit.record(
                db,
                action="payment_failed",
                description=f"Activation fee of {fee} KZT declined ({payment.reference})",
                actor=user,
                event_id=event.id,
                entity_type="payment",
                entity_id=payment.id,
            )
            notify(
                db,
                user,
                "payment_failed",
                event=event.title,
                amount=fee,
                link=_manage_url(event),
                data={"event_id": str(event.id), "payment_id": str(payment.id)},
            )
            # Keep the declined attempt (SRS 4.12 monitors payment failures).
            db.commit()
            raise payment_declined(payment)
        activation.fee_payment_id = payment.id
    activation.activated_at = now
    audit.record(
        db,
        action="paid_sales_activated",
        description=f"Paid sales activated; activation fee {fee} KZT (simulated)",
        actor=user,
        event_id=event.id,
        entity_type="paid_sales_activation",
        entity_id=activation.id,
    )
    notify(
        db,
        event.organizer,
        "paid_sales_activated",
        event=event.title,
        link=_manage_url(event),
        data={"event_id": str(event.id)},
    )
    db.commit()
    return activation


def suspend_paid_sales(db: Session, event: Event, admin: User, reason: str) -> PaidSalesActivation:
    activation = event.paid_sales
    if activation is None or activation.status != PaidSalesStatus.ACTIVE:
        raise conflict("paid_sales_not_active", "Paid sales are not active for this event")
    activation.suspended_at = utcnow()
    activation.suspended_reason = reason
    activation.suspended_by_id = admin.id
    audit.record(
        db,
        action="paid_sales_suspended",
        description=f"Paid sales suspended: {reason}",
        actor=admin,
        event_id=event.id,
        entity_type="paid_sales_activation",
        entity_id=activation.id,
    )
    notify(
        db,
        event.organizer,
        "paid_sales_suspended",
        event=event.title,
        reason=reason,
        link=_manage_url(event),
        data={"event_id": str(event.id)},
    )
    db.commit()
    return activation


def resume_paid_sales(db: Session, event: Event, admin: User) -> PaidSalesActivation:
    activation = event.paid_sales
    if activation is None or activation.status != PaidSalesStatus.SUSPENDED:
        raise conflict("paid_sales_not_suspended", "Paid sales are not suspended for this event")
    activation.suspended_at = None
    activation.suspended_reason = None
    activation.suspended_by_id = None
    audit.record(
        db,
        action="paid_sales_resumed",
        description="Paid sales resumed",
        actor=admin,
        event_id=event.id,
        entity_type="paid_sales_activation",
        entity_id=activation.id,
    )
    db.commit()
    return activation


def _manage_url(event: Event) -> str:
    """The organizer's paid sales tab for this event."""
    return f"{settings.web_base_url}/organizer/events/{event.id}/paid-sales"


# ---------------------------------------------------------------- payout account


def _mask(value: str, visible: int = 4) -> str:
    return "•" * max(len(value) - visible, 0) + value[-visible:]


def payout_account_out(account: PayoutAccount) -> PayoutAccountOut:
    return PayoutAccountOut(
        legal_name=account.legal_name,
        tax_id_masked=_mask(account.tax_id),
        bank_name=account.bank_name,
        iban_masked=account.iban[:4] + _mask(account.iban[4:]),
        verified_at=account.verified_at,
        updated_at=account.updated_at,
    )


def upsert_payout_account(db: Session, user: User, data: PayoutAccountIn) -> PayoutAccount:
    """Save payout details. Verification is simulated: valid details are verified at once."""
    account = db.get(PayoutAccount, user.id)
    created = account is None
    if account is None:
        account = PayoutAccount(user_id=user.id)
        db.add(account)
    for field, value in data.model_dump().items():
        setattr(account, field, value)
    account.verified_at = utcnow()
    audit.record(
        db,
        action="payout_account_updated",
        description="Payout account " + ("registered" if created else "updated") + " (simulated)",
        actor=user,
        entity_type="payout_account",
        data={"bank_name": data.bank_name, "iban_last4": data.iban[-4:]},
    )
    notify(
        db,
        user,
        "payout_account_verified",
        bank=data.bank_name,
        link=f"{settings.web_base_url}/organizer/profile",
    )
    db.commit()
    db.refresh(account)
    return account


# ---------------------------------------------------------------- serialization


def payment_out(payment: Payment) -> PaymentOut:
    return PaymentOut(
        id=payment.id,
        kind=payment.kind,
        status=payment.status,
        amount=payment.amount,
        processing_fee=payment.processing_fee,
        currency=payment.currency,
        provider=payment.provider,
        reference=payment.reference,
        failure_reason=payment.failure_reason,
        created_at=payment.created_at,
    )


def order_payment_out(payment: Payment) -> OrderPaymentOut:
    return OrderPaymentOut(
        status=payment.status,
        amount=payment.amount,
        currency=payment.currency,
        reference=payment.reference,
        created_at=payment.created_at,
    )


def refund_out(refund: Refund) -> RefundOut:
    return RefundOut(
        id=refund.id,
        order_id=refund.order_id,
        amount=refund.amount,
        currency=refund.currency,
        reference=refund.reference,
        reason=refund.reason,
        created_at=refund.created_at,
    )
