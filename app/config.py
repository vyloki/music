"""
Wave - Centralized Application Configuration
Loads settings from .env file using Pydantic Settings.
"""

from pydantic_settings import BaseSettings
from pydantic import Field, AliasChoices, field_validator
from typing import List
import secrets

_PLACEHOLDER_JWT_SECRETS = {
    "",
    "change-this-secret-key",
    "secret",
    "changeme",
    "your-secret-key",
}


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""

    # Application
    app_name: str = Field(default="Wave", alias="APP_NAME")
    app_version: str = Field(default="1.0.0", alias="APP_VERSION")
    debug: bool = Field(default=False, alias="DEBUG")

    @field_validator("debug", mode="before")
    @classmethod
    def parse_debug(cls, v):
        if isinstance(v, str):
            v_low = v.strip().lower()
            if v_low in ("true", "1", "yes", "on", "t"):
                return True
            if v_low in ("false", "0", "no", "off", "f"):
                return False
            # Handle non-boolean strings like log levels "WARN", "INFO" safely in production
            return False
        return bool(v)
    host: str = Field(default="0.0.0.0", alias="HOST")
    port: int = Field(default=8000, alias="PORT")

    # MongoDB
    mongodb_uri: str = Field(
        default="mongodb://localhost:27017",
        alias="MONGODB_URI"
    )
    mongodb_db_name: str = Field(default="wave_db", alias="MONGODB_DB_NAME")

    # JWT Authentication
    jwt_secret_key: str = Field(
        default="",
        validation_alias=AliasChoices("JWT_SECRET_KEY", "JWT_SECRET")
    )
    jwt_secret_is_ephemeral: bool = False

    def model_post_init(self, __context) -> None:
        cleaned = (self.jwt_secret_key or "").strip()
        if not cleaned or cleaned.lower() in _PLACEHOLDER_JWT_SECRETS or len(cleaned) < 16:
            self.jwt_secret_key = secrets.token_urlsafe(48)
            self.jwt_secret_is_ephemeral = True
        else:
            self.jwt_secret_key = cleaned
            self.jwt_secret_is_ephemeral = False
    jwt_algorithm: str = Field(default="HS256", alias="JWT_ALGORITHM")
    jwt_access_token_expire_minutes: int = Field(
        default=60,
        alias="JWT_ACCESS_TOKEN_EXPIRE_MINUTES"
    )
    jwt_refresh_token_expire_days: int = Field(
        default=30,
        alias="JWT_REFRESH_TOKEN_EXPIRE_DAYS"
    )

    # Last.fm API
    lastfm_api_key: str = Field(default="", alias="LASTFM_API_KEY")
    lastfm_api_secret: str = Field(default="", alias="LASTFM_API_SECRET")

    # Self-Hosted Lossless Providers & Optional Apple MusicKit JS
    provider_encryption_key: str = Field(default="", alias="PROVIDER_ENCRYPTION_KEY")
    apple_team_id: str = Field(default="", alias="APPLE_TEAM_ID")
    apple_key_id: str = Field(default="", alias="APPLE_KEY_ID")
    apple_private_key: str = Field(default="", alias="APPLE_PRIVATE_KEY")
    apple_private_key_path: str = Field(default="", alias="APPLE_PRIVATE_KEY_PATH")

    # CORS
    cors_origins: str = Field(
        default="http://localhost:8000,http://127.0.0.1:8000",
        alias="CORS_ORIGINS"
    )

    # Single-Admin Backend Monitoring & Telemetry
    admin_username: str = Field(default="", alias="ADMIN_USERNAME")
    admin_password_hash: str = Field(default="", alias="ADMIN_PASSWORD_HASH")
    admin_session_expire_minutes: int = Field(default=480, alias="ADMIN_SESSION_EXPIRE_MINUTES")
    telemetry_enabled: bool = Field(default=True, alias="TELEMETRY_ENABLED")

    # Transactional Email / SMTP (Account Confirmation OTP & Password Reset)
    email_address: str = Field(default="", alias="EMAIL_ADDRESS")
    email_password: str = Field(default="", alias="EMAIL_PASSWORD")
    smtp_host: str = Field(default="smtp.gmail.com", alias="SMTP_HOST")
    smtp_port: int = Field(default=587, alias="SMTP_PORT")
    email_from_name: str = Field(default="Wave", alias="EMAIL_FROM_NAME")
    otp_expire_minutes: int = Field(default=10, alias="OTP_EXPIRE_MINUTES")
    password_reset_expire_minutes: int = Field(default=15, alias="PASSWORD_RESET_EXPIRE_MINUTES")

    # Cloud Object Storage (Backblaze B2 — S3-compatible)
    b2_endpoint_url: str = Field(default="", alias="B2_ENDPOINT_URL")
    b2_bucket_name: str = Field(default="", alias="B2_BUCKET_NAME")
    b2_key_id: str = Field(default="", alias="B2_KEY_ID")
    b2_application_key: str = Field(default="", alias="B2_APPLICATION_KEY")
    b2_presign_ttl_seconds: int = Field(default=3600, alias="B2_PRESIGN_TTL_SECONDS")
    b2_max_upload_mb: int = Field(default=100, alias="B2_MAX_UPLOAD_MB")
    b2_auto_cache_enabled: bool = Field(default=True, alias="B2_AUTO_CACHE_ENABLED")
    b2_auto_cache_max_gb: float = Field(default=8.5, alias="B2_AUTO_CACHE_MAX_GB")
    b2_redirect_enabled: bool = Field(default=True, alias="B2_REDIRECT_ENABLED")

    # Scaling & Performance Tuning
    mongodb_max_pool_size: int = Field(default=50, alias="MONGODB_MAX_POOL_SIZE")
    mongodb_min_pool_size: int = Field(default=2, alias="MONGODB_MIN_POOL_SIZE")
    http_max_connections: int = Field(default=150, alias="HTTP_MAX_CONNECTIONS")
    http_max_keepalive: int = Field(default=60, alias="HTTP_MAX_KEEPALIVE")
    stream_max_connections: int = Field(default=200, alias="STREAM_MAX_CONNECTIONS")
    stream_max_keepalive: int = Field(default=80, alias="STREAM_MAX_KEEPALIVE")
    ytdlp_max_workers: int = Field(default=16, alias="YTDLP_MAX_WORKERS")
    auth_user_cache_ttl_seconds: float = Field(default=45.0, alias="AUTH_USER_CACHE_TTL_SECONDS")
    siug_enabled: bool = Field(default=True, alias="SIUG_ENABLED")
    uvicorn_workers: int = Field(default=1, alias="UVICORN_WORKERS")

    @property
    def b2_configured(self) -> bool:
        """Return True when Backblaze B2 S3 credentials and bucket are configured."""
        return bool(
            (self.b2_endpoint_url or "").strip()
            and (self.b2_bucket_name or "").strip()
            and (self.b2_key_id or "").strip()
            and (self.b2_application_key or "").strip()
        )

    @property
    def email_configured(self) -> bool:
        """Return True when both SMTP sender email and password are configured."""
        return bool((self.email_address or "").strip() and (self.email_password or "").strip())

    @property
    def cors_origins_list(self) -> List[str]:
        """Parse comma-separated CORS origins into a list."""
        return [origin.strip() for origin in self.cors_origins.split(",")]

    model_config = {
        "env_file": ".env",
        "env_file_encoding": "utf-8",
        "case_sensitive": False,
        "extra": "ignore",
    }


# Singleton settings instance
settings = Settings()
