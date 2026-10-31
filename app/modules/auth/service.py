from datetime import timedelta

from sqlalchemy import exists, select, update
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.db import utcnow
from app.core.errors import AppError, conflict
from app.core.security import (
    create_access_token,
    hash_password,
    hash_token,
    random_token,
    verify_password,
)
from app.models import AuthSession, Role, StaffAssignment, TokenPurpose, User, UserToken
from app.modules.auth.schemas import RegisterIn, SessionOut, UserOut
from app.modules.notifications.service import send_direct_email


def normalize_email(email: str) -> str:
    return email.strip().lower()


def user_out(db: Session, user: User) -> UserOut:
    roles = list(user.roles)
    has_assignment = db.scalar(select(exists().where(StaffAssignment.user_id == user.id)))
    if has_assignment and Role.EVENT_ADMIN.value not in roles:
        roles.append(Role.EVENT_ADMIN.value)
    return UserOut(
        id=user.id,
        email=user.email,
        full_name=user.full_name,
        phone=user.phone,
        locale=user.locale,
        roles=roles,
        email_verified=user.email_verified_at is not None,
        created_at=user.created_at,
    )


def _issue_email_token(db: Session, user: User, purpose: TokenPurpose) -> str:
    token = random_token()
    db.add(
        UserToken(
            user_id=user.id,
            purpose=purpose,
            token_hash=hash_token(token),
            expires_at=utcnow() + timedelta(hours=settings.email_token_ttl_hours),
        )
    )
    return token


def send_verification_email(db: Session, user: User) -> None:
    token = _issue_email_token(db, user, TokenPurpose.VERIFY_EMAIL)
    link = f"{settings.web_base_url}/verify-email?token={token}"
    send_direct_email(db, user.email, "verify_email", user.locale, name=user.full_name, link=link)


def register(db: Session, data: RegisterIn) -> User:
    email = normalize_email(data.email)
    if db.scalar(select(exists().where(User.email == email))):
        raise conflict("email_taken", "An account with this email already exists")
    user = User(
        email=email,
        password_hash=hash_password(data.password),
        full_name=data.full_name.strip(),
        phone=data.phone,
        locale=data.locale,
        roles=[Role.ATTENDEE.value],
    )
    db.add(user)
    db.flush()
    send_verification_email(db, user)
    db.commit()
    return user


def _consume_email_token(db: Session, token: str, purpose: TokenPurpose) -> User:
    row = db.scalar(
        select(UserToken)
        .where(UserToken.token_hash == hash_token(token), UserToken.purpose == purpose)
        .with_for_update()
    )
    if row is None or row.used_at is not None or row.expires_at <= utcnow():
        raise AppError(400, "invalid_token", "This link is invalid or has expired")
    row.used_at = utcnow()
    return row.user


def verify_email(db: Session, token: str) -> User:
    user = _consume_email_token(db, token, TokenPurpose.VERIFY_EMAIL)
    if user.email_verified_at is None:
        user.email_verified_at = utcnow()
    db.commit()
    return user


def _create_session(db: Session, user: User, user_agent: str | None) -> SessionOut:
    refresh_token = random_token()
    session = AuthSession(
        user_id=user.id,
        refresh_token_hash=hash_token(refresh_token),
        user_agent=(user_agent or "")[:500] or None,
        expires_at=utcnow() + timedelta(days=settings.refresh_token_ttl_days),
    )
    db.add(session)
    db.flush()
    access_token, expires_at = create_access_token(user.id, session.id)
    db.commit()
    return SessionOut(
        access_token=access_token,
        refresh_token=refresh_token,
        expires_at=expires_at,
        user=user_out(db, user),
    )


def login(db: Session, email: str, password: str, user_agent: str | None) -> SessionOut:
    user = db.scalar(select(User).where(User.email == normalize_email(email)))
    if user is None or not verify_password(password, user.password_hash):
        raise AppError(401, "invalid_credentials", "Wrong email or password")
    if user.is_suspended:
        raise AppError(403, "account_suspended", "This account is suspended")
    return _create_session(db, user, user_agent)


def refresh(db: Session, refresh_token: str, user_agent: str | None) -> SessionOut:
    """Rotate the refresh token: the old session ends and a new one starts."""
    session = db.scalar(
        select(AuthSession)
        .where(AuthSession.refresh_token_hash == hash_token(refresh_token))
        .with_for_update()
    )
    if session is None or session.revoked_at is not None or session.expires_at <= utcnow():
        raise AppError(401, "unauthorized", "Session has ended")
    if session.user.is_suspended:
        raise AppError(401, "unauthorized", "Account is suspended")
    session.revoked_at = utcnow()
    return _create_session(db, session.user, user_agent)


def logout(db: Session, session_id) -> None:
    db.execute(
        update(AuthSession)
        .where(AuthSession.id == session_id, AuthSession.revoked_at.is_(None))
        .values(revoked_at=utcnow())
    )
    db.commit()


def revoke_all_sessions(db: Session, user: User) -> None:
    db.execute(
        update(AuthSession)
        .where(AuthSession.user_id == user.id, AuthSession.revoked_at.is_(None))
        .values(revoked_at=utcnow())
    )


def request_password_reset(db: Session, email: str) -> None:
    # Same response whether or not the account exists, to avoid leaking accounts.
    user = db.scalar(select(User).where(User.email == normalize_email(email)))
    if user is None or user.is_suspended:
        return
    token = _issue_email_token(db, user, TokenPurpose.RESET_PASSWORD)
    link = f"{settings.web_base_url}/reset-password?token={token}"
    send_direct_email(db, user.email, "password_reset", user.locale, link=link)
    db.commit()


def reset_password(db: Session, token: str, new_password: str) -> None:
    user = _consume_email_token(db, token, TokenPurpose.RESET_PASSWORD)
    db.execute(
        update(UserToken)
        .where(
            UserToken.user_id == user.id,
            UserToken.purpose == TokenPurpose.RESET_PASSWORD,
            UserToken.used_at.is_(None),
        )
        .values(used_at=utcnow())
    )
    user.password_hash = hash_password(new_password)
    revoke_all_sessions(db, user)
    db.commit()


def change_password(db: Session, user: User, current: str, new: str, keep_session) -> None:
    if not verify_password(current, user.password_hash):
        raise AppError(400, "invalid_credentials", "Current password is wrong")
    user.password_hash = hash_password(new)
    db.execute(
        update(AuthSession)
        .where(
            AuthSession.user_id == user.id,
            AuthSession.revoked_at.is_(None),
            AuthSession.id != keep_session,
        )
        .values(revoked_at=utcnow())
    )
    db.commit()
