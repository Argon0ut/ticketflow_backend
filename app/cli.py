"""Management commands.

python -m app.cli create-admin EMAIL PASSWORD "Full Name"
python -m app.cli seed            # demo data for local development
python -m app.cli last-qr         # newest paid ticket's QR payload, for manual check-in
"""

import argparse
from datetime import timedelta

from sqlalchemy import select

from app.core.db import SessionLocal, utcnow
from app.core.security import hash_password, random_token, ticket_qr_payload
from app.models import (
    Event,
    EventCategory,
    EventStatus,
    Order,
    OrganizerProfile,
    PaidSalesActivation,
    PaymentKind,
    PayoutAccount,
    Role,
    StaffAssignment,
    Ticket,
    TicketType,
    User,
)
from app.modules.payments import service as payments
from app.modules.payments.provider import SimulatedOutcome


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


def _upcoming(days: int, hour: int):
    return (utcnow() + timedelta(days=days)).replace(hour=hour, minute=0, second=0, microsecond=0)


def _seed_free_meetup(db, organizer: User, staff: User) -> None:
    if db.scalar(select(Event).where(Event.title == "Almaty Developer Meetup")) is not None:
        return
    starts = _upcoming(14, 13)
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
            TicketType(event_id=event.id, name="General admission", quantity=120, sort_order=0),
            TicketType(event_id=event.id, name="Student", quantity=30, sort_order=1),
            StaffAssignment(event_id=event.id, user_id=organizer.id, can_undo_check_in=True),
            StaffAssignment(event_id=event.id, user_id=staff.id, can_undo_check_in=False),
        ]
    )


def _seed_paid_concert(db, organizer: User, staff: User) -> None:
    """A paid event whose sales are already activated (simulated fee payment)."""
    if db.scalar(select(Event).where(Event.title == "Almaty Jazz Night")) is not None:
        return
    starts = _upcoming(21, 14)
    event = Event(
        organizer_id=organizer.id,
        title="Almaty Jazz Night",
        description="An evening of Kazakh and international jazz standards.",
        category=EventCategory.CONCERT,
        venue_name="Kazakh Philharmonic",
        venue_address="Kaldayakov St 35",
        venue_city="Almaty",
        starts_at=starts,
        ends_at=starts + timedelta(hours=3),
        timezone="Asia/Almaty",
        access_key="demo-jazz-key",
        status=EventStatus.PUBLISHED,
        published_at=utcnow(),
        capacity=300,
        refund_policy="Full refund on request until 48 hours before the concert.",
    )
    db.add(event)
    db.flush()
    db.add_all(
        [
            TicketType(event_id=event.id, name="Standard", price=8_000, quantity=250, sort_order=0),
            TicketType(event_id=event.id, name="VIP", price=15_000, quantity=50, sort_order=1),
            StaffAssignment(event_id=event.id, user_id=organizer.id, can_undo_check_in=True),
            StaffAssignment(event_id=event.id, user_id=staff.id, can_undo_check_in=False),
        ]
    )
    _activate_paid_sales(db, organizer, event)


def _activate_paid_sales(db, organizer: User, event: Event) -> None:
    """Pay the activation fee (simulated) so the event can sell paid tickets."""
    fee = payments.get_platform_settings(db).activation_fee
    payment = payments.charge(
        db,
        kind=PaymentKind.ACTIVATION_FEE,
        payer=organizer,
        event=event,
        amount=fee,
        outcome=SimulatedOutcome.APPROVE,
    )
    now = utcnow()
    db.add(
        PaidSalesActivation(
            event_id=event.id,
            fee_amount=fee,
            fee_payment_id=payment.id,
            terms_accepted_at=now,
            activated_at=now,
        )
    )


# Showcase events so the event list looks like a real ticket site: every category, several
# cities, free and paid. Times are UTC (Almaty is UTC+5). Ticket types: (name, price, quantity).
SHOWCASE = [
    (
        "Steppe Sound Festival",
        EventCategory.FESTIVAL,
        "Medeu",
        "Gornaya St 465",
        "Almaty",
        9,
        10,
        "Two stages of Kazakh indie, electronic and folk under the mountains.",
        [("Day pass", 12_000, 800), ("Weekend pass", 20_000, 400)],
    ),
    (
        "Astana Tech Summit 2026",
        EventCategory.CONFERENCE,
        "Astana Hub",
        "Mangilik El Ave 55/23",
        "Astana",
        12,
        4,
        "Product, AI and fintech talks from Central Asia's fastest-growing teams.",
        [("Standard", 25_000, 500), ("Startup", 10_000, 150)],
    ),
    (
        "Abai: The Musical",
        EventCategory.THEATRE,
        "Astana Opera",
        "Kunayev St 1",
        "Astana",
        6,
        14,
        "A new musical about the poet Abai Kunanbayuly, in Kazakh with Russian subtitles.",
        [("Stalls", 9_000, 300), ("Box", 18_000, 40)],
    ),
    (
        "Almaty City Cup Final",
        EventCategory.SPORTS,
        "Central Stadium",
        "Satpayev St 29/3",
        "Almaty",
        4,
        13,
        "The season's last match for the city cup.",
        [("Stand", 3_000, 2_000), ("Fan zone", 2_000, 1_000)],
    ),
    (
        "Python for Data Analysis",
        EventCategory.EDUCATION,
        "SDU Campus",
        "Abylai Khan St 1/1",
        "Kaskelen",
        5,
        5,
        "A hands-on weekend workshop: pandas, plotting and a real dataset from start to finish.",
        [("Workshop", 0, 60)],
    ),
    (
        "Nomad Art Biennale",
        EventCategory.EXHIBITION,
        "Kasteyev Museum",
        "Satpayev St 30A",
        "Almaty",
        3,
        5,
        "Contemporary artists from the five Central Asian states.",
        [("Entry", 2_500, 600), ("Guided tour", 5_000, 80)],
    ),
    (
        "Altyn Dala: Arena Tour",
        EventCategory.CONCERT,
        "Barys Arena",
        "Turan Ave 57",
        "Astana",
        25,
        14,
        "A pop arena tour with a full orchestra.",
        [("Fan zone", 30_000, 3_000), ("Seat", 22_000, 6_000), ("VIP", 60_000, 200)],
    ),
    (
        "Shymkent Founders Meetup",
        EventCategory.MEETUP,
        "Shymkent IT Park",
        "Tauke Khan Ave 5",
        "Shymkent",
        8,
        13,
        "Founders' stories, pitch feedback and tea.",
        [("Free entry", 0, 120)],
    ),
    (
        "Almaty Marathon",
        EventCategory.SPORTS,
        "Republic Square",
        "Satpayev St",
        "Almaty",
        30,
        2,
        "10 km, half and full marathon through the city centre.",
        [("10 km", 8_000, 3_000), ("Half marathon", 12_000, 2_000)],
    ),
    (
        "Stand-up Night in Karaganda",
        EventCategory.OTHER,
        "Old Town Bar",
        "Bukhar Zhyrau Ave 47",
        "Karaganda",
        2,
        15,
        "Six comedians, one microphone, Russian and Kazakh sets.",
        [("Seat", 4_000, 120)],
    ),
    (
        "Kazakh Folk Ensemble Sazgen",
        EventCategory.CONCERT,
        "Zhambyl Philharmonic",
        "Tole Bi St 30",
        "Almaty",
        11,
        14,
        "Dombra, kobyz and throat singing.",
        [("Standard", 5_000, 400)],
    ),
    (
        "Design Systems Meetup",
        EventCategory.MEETUP,
        "Smart Point",
        "Dostyk Ave 136",
        "Almaty",
        16,
        13,
        "How three local teams built and keep their design systems.",
        [("General admission", 0, 80)],
    ),
]


def _seed_showcase(db, organizer: User, staff: User) -> None:
    for title, category, venue, address, city, days, hour, description, types in SHOWCASE:
        if db.scalar(select(Event).where(Event.title == title)) is not None:
            continue
        starts = _upcoming(days, hour)
        event = Event(
            organizer_id=organizer.id,
            title=title,
            description=description,
            category=category,
            venue_name=venue,
            venue_address=address,
            venue_city=city,
            starts_at=starts,
            ends_at=starts + timedelta(hours=4),
            timezone="Asia/Almaty",
            access_key=random_token(16),
            status=EventStatus.PUBLISHED,
            published_at=utcnow(),
            capacity=sum(quantity for _, _, quantity in types),
        )
        db.add(event)
        db.flush()
        db.add_all(
            [
                *(
                    TicketType(
                        event_id=event.id, name=name, price=price, quantity=quantity, sort_order=i
                    )
                    for i, (name, price, quantity) in enumerate(types)
                ),
                StaffAssignment(event_id=event.id, user_id=organizer.id, can_undo_check_in=True),
                StaffAssignment(event_id=event.id, user_id=staff.id, can_undo_check_in=False),
            ]
        )
        if any(price > 0 for _, price, _ in types):
            _activate_paid_sales(db, organizer, event)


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
        if db.get(PayoutAccount, organizer.id) is None:
            # Demonstration details only; verification is simulated.
            db.add(
                PayoutAccount(
                    user_id=organizer.id,
                    legal_name="Aigerim Organizer IE",
                    tax_id="900101300123",
                    bank_name="Demo Bank Kazakhstan",
                    iban="KZ000000000000000001",
                    verified_at=utcnow(),
                )
            )
        _seed_free_meetup(db, organizer, staff)
        _seed_paid_concert(db, organizer, staff)
        _seed_showcase(db, organizer, staff)
        db.commit()
    print(f"Seeded demo accounts (password: {password}):")
    for email in ("admin", "organizer", "staff", "attendee"):
        print(f"  {email}@biletflow.kz")


def last_qr() -> None:
    """Print the newest paid ticket's QR payload; emulators have no camera, so staff type it in."""
    with SessionLocal() as db:
        ticket = db.scalars(
            select(Ticket).join(Order).order_by(Order.paid_at.desc().nulls_last())
        ).first()
    print(ticket_qr_payload(ticket.id) if ticket else "No tickets yet")


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    commands = parser.add_subparsers(dest="command", required=True)
    admin = commands.add_parser("create-admin", help="create or promote a platform admin")
    admin.add_argument("email")
    admin.add_argument("password")
    admin.add_argument("full_name")
    commands.add_parser("seed", help="load demo data")
    commands.add_parser("last-qr", help="print the newest paid ticket's QR payload")
    args = parser.parse_args()
    if args.command == "create-admin":
        create_admin(args.email, args.password, args.full_name)
    elif args.command == "last-qr":
        last_qr()
    else:
        seed()


if __name__ == "__main__":
    main()
