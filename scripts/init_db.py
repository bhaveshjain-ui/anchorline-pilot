"""Create/upgrade tables (Alembic) and seed baseline data. Idempotent: safe to run repeatedly."""
from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sqlalchemy import select  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.db import SessionLocal, normalise_url  # noqa: E402
from app.models import Family, RuleSet, Source  # noqa: E402

RULES_V1: dict = {
    "max_position_pct": 10, "target_position_pct": 8, "trim_threshold_pct": 9.5, "cash_floor_pct": 10,
    "max_holding_trading_days": 3, "max_concurrent_positions": 10, "max_new_entries_per_day": 8,
    "min_score": 0.45, "min_score_floor": 0.35, "stop_loss_pct": 3, "take_profit_min_pct": 3,
    "trailing_activate_pct": 2, "max_drawdown_kill_pct": 8, "min_price": 5,
    "min_avg_dollar_volume": 20000000, "no_entries_after_et": "15:00", "final_close_et": "15:45",
    "banned_symbols": [], "banned_sectors": [], "report_time_ist": "19:00", "allow_short": False,
    "allow_margin": False, "pilot_end_date": "2026-12-18", "min_completed_trades_target": 20,
    "min_order_usd": 500, "min_reason_chars": 40, "starting_equity": 100000, "last_day_no_entries_after_et": "12:00",
    "allowed_exchanges": ["NYSE", "NASDAQ", "ARCA", "AMEX", "BATS"], "allowed_asset_classes": ["us_equity"],
    "news_max_age_hours": 18,
    "first_entry_et": "09:45", "trailing_stop_pct": 1.5, "late_move_pct": 8, "trust_step": 0.05,
    "trust_min": 0.2, "trust_max": 0.95, "outcome_band_pct": 0.5, "max_llm_usd_per_day": 5.0,
    "max_deep_calls_per_run": 12,
}

# (name, ownership %, contact). Percentages sum to exactly 100.00.
FAMILIES: list[tuple[str, str, str]] = [
    ("Family 01 – Ramasamy", "12.50", "R. Ramasamy"),
    ("Family 02 – Natarajan", "10.25", "K. Natarajan"),
    ("Family 03 – Subramaniam", "9.80", "S. Subramaniam"),
    ("Family 04 – Palanisamy", "8.75", "P. Palanisamy"),
    ("Family 05 – Kandasamy", "8.10", "M. Kandasamy"),
    ("Family 06 – Venkatesan", "7.60", "V. Venkatesan"),
    ("Family 07 – Shanmugam", "7.25", "A. Shanmugam"),
    ("Family 08 – Chinnasamy", "6.90", "T. Chinnasamy"),
    ("Family 09 – Muthusamy", "6.40", "G. Muthusamy"),
    ("Family 10 – Balasubramanian", "5.85", "N. Balasubramanian"),
    ("Family 11 – Arumugam", "5.30", "L. Arumugam"),
    ("Family 12 – Rajendran", "4.70", "D. Rajendran"),
    ("Family 13 – Selvaraj", "3.85", "J. Selvaraj"),
    ("Family 14 – Periyasamy", "2.75", "C. Periyasamy"),
]
assert sum(Decimal(p) for _, p, _ in FAMILIES) == Decimal("100.00")

# name, type, url, trust, fetcher, config. Seed only fills these in; later changes (trust, on/off,
# feeds) are made in the DB via scripts/sources.py and are never overwritten by re-seeding.
SOURCES: list[tuple[str, str, str, float, str, dict]] = [
    ("Alpaca News (Benzinga)", "news_api", "https://data.alpaca.markets/v1beta1/news", 0.70, "alpaca_news",
     {"limit": 50, "max_pages": 2, "lookback_hours": 24, "verify_symbols_by_name": True}),
    ("SEC EDGAR 8-K", "sec_filing",
     "https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&type=8-K&company=&dateb=&owner=include"
     "&start=0&count=100&output=atom", 0.80, "sec_8k", {"forms": ["8-K", "8-K/A"]}),
    ("GlobeNewswire", "press_wire", "https://www.globenewswire.com/", 0.60, "rss",
     {"feeds": ["https://www.globenewswire.com/RssFeed/orgclass/1/feedTitle/"
                "GlobeNewswire%20-%20News%20about%20Public%20Companies"]}),
    ("PR Newswire", "press_wire", "https://www.prnewswire.com/", 0.60, "rss",
     {"feeds": ["https://www.prnewswire.com/rss/news-releases-list.rss"]}),
    ("Business Wire", "press_wire", "https://www.businesswire.com/", 0.60, "rss",
     {"feeds": ["https://feed.businesswire.com/rss/home/?rss=G1QFDERJXkJeEF9YXA==",
                "https://feed.businesswire.com/rss/home/?rss=G1QFDERJXkJeGVtRWA=="]}),
]


def seed(session: Session) -> None:
    if session.scalar(select(RuleSet).where(RuleSet.version == 1)) is None:
        has_active = session.scalar(select(RuleSet).where(RuleSet.active.is_(True))) is not None
        session.add(RuleSet(version=1, rules=RULES_V1, active=not has_active,
                            change_summary="Initial rules (v1) from project brief"))
    for name, pct, contact in FAMILIES:
        if session.scalar(select(Family).where(Family.name == name)) is None:
            session.add(Family(name=name, ownership_pct=Decimal(pct), contact_name=contact))
    for name, typ, url, trust, fetcher, config in SOURCES:
        src = session.scalar(select(Source).where(Source.name == name))
        if src is None:
            session.add(Source(name=name, type=typ, url=url, initial_trust=trust, trust_score=trust,
                               active=True, fetcher=fetcher, config=config))
        elif src.fetcher is None:  # upgrade the step-1 placeholder once; never touch it again
            src.fetcher, src.config, src.url, src.active = fetcher, config, url, True
    session.commit()
    from app.news.economic import seed_economic_events
    seed_economic_events(session)


def run_migrations(url: str | None = None) -> None:
    from alembic import command
    from alembic.config import Config

    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "alembic"))
    if url:
        cfg.set_main_option("sqlalchemy.url", normalise_url(url))
    command.upgrade(cfg, "head")


def main() -> None:
    run_migrations()
    with SessionLocal() as s:
        seed(s)
        print(f"Seeded: rulesets={s.query(RuleSet).count()} families={s.query(Family).count()} "
              f"sources={s.query(Source).count()}")


if __name__ == "__main__":
    main()
