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

    LLM_PROVIDER: str = "gemini"  # gemini | anthropic
    GEMINI_API_KEY: str = ""
    GEMINI_API_KEY_2: str = ""  # spare keys: used automatically if a key is rejected or rate-limited
    GEMINI_API_KEY_3: str = ""
    ANTHROPIC_API_KEY: str = ""
    LLM_MODEL_FAST: str = "gemini-3.5-flash-lite"
    LLM_MODEL_DEEP: str = "gemini-3.1-pro-preview"

    GMAIL_ADDRESS: str = ""
    GMAIL_APP_PASSWORD: str = ""
    REPORT_TO: str = "squad_1@pg27.mesaschool.co"
    AUTHORISED_SENDER: str = "squad_1@pg27.mesaschool.co"
    BUILDER_ALERT_EMAIL: str = ""        # watchdog alerts; empty = the bot's own GMAIL_ADDRESS
    # Gmail API (OAuth, no password): JSON with client_id, client_secret, refresh_token (scripts/gmail_signin.py).
    # Secret: lives only in .env / Render environment, never in git.
    GMAIL_TOKEN_JSON: str = ""
    INBOX_CHECK_ENABLED: bool = True
    INBOX_START_EPOCH: int = 0   # read only mail that arrived after this Unix time (0 = last 7 days)
    INSTANCE_NAME: str = "laptop"        # "render" in the cloud; shown in logs and in the trading-owner lock

    DATABASE_URL: str = "sqlite:///./anchorline.db"
    DASHBOARD_PUBLIC_URL: str = ""

    TRADING_ENABLED: bool = False
    AI_DAILY_BUDGET_USD: float = 3.0     # hard daily AI spend cap (the DB rule max_llm_usd_per_day also applies; lower wins)
    AI_CHEAP_MODE_AT_PCT: float = 80.0   # from this % of the budget on, only the cheap model is used
    PUBLISH_URL: str = ""      # public read-only dashboard on Vercel (e.g. https://anchorline-pilot-two.vercel.app)
    PUBLISH_SIGNING_KEY: str = ""  # Ed25519 private key (base64); only its PUBLIC key is on Vercel
    RUN_SCHEDULER: bool = False  # true in production: app/main.py starts the APScheduler jobs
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
