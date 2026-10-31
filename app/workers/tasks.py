import smtplib
import uuid

from app.core.db import SessionLocal
from app.core.email import Attachment, OutgoingEmail, send_email
from app.models import Notification, Order, User
from app.modules.notifications.templates import render
from app.workers.celery_app import celery_app

RETRY = {"autoretry_for": (OSError, smtplib.SMTPException), "retry_backoff": True, "max_retries": 5}


@celery_app.task(**RETRY)
def send_email_task(to: str, subject: str, body: str) -> None:
    send_email(OutgoingEmail(to=to, subject=subject, body=body))


@celery_app.task(**RETRY)
def send_notification_email(notification_id: str) -> None:
    with SessionLocal() as db:
        notification = db.get(Notification, uuid.UUID(notification_id))
        if notification is None:
            return
        user = db.get(User, notification.user_id)
        body = notification.body
        if notification.link and notification.link not in body:
            body = f"{body}\n\n{notification.link}"
        send_email(OutgoingEmail(to=user.email, subject=notification.title, body=body))


@celery_app.task(**RETRY)
def send_order_tickets(order_id: str, link: str) -> None:
    """Email the confirmation with one print-ready PDF holding all tickets of the order."""
    from app.modules.tickets.rendering import tickets_pdf

    with SessionLocal() as db:
        order = db.get(Order, uuid.UUID(order_id))
        if order is None:
            return
        user = order.user
        subject, body = render(
            "order_confirmed",
            user.locale,
            event=order.event.title,
            count=len(order.tickets),
            link=link,
        )
        pdf = tickets_pdf(order.tickets, str(user.locale))
        send_email(
            OutgoingEmail(
                to=user.email,
                subject=subject,
                body=body,
                attachments=[Attachment(f"biletflow-tickets-{order.id}.pdf", pdf)],
            )
        )
