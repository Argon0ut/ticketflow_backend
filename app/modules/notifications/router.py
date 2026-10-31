import uuid
from datetime import datetime

from fastapi import APIRouter, status
from sqlalchemy import func, select, update

from app.core.db import utcnow
from app.core.deps import DB, CurrentUser, Paging
from app.core.errors import not_found
from app.core.schemas import Page, Schema, paginate
from app.models import Notification

router = APIRouter(prefix="/notifications", tags=["notifications"])


class NotificationOut(Schema):
    id: uuid.UUID
    type: str
    title: str
    body: str
    link: str | None
    data: dict
    read_at: datetime | None
    created_at: datetime


class NotificationPage(Page[NotificationOut]):
    unread: int


@router.get("", response_model=NotificationPage)
def list_notifications(
    user: CurrentUser, db: DB, paging: Paging, unread_only: bool = False
) -> NotificationPage:
    stmt = select(Notification).where(Notification.user_id == user.id)
    if unread_only:
        stmt = stmt.where(Notification.read_at.is_(None))
    items, total = paginate(
        db, stmt.order_by(Notification.created_at.desc()), paging.limit, paging.offset
    )
    unread = db.scalar(
        select(func.count()).where(Notification.user_id == user.id, Notification.read_at.is_(None))
    )
    return NotificationPage(
        items=[NotificationOut.model_validate(n) for n in items],
        total=total,
        limit=paging.limit,
        offset=paging.offset,
        unread=unread or 0,
    )


@router.post("/{notification_id}/read", status_code=status.HTTP_204_NO_CONTENT)
def mark_read(notification_id: uuid.UUID, user: CurrentUser, db: DB) -> None:
    notification = db.get(Notification, notification_id)
    if notification is None or notification.user_id != user.id:
        raise not_found("Notification")
    notification.read_at = notification.read_at or utcnow()
    db.commit()


@router.post("/read-all", status_code=status.HTTP_204_NO_CONTENT)
def mark_all_read(user: CurrentUser, db: DB) -> None:
    db.execute(
        update(Notification)
        .where(Notification.user_id == user.id, Notification.read_at.is_(None))
        .values(read_at=utcnow())
    )
    db.commit()
