"""Management commands.

python -m app.cli create-admin EMAIL PASSWORD "Full Name"
python -m app.cli seed            # demo data for local development
"""

import argparse
from datetime import timedelta

from sqlalchemy import select

from app.core.db import SessionLocal, utcnow
from app.core.security import hash_password
from app.models import (
    Event,
    EventCategory,
    EventStatus,
    OrganizerProfile,
    Role,
    StaffAssignment,
    TicketType,
    User,
)


def _user(db, email: str, password: str, name: str, roles: list[Role]) -> User:
    user = db.scalar(select(User).where(User.email == email))
    if user is None:
        user = User(email=email, password_hash=hash_password(password), full_name=name, roles=[])
        db.add(user)
    user.email_verified_at = user.email_verified_at or utcnow()
    for role in (Role.ATTENDEE, *roles):
        user.add_role(role)
    db.flush()
    return user


def create_admin(email: str, password: str, name: str) -> None:
    with SessionLocal() as db:
        _user(db, email.lower(), password, name, [Role.PLATFORM_ADMIN])
        db.commit()
    print(f"Platform admin {email} is ready")


def seed() -> None:
    password = "password123"
    with SessionLocal() as db:
        _user(db, "admin@biletflow.kz", password, "Platform Admin", [Role.PLATFORM_ADMIN])
        organizer = _user(
            db, "organizer@biletflow.kz", password, "Aigerim Organizer", [Role.ORGANIZER]
        )
        staff = _user(db, "staff@biletflow.kz", password, "Daniyar Staff", [])
        _user(db, "attendee@biletflow.kz", password, "Aruzhan Attendee", [])
        if db.get(OrganizerProfile, organizer.id) is None:
            db.add(
                OrganizerProfile(
                    user_id=organizer.id,
                    display_name="Almaty Tech Community",
                    contact_email="organizer@biletflow.kz",
                )
            )
        if db.scalar(select(Event).where(Event.organizer_id == organizer.id)) is None:
            starts = (utcnow() + timedelta(days=14)).replace(
                hour=13, minute=0, second=0, microsecond=0
            )
            event = Event(
                organizer_id=organizer.id,
                title="Almaty Developer Meetup",
                description="Talks and networking for software engineers.",
                category=EventCategory.MEETUP,
                venue_name="SmArt.Point",
                venue_address="Dostyk Ave 136",
                venue_city="Almaty",
                starts_at=starts,
                ends_at=starts + timedelta(hours=3),
                timezone="Asia/Almaty",
                access_key="demo-access-key",
                status=EventStatus.PUBLISHED,
                published_at=utcnow(),
                capacity=150,
            )
            db.add(event)
            db.flush()
            db.add_all(
                [
                    TicketType(
                        event_id=event.id, name="General admission", quantity=120, sort_order=0
                    ),
                    TicketType(event_id=event.id, name="Student", quantity=30, sort_order=1),
                    StaffAssignment(
                        event_id=event.id, user_id=organizer.id, can_undo_check_in=True
                    ),
                    StaffAssignment(event_id=event.id, user_id=staff.id, can_undo_check_in=False),
                ]
            )
        db.commit()
    print(f"Seeded demo accounts (password: {password}):")
    for email in ("admin", "organizer", "staff", "attendee"):
        print(f"  {email}@biletflow.kz")


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    commands = parser.add_subparsers(dest="command", required=True)
    admin = commands.add_parser("create-admin", help="create or promote a platform admin")
    admin.add_argument("email")
    admin.add_argument("password")
    admin.add_argument("full_name")
    commands.add_parser("seed", help="load demo data")
    args = parser.parse_args()
    if args.command == "create-admin":
        create_admin(args.email, args.password, args.full_name)
    else:
        seed()


if __name__ == "__main__":
    main()
