from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from environment variables or defaults."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str = f"sqlite+aiosqlite:///{(Path(__file__).resolve().parent.parent / 'sandbox.db').as_posix()}"
    redis_url: str | None = None
    refund_window_days: int = 14
    auto_approval_cap: int = 2000
    rate_limit_requests: int = 30
    rate_limit_window_seconds: int = 60
    idempotency_ttl_seconds: int = 86400
    session_history_ttl_seconds: int = 3600
    session_history_max_messages: int = 40
    otel_exporter_otlp_endpoint: str | None = None
    otel_service_name: str = "guardrails-engine"
    llm_model: str | None = None


settings = Settings()
