import logging
import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from enum import StrEnum

from sqlalchemy import DateTime, Enum, create_engine, event, func
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from app.core.config import settings

logger = logging.getLogger(__name__)

engine = create_engine(settings.database_url, pool_pre_ping=True)
SessionLocal = sessionmaker(engine, expire_on_commit=False)


def utcnow() -> datetime:
    return datetime.now(UTC)


def str_enum(enum_cls: type[StrEnum]) -> Enum:
    """Store enums as plain strings so adding values never needs a type migration."""
    return Enum(
        enum_cls,
        native_enum=False,
        length=32,
        values_callable=lambda members: [m.value for m in members],
    )


class Base(DeclarativeBase):
    type_annotation_map = {datetime: DateTime(timezone=True)}


class IdMixin:
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=utcnow)


def get_db() -> Iterator[Session]:
    with SessionLocal() as db:
        yield db


def run_after_commit(db: Session, callback: Callable[[], None]) -> None:
    """Run callback (e.g. enqueue a Celery task) only once the transaction is committed."""
    db.info.setdefault("after_commit", []).append(callback)


@event.listens_for(Session, "after_commit")
def _run_after_commit_callbacks(session: Session) -> None:
    # The data is already committed: a failing side effect (e.g. Redis down while queueing an
    # email) is logged instead of surfacing as an error that would make the client retry.
    for callback in session.info.pop("after_commit", []):
        try:
            callback()
        except Exception:
            logger.exception("After-commit callback failed")


@event.listens_for(Session, "after_rollback")
def _drop_after_commit_callbacks(session: Session) -> None:
    session.info.pop("after_commit", None)
