import uuid

from fastapi import APIRouter, Response
from sqlalchemy import String, cast, or_, select

from app.core.csv_export import csv_response
from app.core.deps import DB, AdminUser, CurrentUser, OrganizerUser, Paging
from app.core.errors import not_found
from app.core.schemas import Page, paginate
from app.models import (
    Event,
    PaidSalesActivation,
    PaidSalesStatus,
    Payment,
    PaymentKind,
    PaymentStatus,
    PayoutAccount,
    Refund,
    User,
)
from app.modules.events.service import ensure_editable, get_event, get_managed_event
from app.modules.payments import service
from app.modules.payments.schemas import (
    ActivateIn,
    AdminPaidSalesOut,
    AdminPaymentOut,
    AdminRefundOut,
    PaidSalesOut,
    PayoutAccountIn,
    PayoutAccountOut,
    PlatformSettingsIn,
    PlatformSettingsOut,
    SuspendPaidSalesIn,
)

organizer_router = APIRouter(
    prefix="/organizer/events/{event_id}/paid-sales", tags=["paid sales activation"]
)
me_router = APIRouter(prefix="/me/payout-account", tags=["organizer profile"])
admin_router = APIRouter(prefix="/admin", tags=["platform admin"])


# ---------------------------------------------------------------- organizer


@organizer_router.get("", response_model=PaidSalesOut)
def paid_sales(event_id: uuid.UUID, user: CurrentUser, db: DB) -> PaidSalesOut:
    """The activation checklist and status for one event (SRS 4.5)."""
    return service.paid_sales_out(db, get_managed_event(db, event_id, user))


@organizer_router.post("/activate", response_model=PaidSalesOut)
def activate_paid_sales(
    event_id: uuid.UUID, data: ActivateIn, user: CurrentUser, db: DB
) -> PaidSalesOut:
    """Accept the terms and pay the simulated activation fee. Declines answer 402."""
    event = get_managed_event(db, event_id, user, lock=True)
    ensure_editable(event)
    service.activate_paid_sales(
        db, event, user, accept_terms=data.accept_terms, outcome=data.outcome
    )
    return service.paid_sales_out(db, event)


@me_router.get("", response_model=PayoutAccountOut)
def get_payout_account(user: CurrentUser, db: DB) -> PayoutAccountOut:
    account = db.get(PayoutAccount, user.id)
    if account is None:
        raise not_found("Payout account")
    return service.payout_account_out(account)


@me_router.put("", response_model=PayoutAccountOut)
def put_payout_account(data: PayoutAccountIn, user: OrganizerUser, db: DB) -> PayoutAccountOut:
    """Register or replace payout details; verification is simulated and immediate."""
    return service.payout_account_out(service.upsert_payout_account(db, user, data))


# ---------------------------------------------------------------- platform admin


@admin_router.get("/settings", response_model=PlatformSettingsOut)
def get_settings(_: AdminUser, db: DB) -> PlatformSettingsOut:
    return service.platform_settings_out(service.get_platform_settings(db))


@admin_router.put("/settings", response_model=PlatformSettingsOut)
def put_settings(data: PlatformSettingsIn, admin: AdminUser, db: DB) -> PlatformSettingsOut:
    """Activation fee and processing fee. Changes apply to future activations and payments."""
    return service.platform_settings_out(service.update_platform_settings(db, admin, data))


def _admin_paid_sales(db: DB, activation: PaidSalesActivation) -> AdminPaidSalesOut:
    event = activation.event
    return AdminPaidSalesOut(
        **service.paid_sales_out(db, event).model_dump(),
        event_title=event.title,
        organizer_email=event.organizer.email,
        created_at=activation.created_at,
    )


@admin_router.get("/activations", response_model=Page[AdminPaidSalesOut])
def list_activations(
    _: AdminUser, db: DB, paging: Paging, status: PaidSalesStatus | None = None
) -> Page[AdminPaidSalesOut]:
    """Paid-sales activation records (SRS 4.12)."""
    stmt = select(PaidSalesActivation)
    match status:
        case PaidSalesStatus.ACTIVE:
            stmt = stmt.where(
                PaidSalesActivation.activated_at.is_not(None),
                PaidSalesActivation.suspended_at.is_(None),
            )
        case PaidSalesStatus.SUSPENDED:
            stmt = stmt.where(PaidSalesActivation.suspended_at.is_not(None))
        case PaidSalesStatus.NOT_ACTIVATED:
            stmt = stmt.where(PaidSalesActivation.activated_at.is_(None))
    rows, total = paginate(
        db, stmt.order_by(PaidSalesActivation.created_at.desc()), paging.limit, paging.offset
    )
    return Page(
        items=[_admin_paid_sales(db, a) for a in rows],
        total=total,
        limit=paging.limit,
        offset=paging.offset,
    )


@admin_router.post("/events/{event_id}/paid-sales/suspend", response_model=PaidSalesOut)
def suspend_paid_sales(
    event_id: uuid.UUID, data: SuspendPaidSalesIn, admin: AdminUser, db: DB
) -> PaidSalesOut:
    """Stop paid sales on suspected fraud or a policy violation; free tickets stay available."""
    event = get_event(db, event_id, lock=True)
    service.suspend_paid_sales(db, event, admin, data.reason)
    return service.paid_sales_out(db, event)


@admin_router.post("/events/{event_id}/paid-sales/resume", response_model=PaidSalesOut)
def resume_paid_sales(event_id: uuid.UUID, admin: AdminUser, db: DB) -> PaidSalesOut:
    event = get_event(db, event_id, lock=True)
    service.resume_paid_sales(db, event, admin)
    return service.paid_sales_out(db, event)


def _payments_query(q: str | None, status: PaymentStatus | None, kind: PaymentKind | None):
    stmt = (
        select(Payment)
        .join(User, User.id == Payment.user_id)
        .join(Event, Event.id == Payment.event_id)
    )
    if q:
        pattern = f"%{q.strip()}%"
        stmt = stmt.where(
            or_(
                User.email.ilike(pattern),
                Event.title.ilike(pattern),
                Payment.reference.ilike(pattern),
                cast(Payment.order_id, String).ilike(f"{q.strip()}%"),
            )
        )
    if status:
        stmt = stmt.where(Payment.status == status)
    if kind:
        stmt = stmt.where(Payment.kind == kind)
    return stmt.order_by(Payment.created_at.desc(), Payment.id)


def _admin_payment(payment: Payment) -> AdminPaymentOut:
    return AdminPaymentOut(
        **service.payment_out(payment).model_dump(),
        event_id=payment.event_id,
        event_title=payment.event.title,
        order_id=payment.order_id,
        payer_email=payment.user.email,
    )


@admin_router.get("/payments", response_model=Page[AdminPaymentOut])
def list_payments(
    _: AdminUser,
    db: DB,
    paging: Paging,
    q: str | None = None,
    status: PaymentStatus | None = None,
    kind: PaymentKind | None = None,
) -> Page[AdminPaymentOut]:
    """All simulated payment attempts; filter by status=failed to monitor failures."""
    rows, total = paginate(db, _payments_query(q, status, kind), paging.limit, paging.offset)
    return Page(
        items=[_admin_payment(p) for p in rows],
        total=total,
        limit=paging.limit,
        offset=paging.offset,
    )


@admin_router.get("/refunds", response_model=Page[AdminRefundOut])
def list_refunds(_: AdminUser, db: DB, paging: Paging) -> Page[AdminRefundOut]:
    stmt = select(Refund).order_by(Refund.created_at.desc(), Refund.id)
    rows, total = paginate(db, stmt, paging.limit, paging.offset)
    return Page(
        items=[
            AdminRefundOut(
                **service.refund_out(r).model_dump(),
                event_id=r.event_id,
                event_title=r.event.title,
                refunded_by=r.created_by.email,
            )
            for r in rows
        ],
        total=total,
        limit=paging.limit,
        offset=paging.offset,
    )


@admin_router.get("/exports/payments.csv")
def export_payments(_: AdminUser, db: DB) -> Response:
    payments = db.scalars(_payments_query(None, None, None))
    return csv_response(
        "payments.csv",
        [
            "payment_id",
            "created_at",
            "kind",
            "status",
            "amount_kzt",
            "processing_fee_kzt",
            "reference",
            "provider",
            "event",
            "order_id",
            "payer_email",
            "failure_reason",
        ],
        (
            [
                p.id,
                p.created_at.isoformat(),
                p.kind,
                p.status,
                p.amount,
                p.processing_fee,
                p.reference,
                # Simulated provider name keeps the export from passing as real transactions.
                p.provider,
                p.event.title,
                p.order_id or "",
                p.user.email,
                p.failure_reason or "",
            ]
            for p in payments
        ),
    )
