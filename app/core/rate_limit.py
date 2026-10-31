import logging

from fastapi import Request

from app.core.config import settings
from app.core.errors import AppError

logger = logging.getLogger(__name__)
_client = None


def _redis():
    global _client
    if _client is None:
        import redis

        _client = redis.Redis.from_url(settings.redis_url, socket_timeout=1)
    return _client


def limit_attempts(request: Request, action: str, identity: str) -> None:
    """Fixed-window limit per action, identity (e.g. email) and client IP.

    Fails open when Redis is unreachable so an outage never blocks sign-in."""
    if not settings.rate_limit_enabled:
        return
    ip = request.client.host if request.client else "unknown"
    key = f"rl:{action}:{identity.lower()}:{ip}"
    try:
        client = _redis()
        attempts = client.incr(key)
        if attempts == 1:
            client.expire(key, settings.rate_limit_window_seconds)
    except Exception:  # noqa: BLE001
        logger.warning("Rate limiter unavailable; allowing request", exc_info=True)
        return
    if attempts > settings.rate_limit_attempts:
        raise AppError(429, "too_many_requests", "Too many attempts. Try again in a few minutes")
