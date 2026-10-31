import uuid
from typing import Literal

from fastapi import APIRouter, status
from sqlalchemy import select

from app.core.deps import DB, CurrentUser, Paging
from app.core.schemas import Page, paginate
from app.models import CaseKind, CaseStatus, SupportCase
from app.modules.support import service
from app.modules.support.schemas import (
    CaseDetailOut,
    CaseIn,
    CaseOut,
    CaseUpdate,
    MessageIn,
    MessageOut,
)

router = APIRouter(prefix="/support/cases", tags=["support"])


def _detail(case: SupportCase, user) -> CaseDetailOut:
    return CaseDetailOut(
        **service.case_out(case, user).model_dump(),
        messages=[service.message_out(m) for m in case.messages],
    )


@router.post("", response_model=CaseDetailOut, status_code=status.HTTP_201_CREATED)
def open_case(data: CaseIn, user: CurrentUser, db: DB) -> CaseDetailOut:
    return _detail(service.open_case(db, user, data), user)


@router.get("", response_model=Page[CaseOut])
def list_cases(
    user: CurrentUser,
    db: DB,
    paging: Paging,
    scope: Literal["all", "mine", "handling"] = "all",
    case_status: CaseStatus | None = None,
    kind: CaseKind | None = None,
    event_id: uuid.UUID | None = None,
    escalated: bool | None = None,
) -> Page[CaseOut]:
    """`mine`: cases I opened. `handling`: cases I can answer. `all`: both."""
    stmt = select(SupportCase).where(service.visible_cases_filter(user))
    if scope == "mine":
        stmt = stmt.where(SupportCase.requester_id == user.id)
    elif scope == "handling":
        stmt = stmt.where(SupportCase.requester_id != user.id)
    if case_status:
        stmt = stmt.where(SupportCase.status == case_status)
    if kind:
        stmt = stmt.where(SupportCase.kind == kind)
    if event_id:
        stmt = stmt.where(SupportCase.event_id == event_id)
    if escalated is not None:
        stmt = stmt.where(SupportCase.escalated.is_(escalated))
    stmt = stmt.order_by(SupportCase.last_message_at.desc())
    cases, total = paginate(db, stmt, paging.limit, paging.offset)
    return Page(
        items=[service.case_out(c, user) for c in cases],
        total=total,
        limit=paging.limit,
        offset=paging.offset,
    )


@router.get("/{case_id}", response_model=CaseDetailOut)
def get_case(case_id: uuid.UUID, user: CurrentUser, db: DB) -> CaseDetailOut:
    return _detail(service.get_case(db, case_id, user), user)


@router.post("/{case_id}/messages", response_model=MessageOut, status_code=201)
def post_message(case_id: uuid.UUID, data: MessageIn, user: CurrentUser, db: DB) -> MessageOut:
    case = service.get_case(db, case_id, user)
    return service.message_out(service.add_message(db, case, user, data.body))


@router.patch("/{case_id}", response_model=CaseDetailOut)
def update_case(case_id: uuid.UUID, data: CaseUpdate, user: CurrentUser, db: DB) -> CaseDetailOut:
    case = service.get_case(db, case_id, user)
    return _detail(service.update_case(db, case, user, data), user)
