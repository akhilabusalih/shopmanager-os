"""
ShopManager OS — Backend Configuration

Purpose:
    Loads and validates all environment variables for the application.
    Provides a single source of truth for configuration values.

Responsibilities:
    - Read environment variables from .env file
    - Validate required settings on startup
    - Expose configuration to all other modules

Dependencies:
    - pydantic-settings (for typed env var loading)
    - python-dotenv (for .env file support)

Usage:
    from backend.config.settings import get_settings
    settings = get_settings()
    print(settings.DATABASE_URL)

Notes:
    - Uses lru_cache so settings are only loaded once.
    - All settings have sensible defaults for development.
    - CORS_ORIGINS is a comma-separated string that gets parsed into a list.
"""

from functools import lru_cache
from pathlib import Path
from typing import List
from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


BACKEND_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    """
    Application settings loaded from environment variables and .env file.

    All values can be overridden by setting the corresponding environment variable.
    """

    model_config = SettingsConfigDict(
        # The backend is usually launched from the repository root, so use an
        # absolute path instead of relying on the process working directory.
        env_file=BACKEND_DIR / ".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )

    # ── Application ──────────────────────────────────────────────────────────
    APP_NAME: str = "ShopManager OS"
    APP_VERSION: str = "1.0.0"
    ENVIRONMENT: str = "development"
    DEBUG: bool = True

    # ── Database ─────────────────────────────────────────────────────────────
    MONGODB_URL: str = "mongodb://localhost:27017"
    MONGODB_DATABASE: str = "shopmanager"
    DB_CONNECT_TIMEOUT_MS: int = 2000

    # ── Operational State ────────────────────────────────────────────────────
    MAINTENANCE_MODE: bool = False
    BILLING_STAGING_ENABLED: bool = False
    BILLING_PRODUCTION_ENABLED: bool = False
    STOCK_TRACKING_ENABLED: bool = False
    CRAFTMYPDF_API_KEY: SecretStr | None = None
    CRAFTMYPDF_TEMPLATE_ID: str = "5cc77b231c1878f8"
    CRAFTMYPDF_LIVE_A4: bool = False

    @property
    def billing_enabled(self) -> bool:
        return ((self.ENVIRONMENT == "staging" and self.BILLING_STAGING_ENABLED)
                or (self.ENVIRONMENT == "production" and self.BILLING_PRODUCTION_ENABLED))

    # ── Security ─────────────────────────────────────────────────────────────
    SECRET_KEY: str = "change-this-in-production"
    ACCESS_TOKEN_EXPIRE_HOURS: int = 8

    # ── CORS ─────────────────────────────────────────────────────────────────
    # Stored as a comma-separated string in .env, parsed into a list by the validator below.
    CORS_ORIGINS: str = "http://localhost:5173,http://localhost:3000"

    # ── Logging ──────────────────────────────────────────────────────────────
    LOG_LEVEL: str = "INFO"
    LOG_FILE: str = ""

    # ── Invoice Numbering ────────────────────────────────────────────────────
    INVOICE_PREFIX: str = "INV"

    @field_validator("DEBUG", mode="before")
    @classmethod
    def normalize_debug(cls, value: bool | str) -> bool | str:
        """Tolerate common build-mode environment values on Windows.

        Some developer shells set DEBUG=release, which otherwise overrides
        backend/.env and prevents the API from even importing.
        """
        if isinstance(value, str):
            normalized = value.strip().lower()
            if normalized in {"release", "production"}:
                return False
            if normalized in {"debug", "development"}:
                return True
        return value

    @field_validator("CORS_ORIGINS", mode="before")
    @classmethod
    def parse_cors_origins(cls, value: str) -> str:
        """
        CORS_ORIGINS is stored as a comma-separated string in .env.
        We keep it as a string here and provide a helper property to access it as a list.
        """
        return value

    @property
    def cors_origins_list(self) -> List[str]:
        """
        Returns CORS_ORIGINS as a list of stripped origin strings.
        Example: "http://localhost:5173, http://localhost:3000"
                 → ["http://localhost:5173", "http://localhost:3000"]
        """
        return [origin.strip() for origin in self.CORS_ORIGINS.split(",") if origin.strip()]

    @property
    def is_development(self) -> bool:
        """Returns True if the application is running in development mode."""
        return self.ENVIRONMENT.lower() == "development"


@lru_cache
def get_settings() -> Settings:
    """
    Returns the cached application settings instance.

    Uses lru_cache to ensure settings are only loaded from disk once,
    regardless of how many modules call this function.
    """
    return Settings()
