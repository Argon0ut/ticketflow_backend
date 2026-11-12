from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "BiletFlow"
    environment: str = "local"
    debug: bool = False

    database_url: str = "postgresql+psycopg://biletflow:biletflow@localhost:5440/biletflow"
    test_database_url: str = (
        "postgresql+psycopg://biletflow:biletflow@localhost:5440/biletflow_test"
    )
    redis_url: str = "redis://localhost:6390/0"

    jwt_secret: str = "local-dev-jwt-secret-change-me-0123456789"
    access_token_ttl_minutes: int = 30
    refresh_token_ttl_days: int = 30
    email_token_ttl_hours: int = 24
    ticket_qr_secret: str = "local-dev-ticket-qr-secret-change-me-0123"

    web_base_url: str = "http://localhost:3000"
    api_base_url: str = "http://localhost:8010"
    cors_origins: list[str] = ["http://localhost:3000"]

    email_backend: str = "smtp"
    email_from: str = "BiletFlow <no-reply@biletflow.kz>"
    smtp_host: str = "localhost"
    smtp_port: int = 1025
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_starttls: bool = False

    storage_backend: str = "local"
    s3_endpoint_url: str | None = "http://localhost:9000"
    s3_public_url: str = "http://localhost:9000"
    s3_bucket: str = "biletflow"
    s3_access_key: str = "biletflow"
    s3_secret_key: str = "biletflow-secret"
    s3_region: str = "us-east-1"
    local_media_dir: str = "media"
    max_upload_bytes: int = 5 * 1024 * 1024

    pdf_font_path: str = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
    pdf_font_bold_path: str = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"

    celery_task_always_eager: bool = False

    # How long a paid checkout holds its tickets before they return to sale.
    checkout_hold_minutes: int = 15

    # Login / password-reset attempts per email and IP within the window (needs Redis).
    rate_limit_enabled: bool = True
    rate_limit_attempts: int = 10
    rate_limit_window_seconds: int = 300

    def check_production_secrets(self) -> None:
        """Refuse to start a non-local deployment with the development secrets."""
        if self.environment in ("local", "test"):
            return
        defaults = Settings.model_fields
        for name in ("jwt_secret", "ticket_qr_secret"):
            value = getattr(self, name)
            if value == defaults[name].default or len(value) < 32:
                raise RuntimeError(f"Set a unique {name.upper()} of at least 32 characters")


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
