import uuid
from typing import Any

from sqlalchemy.orm import Session

from app.models import AuditLog, User


def record(
    db: Session,
    *,
    action: str,
    description: str,
    actor: User | None,
    event_id: uuid.UUID | None = None,
    entity_type: str,
    entity_id: uuid.UUID | None = None,
    data: dict[str, Any] | None = None,
) -> None:
    """Add an audit entry to the caller's transaction so it commits with the action itself."""
    db.add(
        AuditLog(
            event_id=event_id,
            actor_id=actor.id if actor else None,
            action=action,
            description=description,
            entity_type=entity_type,
            entity_id=entity_id,
            data=data or {},
        )
    )
