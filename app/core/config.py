from functools import lru_cache
from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from environment variables or .env file."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    APP_NAME: str = "PaySplit API"
    APP_ENV: str = "development"
    DEBUG: bool = False
    API_V1_PREFIX: str = "/api/v1"

    # Security & JWT
    JWT_SECRET_KEY: str = Field(
        default="dev-only-secret-key-please-override-in-production-32bytes",
        min_length=16,
    )
    JWT_ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 30
    REFRESH_TOKEN_EXPIRE_DAYS: int = 7

    # Database
    DATABASE_URL: str = "sqlite+aiosqlite:///./paysplit.db"
    ASYNC_DATABASE_URL: str = ""
    SYNC_DATABASE_URL: str = ""
    DB_ECHO: bool = False

    # Payment Provider
    PAYMENT_MODE: str = "mock"  # "mock" or "paystack"
    PAYSTACK_SECRET_KEY: str = "sk_test_mock_key"
    PAYSTACK_WEBHOOK_SECRET: str = "whsec_test_mock_secret"
    PAYSTACK_BASE_URL: str = "https://api.paystack.co"
    DEFAULT_CURRENCY: str = "NGN"

    # Scheduler & Retries
    SCHEDULER_ENABLED: bool = True
    PAY_CYCLE_CHECK_INTERVAL_SECONDS: int = 60
    PAYOUT_RETRY_INTERVAL_SECONDS: int = 30
    PAYOUT_MAX_RETRIES: int = 3
    PAYOUT_RETRY_BASE_SECONDS: int = 60

    # Rate Limiting
    RATE_LIMIT_DEFAULT: str = "100/minute"
    RATE_LIMIT_AUTH: str = "20/minute"

    # Never expose password reset tokens in production.
    EXPOSE_PASSWORD_RESET_TOKEN: bool = False
    PASSWORD_RESET_TOKEN_EXPIRE_MINUTES: int = 15

    @model_validator(mode="after")
    def derive_database_urls(self) -> "Settings":
        """Normalize DATABASE_URL into async and sync SQLAlchemy URLs."""
        raw = self.DATABASE_URL.strip()
        if raw.startswith("postgres://"):
            raw = "postgresql://" + raw[len("postgres://") :]

        if raw.startswith("postgresql+asyncpg://"):
            self.ASYNC_DATABASE_URL = raw
            self.SYNC_DATABASE_URL = raw.replace("postgresql+asyncpg://", "postgresql+psycopg2://", 1)
        elif raw.startswith("postgresql://"):
            self.ASYNC_DATABASE_URL = raw.replace("postgresql://", "postgresql+asyncpg://", 1)
            self.SYNC_DATABASE_URL = raw.replace("postgresql://", "postgresql+psycopg2://", 1)
        elif raw.startswith("postgresql+psycopg2://"):
            self.SYNC_DATABASE_URL = raw
            self.ASYNC_DATABASE_URL = raw.replace("postgresql+psycopg2://", "postgresql+asyncpg://", 1)
        elif raw.startswith("sqlite+aiosqlite://"):
            self.ASYNC_DATABASE_URL = raw
            self.SYNC_DATABASE_URL = raw.replace("sqlite+aiosqlite://", "sqlite://", 1)
        elif raw.startswith("sqlite://"):
            self.SYNC_DATABASE_URL = raw
            self.ASYNC_DATABASE_URL = raw.replace("sqlite://", "sqlite+aiosqlite://", 1)
        else:
            self.ASYNC_DATABASE_URL = raw
            self.SYNC_DATABASE_URL = raw
        return self

    @property
    def is_sqlite(self) -> bool:
        return self.ASYNC_DATABASE_URL.startswith("sqlite")


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings instance."""
    return Settings()
