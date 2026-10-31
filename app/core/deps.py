import uuid
from typing import Annotated

from fastapi import Depends, Query, Request
from sqlalchemy.orm import Session

from app.core.db import get_db, utcnow
from app.core.errors import AppError
from app.core.security import decode_access_token
from app.models import AuthSession, Role, User

DB = Annotated[Session, Depends(get_db)]


def _unauthorized(message: str = "Authentication required") -> AppError:
    return AppError(401, "unauthorized", message)


def get_current_user(request: Request, db: DB) -> User:
    header = request.headers.get("Authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise _unauthorized()
    payload = decode_access_token(token)
    if payload is None:
        raise _unauthorized("Invalid or expired token")
    try:
        session_id = uuid.UUID(payload["sid"])
    except (KeyError, ValueError) as exc:
        raise _unauthorized("Invalid or expired token") from exc
    session = db.get(AuthSession, session_id)
    if session is None or session.revoked_at is not None or session.expires_at <= utcnow():
        raise _unauthorized("Session has ended")
    user = session.user
    if user.is_suspended:
        raise _unauthorized("Account is suspended")
    request.state.session_id = session.id
    return user


def get_optional_user(request: Request, db: DB) -> User | None:
    if not request.headers.get("Authorization"):
        return None
    return get_current_user(request, db)


CurrentUser = Annotated[User, Depends(get_current_user)]
OptionalUser = Annotated[User | None, Depends(get_optional_user)]


def require_verified(user: CurrentUser) -> User:
    if user.email_verified_at is None:
        raise AppError(403, "email_not_verified", "Verify your email address first")
    return user


def require_organizer(user: CurrentUser) -> User:
    if not (user.has_role(Role.ORGANIZER) or user.is_platform_admin):
        raise AppError(403, "forbidden_role", "Create an organizer profile first")
    return user


def require_platform_admin(user: CurrentUser) -> User:
    if not user.is_platform_admin:
        raise AppError(403, "forbidden_role", "Platform admin role required")
    return user


VerifiedUser = Annotated[User, Depends(require_verified)]
OrganizerUser = Annotated[User, Depends(require_organizer)]
AdminUser = Annotated[User, Depends(require_platform_admin)]


class Pagination:
    def __init__(
        self,
        limit: Annotated[int, Query(ge=1, le=100)] = 20,
        offset: Annotated[int, Query(ge=0)] = 0,
    ) -> None:
        self.limit = limit
        self.offset = offset


Paging = Annotated[Pagination, Depends()]
