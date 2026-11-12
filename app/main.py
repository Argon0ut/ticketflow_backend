from pathlib import Path

from fastapi import APIRouter, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text

from app.core.config import settings
from app.core.db import engine
from app.core.errors import register_error_handlers
from app.modules.admin.router import router as admin_router
from app.modules.analytics.router import router as analytics_router
from app.modules.auth.router import router as auth_router
from app.modules.campaigns.router import public_router as promo_router
from app.modules.campaigns.router import router as campaigns_router
from app.modules.events.router import public_router as events_public_router
from app.modules.events.router import router as events_router
from app.modules.notifications.router import router as notifications_router
from app.modules.orders.router import checkout_router, me_router, organizer_router
from app.modules.organizers.router import router as organizer_profile_router
from app.modules.payments.router import admin_router as payments_admin_router
from app.modules.payments.router import me_router as payout_account_router
from app.modules.payments.router import organizer_router as paid_sales_router
from app.modules.staff.router import router as staff_router
from app.modules.support.router import router as support_router

settings.check_production_secrets()

app = FastAPI(
    title=settings.app_name,
    description='BiletFlow event ticketing API. Errors use {"error": {"code", "message"}}.',
    version="0.1.0",
    debug=settings.debug,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
register_error_handlers(app)

api = APIRouter(prefix="/api/v1")
for router in (
    auth_router,
    organizer_profile_router,
    payout_account_router,
    events_public_router,
    promo_router,
    checkout_router,
    me_router,
    events_router,
    campaigns_router,
    organizer_router,
    paid_sales_router,
    analytics_router,
    staff_router,
    support_router,
    notifications_router,
    admin_router,
    payments_admin_router,
):
    api.include_router(router)
app.include_router(api)

if settings.storage_backend == "local":
    Path(settings.local_media_dir).mkdir(parents=True, exist_ok=True)
    app.mount("/media", StaticFiles(directory=settings.local_media_dir), name="media")


@app.get("/health", tags=["health"])
def health() -> JSONResponse:
    """Liveness and readiness: the API is up and can reach the database."""
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception:  # noqa: BLE001
        return JSONResponse({"status": "unavailable", "database": "down"}, status_code=503)
    return JSONResponse({"status": "ok", "database": "up"})
