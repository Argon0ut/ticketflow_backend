import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import ARRAY, Boolean, ForeignKey, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base, IdMixin, TimestampMixin, str_enum


class Role(StrEnum):
    ATTENDEE = "attendee"
    ORGANIZER = "organizer"
    PLATFORM_ADMIN = "platform_admin"
    # Not stored: derived from staff assignments when a user is serialized.
    EVENT_ADMIN = "event_admin"


class Locale(StrEnum):
    KK = "kk"
    RU = "ru"
    EN = "en"


class User(IdMixin, TimestampMixin, Base):
    __tablename__ = "users"

    email: Mapped[str] = mapped_column(String(320), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    full_name: Mapped[str] = mapped_column(String(200))
    phone: Mapped[str | None] = mapped_column(String(32))
    locale: Mapped[Locale] = mapped_column(str_enum(Locale), default=Locale.RU)
    roles: Mapped[list[str]] = mapped_column(
        ARRAY(String(32)), default=lambda: [Role.ATTENDEE.value]
    )
    email_verified_at: Mapped[datetime | None]
    is_suspended: Mapped[bool] = mapped_column(Boolean, default=False)
    suspended_reason: Mapped[str | None] = mapped_column(Text)

    organizer_profile: Mapped["OrganizerProfile | None"] = relationship(back_populates="user")

    def has_role(self, role: Role) -> bool:
        return role.value in self.roles

    @property
    def is_platform_admin(self) -> bool:
        return self.has_role(Role.PLATFORM_ADMIN)

    @property
    def is_organizer(self) -> bool:
        return self.has_role(Role.ORGANIZER)

    def add_role(self, role: Role) -> None:
        if role.value not in self.roles:
            self.roles = [*self.roles, role.value]


class OrganizerProfile(TimestampMixin, Base):
    __tablename__ = "organizer_profiles"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    display_name: Mapped[str] = mapped_column(String(200))
    contact_email: Mapped[str] = mapped_column(String(320))
    contact_phone: Mapped[str | None] = mapped_column(String(32))
    website: Mapped[str | None] = mapped_column(String(500))
    description: Mapped[str | None] = mapped_column(Text)

    user: Mapped[User] = relationship(back_populates="organizer_profile")


class AuthSession(IdMixin, Base):
    __tablename__ = "auth_sessions"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    refresh_token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    user_agent: Mapped[str | None] = mapped_column(String(500))
    expires_at: Mapped[datetime]
    revoked_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())

    user: Mapped[User] = relationship()


class TokenPurpose(StrEnum):
    VERIFY_EMAIL = "verify_email"
    RESET_PASSWORD = "reset_password"


class UserToken(IdMixin, Base):
    """Single-use emailed token (email verification, password reset). Only the hash is stored."""

    __tablename__ = "user_tokens"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    purpose: Mapped[TokenPurpose] = mapped_column(str_enum(TokenPurpose))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[datetime]
    used_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())

    user: Mapped[User] = relationship()
