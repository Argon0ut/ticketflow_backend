import base64
import hashlib
import hmac
import secrets
import uuid
from datetime import datetime, timedelta

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError

from app.core.config import settings
from app.core.db import utcnow

_hasher = PasswordHasher()
JWT_ALGORITHM = "HS256"
TICKET_QR_PREFIX = "BFT1"


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except (VerifyMismatchError, InvalidHashError):
        return False


def random_token(nbytes: int = 32) -> str:
    return secrets.token_urlsafe(nbytes)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def create_access_token(user_id: uuid.UUID, session_id: uuid.UUID) -> tuple[str, datetime]:
    expires_at = utcnow() + timedelta(minutes=settings.access_token_ttl_minutes)
    payload = {
        "sub": str(user_id),
        "sid": str(session_id),
        "type": "access",
        "iat": utcnow(),
        "exp": expires_at,
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm=JWT_ALGORITHM), expires_at


def decode_access_token(token: str) -> dict | None:
    try:
        payload = jwt.decode(token, settings.jwt_secret, algorithms=[JWT_ALGORITHM])
    except jwt.PyJWTError:
        return None
    return payload if payload.get("type") == "access" else None


def ticket_signature(ticket_id: str) -> str:
    digest = hmac.new(settings.ticket_qr_secret.encode(), ticket_id.encode(), hashlib.sha256)
    return base64.b32encode(digest.digest()).decode()[:16]


def ticket_qr_payload(ticket_id: uuid.UUID) -> str:
    """BFT1.<ticket_id>.<sig>: shared by the digital, emailed and printed ticket."""
    return f"{TICKET_QR_PREFIX}.{ticket_id}.{ticket_signature(str(ticket_id))}"


def parse_ticket_qr_payload(payload: str) -> uuid.UUID | None:
    """Return the ticket id when the payload is well-formed and correctly signed."""
    parts = payload.strip().split(".")
    if len(parts) != 3 or parts[0] != TICKET_QR_PREFIX:
        return None
    try:
        ticket_id = uuid.UUID(parts[1])
    except ValueError:
        return None
    if not hmac.compare_digest(ticket_signature(str(ticket_id)), parts[2]):
        return None
    return ticket_id
