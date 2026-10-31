from typing import Any

from sqlalchemy.orm import Session

from app.core.db import run_after_commit
from app.models import Notification, User
from app.modules.notifications.templates import render


def notify(
    db: Session,
    user: User,
    kind: str,
    *,
    link: str | None = None,
    data: dict[str, Any] | None = None,
    email: bool = True,
    **params: object,
) -> Notification:
    """Create an in-app notification and, after commit, email it in the user's language."""
    title, body = render(kind, user.locale, link=link or "", **params)
    notification = Notification(
        user_id=user.id, type=kind, title=title, body=body, link=link, data=data or {}
    )
    db.add(notification)
    db.flush()
    if email:
        from app.workers.tasks import send_notification_email

        notification_id = str(notification.id)
        run_after_commit(db, lambda: send_notification_email.delay(notification_id))
    return notification


def send_direct_email(db: Session, to: str, kind: str, locale: str, **params: object) -> None:
    """Email without an in-app notification (verification, password reset)."""
    from app.workers.tasks import send_email_task

    subject, body = render(kind, locale, **params)
    run_after_commit(db, lambda: send_email_task.delay(to, subject, body))
