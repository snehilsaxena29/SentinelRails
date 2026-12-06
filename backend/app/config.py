from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from environment variables or defaults."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str = f"sqlite+aiosqlite:///{(Path(__file__).resolve().parent.parent / 'sandbox.db').as_posix()}"
    refund_window_days: int = 14
    auto_approval_cap: int = 2000
    llm_model: str | None = None


settings = Settings()
