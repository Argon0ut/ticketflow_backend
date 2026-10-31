import uuid
from datetime import datetime

from fastapi import APIRouter
from pydantic import BaseModel, EmailStr, Field

from app.core.deps import DB, CurrentUser, VerifiedUser
from app.core.errors import not_found
from app.core.schemas import Schema
from app.models import OrganizerProfile, Role

router = APIRouter(prefix="/me/organizer-profile", tags=["organizer profile"])


class OrganizerProfileIn(BaseModel):
    display_name: str = Field(min_length=1, max_length=200)
    contact_email: EmailStr
    contact_phone: str | None = Field(default=None, max_length=32)
    website: str | None = Field(default=None, max_length=500)
    description: str | None = Field(default=None, max_length=5000)


class OrganizerProfileOut(Schema):
    user_id: uuid.UUID
    display_name: str
    contact_email: str
    contact_phone: str | None
    website: str | None
    description: str | None
    created_at: datetime
    updated_at: datetime


@router.get("", response_model=OrganizerProfileOut)
def get_profile(user: CurrentUser, db: DB) -> OrganizerProfile:
    profile = db.get(OrganizerProfile, user.id)
    if profile is None:
        raise not_found("Organizer profile")
    return profile


@router.put("", response_model=OrganizerProfileOut)
def upsert_profile(data: OrganizerProfileIn, user: VerifiedUser, db: DB) -> OrganizerProfile:
    """Create or update the profile. Creating it turns the account into an organizer."""
    profile = db.get(OrganizerProfile, user.id)
    if profile is None:
        profile = OrganizerProfile(user_id=user.id, **data.model_dump())
        db.add(profile)
        user.add_role(Role.ORGANIZER)
    else:
        for field, value in data.model_dump().items():
            setattr(profile, field, value)
    db.commit()
    db.refresh(profile)
    return profile
