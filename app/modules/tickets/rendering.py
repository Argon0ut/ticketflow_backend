"""QR images and print-optimized PDF tickets (SRS 4.7), generated from the canonical ticket."""

import io
from datetime import datetime
from functools import lru_cache
from zoneinfo import ZoneInfo

import segno
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.lib.utils import simpleSplit
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas

from app.core.config import settings
from app.core.security import ticket_qr_payload
from app.models import Ticket, TicketStatus

# Campaign QR codes are drawn in a different color so staff never confuse them with tickets.
CAMPAIGN_QR_COLOR = "#1d4ed8"

LABELS = {
    "en": {
        "heading": "Admission ticket",
        "date": "Date and time",
        "venue": "Venue",
        "ticket_type": "Ticket type",
        "attendee": "Attendee",
        "ticket_id": "Ticket ID",
        "footer": "One ticket admits one person once. Do not share this QR code.",
        "void": "NOT VALID",
    },
    "ru": {
        "heading": "Входной билет",
        "date": "Дата и время",
        "venue": "Место проведения",
        "ticket_type": "Тип билета",
        "attendee": "Участник",
        "ticket_id": "Номер билета",
        "footer": "Один билет даёт право на один вход. Не передавайте этот QR-код.",
        "void": "НЕДЕЙСТВИТЕЛЕН",
    },
    "kk": {
        "heading": "Кіру билеті",
        "date": "Күні мен уақыты",
        "venue": "Өтетін орны",
        "ticket_type": "Билет түрі",
        "attendee": "Қатысушы",
        "ticket_id": "Билет нөмірі",
        "footer": "Бір билет бір рет кіруге құқық береді. Бұл QR-кодты бөліспеңіз.",
        "void": "ЖАРАМСЫЗ",
    },
}


def qr_svg(payload: str, dark: str = "#000000") -> bytes:
    buffer = io.BytesIO()
    segno.make(payload, error="q").save(buffer, kind="svg", scale=10, border=4, dark=dark)
    return buffer.getvalue()


def qr_png(payload: str, dark: str = "#000000") -> bytes:
    buffer = io.BytesIO()
    segno.make(payload, error="q").save(buffer, kind="png", scale=10, border=4, dark=dark)
    return buffer.getvalue()


@lru_cache
def _fonts() -> tuple[str, str]:
    """A Cyrillic-capable TTF font, falling back to Helvetica (Latin only)."""
    try:
        pdfmetrics.registerFont(TTFont("BiletFlow", settings.pdf_font_path))
        pdfmetrics.registerFont(TTFont("BiletFlow-Bold", settings.pdf_font_bold_path))
    except Exception:  # noqa: BLE001 - missing font file is not fatal
        return "Helvetica", "Helvetica-Bold"
    return "BiletFlow", "BiletFlow-Bold"


def _format_when(starts_at: datetime, ends_at: datetime, tz_name: str) -> str:
    tz = ZoneInfo(tz_name)
    start, end = starts_at.astimezone(tz), ends_at.astimezone(tz)
    end_fmt = "%H:%M" if start.date() == end.date() else "%d.%m.%Y %H:%M"
    return f"{start:%d.%m.%Y %H:%M} – {end.strftime(end_fmt)} ({tz_name})"


def _draw_qr(canvas: Canvas, payload: str, x: float, y: float, size: float) -> None:
    """Draw the QR as one vector path so it stays sharp on paper and in grayscale.

    Filling a single path (rather than one rectangle per module) avoids hairline seams
    between neighbouring modules that some renderers and printers produce."""
    matrix = segno.make(payload, error="q").matrix
    quiet_zone = 4
    module = size / (len(matrix) + 2 * quiet_zone)
    canvas.setFillColorRGB(1, 1, 1)
    canvas.rect(x, y, size, size, stroke=0, fill=1)
    path = canvas.beginPath()
    for row_index, row in enumerate(matrix):
        top = y + size - (row_index + quiet_zone + 1) * module
        col = 0
        while col < len(row):
            if not row[col]:
                col += 1
                continue
            run_start = col
            while col < len(row) and row[col]:
                col += 1
            left = x + (run_start + quiet_zone) * module
            path.rect(left, top, (col - run_start) * module, module)
    canvas.setFillColorRGB(0, 0, 0)
    canvas.drawPath(path, stroke=0, fill=1)


def _draw_ticket_page(canvas: Canvas, ticket: Ticket, locale: str) -> None:
    regular, bold = _fonts()
    labels = LABELS.get(locale, LABELS["en"])
    event = ticket.event
    width, height = A4
    left = 20 * mm
    text_width = width - 2 * left
    y = height - 25 * mm

    canvas.setFont(bold, 12)
    canvas.drawString(left, y, "BiletFlow")
    canvas.setFont(regular, 12)
    canvas.drawRightString(width - left, y, labels["heading"])
    y -= 6 * mm
    canvas.setLineWidth(1)
    canvas.line(left, y, width - left, y)
    y -= 12 * mm

    canvas.setFont(bold, 20)
    for line in simpleSplit(event.title, bold, 20, text_width):
        canvas.drawString(left, y, line)
        y -= 9 * mm
    y -= 3 * mm

    venue = f"{event.venue_name}, {event.venue_address}, {event.venue_city}"
    rows = [
        (labels["date"], _format_when(event.starts_at, event.ends_at, event.timezone)),
        (labels["venue"], venue),
        (labels["ticket_type"], ticket.ticket_type.name),
        (labels["attendee"], ticket.attendee_name),
        (labels["ticket_id"], str(ticket.id)),
    ]
    for label, value in rows:
        canvas.setFont(regular, 9)
        canvas.drawString(left, y, label.upper())
        y -= 5 * mm
        canvas.setFont(bold, 13)
        for line in simpleSplit(value, bold, 13, text_width):
            canvas.drawString(left, y, line)
            y -= 6 * mm
        y -= 3 * mm

    qr_size = 80 * mm
    qr_y = y - qr_size - 4 * mm
    if ticket.status in (TicketStatus.VALID, TicketStatus.CHECKED_IN):
        _draw_qr(canvas, ticket_qr_payload(ticket.id), (width - qr_size) / 2, qr_y, qr_size)
    else:
        canvas.setFont(bold, 36)
        canvas.drawCentredString(width / 2, qr_y + qr_size / 2, labels["void"])

    canvas.setFont(regular, 10)
    canvas.drawCentredString(width / 2, qr_y - 10 * mm, labels["footer"])
    canvas.showPage()


def tickets_pdf(tickets: list[Ticket], locale: str) -> bytes:
    """One A4 page per ticket. Printed and digital copies share the same QR payload."""
    buffer = io.BytesIO()
    canvas = Canvas(buffer, pagesize=A4)
    canvas.setTitle("BiletFlow tickets")
    for ticket in tickets:
        _draw_ticket_page(canvas, ticket, locale)
    canvas.save()
    return buffer.getvalue()
