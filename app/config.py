"""Application settings (env vars via pydantic-settings) and the paper-only guard."""
from __future__ import annotations

from datetime import date
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict

PAPER_BASE_URL = "https://paper-api.alpaca.markets"


class LiveTradingForbidden(RuntimeError):
    """Raised when configuration points anywhere other than the Alpaca paper endpoint."""


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    ALPACA_API_KEY: str = ""
    ALPACA_SECRET_KEY: str = ""
    ALPACA_BASE_URL: str = PAPER_BASE_URL

    ANTHROPIC_API_KEY: str = ""
    LLM_MODEL_FAST: str = "claude-haiku-5-5"
    LLM_MODEL_DEEP: str = "claude-sonnet-5-5"

    GMAIL_ADDRESS: str = ""
    GMAIL_APP_PASSWORD: str = ""
    REPORT_TO: str = "squad_1@pg27.mesaschool.co"
    AUTHORISED_SENDER: str = "squad_1@pg27.mesaschool.co"
    BUILDER_ALERT_EMAIL: str = ""

    DATABASE_URL: str = "sqlite:///./anchorline.db"
    DASHBOARD_PUBLIC_URL: str = ""

    TRADING_ENABLED: bool = False
    DRY_RUN: bool = True

    PILOT_START: date = date(2026, 12, 14)
    PILOT_END: date = date(2026, 12, 18)

    SEC_USER_AGENT: str = "Anchorline Pilot student-project contact-pending@example.com"  # replace with real Gmail once added


@lru_cache
def get_settings() -> Settings:
    return Settings()


def assert_paper_only(settings: Settings | None = None) -> None:
    """Refuse to run unless ALPACA_BASE_URL is exactly the paper endpoint. NEVER REMOVE."""
    s = settings or get_settings()
    url = (s.ALPACA_BASE_URL or "").strip().rstrip("/")
    if url != PAPER_BASE_URL:
        raise LiveTradingForbidden(
            f"ALPACA_BASE_URL must be exactly {PAPER_BASE_URL!r}; got {s.ALPACA_BASE_URL!r}. "
            "Live trading is forbidden."
        )
