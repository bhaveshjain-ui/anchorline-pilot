"""Scheduled jobs. Every job runs inside safe_job(): any error is written to RunLog and swallowed, so the
scheduler never crashes. Market-hours checks use America/New_York and the NYSE calendar."""
from __future__ import annotations

import logging
import traceback
from datetime import date, datetime, time, timezone
from typing import Callable, Optional
from zoneinfo import ZoneInfo

import httpx

from app.config import get_settings
from app.db import SessionLocal
from app.models import RunLog
from app.risk.calendar import is_trading_day

log = logging.getLogger(__name__)
ET = ZoneInfo("America/New_York")

_broker = None
_llm = None
_tradable: tuple[Optional[date], object] = (None, None)


def get_broker():
    global _broker
    if _broker is None:
        from app.broker.alpaca import AlpacaBroker
        from app.broker.sector import SecSectorLookup
        _broker = AlpacaBroker(get_settings(), sector_lookup=SecSectorLookup())
    return _broker


def get_llm():
    global _llm
    if _llm is None:
        from app.analysis.llm import make_llm
        _llm = make_llm(get_settings())
    return _llm


def market_open(now: Optional[datetime] = None) -> bool:
    et = (now or datetime.now(timezone.utc)).astimezone(ET)
    return is_trading_day(et.date()) and time(9, 30) <= et.time() < time(16, 0)


def safe_job(name: str, fn: Callable[[object], object]) -> None:
    session = SessionLocal()
    try:
        fn(session)
    except Exception as e:  # noqa: BLE001 - never let a job kill the scheduler
        session.rollback()
        log.exception("job %s failed", name)
        try:
            session.add(RunLog(job=name, status="error", message=f"{type(e).__name__}: {e}\n{traceback.format_exc()[-2500:]}"))
            session.commit()
        except Exception:  # noqa: BLE001
            log.exception("could not log failure of %s", name)
    finally:
        session.close()


# ------------------------------------------------------------------ job bodies
def news_cycle(session) -> None:
    """Fetch news from all sources, then turn fresh stories into trade ideas."""
    global _tradable
    from app.analysis.engine import run_analysis
    from app.news.fetchers import FetchContext, SecThrottle
    from app.news.ingest import ingest_all
    s = get_settings()
    today = datetime.now(timezone.utc).date()
    if _tradable[0] != today:
        try:
            _tradable = (today, get_broker().get_tradable_assets())
        except Exception as e:  # noqa: BLE001
            log.warning("tradable list unavailable: %s", e)
    with httpx.Client(timeout=15.0, follow_redirects=True) as http:
        ctx = FetchContext(http=http, settings=s, now=datetime.now(timezone.utc), sec_throttle=SecThrottle())
        ingest_all(session, ctx, _tradable[1])
    from app.analysis.llm import llm_configured
    if llm_configured(s):
        run_analysis(session, get_llm(), get_broker())
    else:
        session.add(RunLog(job="analysis.run", status="skipped", message="no AI API key set (GEMINI_API_KEY)"))
        session.commit()


def entries(session) -> None:
    from app.strategy.trading import run_entries
    if market_open():
        run_entries(session, get_broker())


def exits(session) -> None:
    from app.execution.reconcile import reconcile
    from app.learning.trust import learn_from_closed_trades
    from app.strategy.trading import run_exits
    if not market_open():
        return
    b = get_broker()
    reconcile(session, b)
    run_exits(session, b)
    reconcile(session, b)
    learn_from_closed_trades(session)


def eod_cancel(session) -> None:
    from app.learning.trust import learn_from_closed_trades
    from app.strategy.trading import run_eod_cancel
    if is_trading_day(datetime.now(ET).date()):
        run_eod_cancel(session, get_broker())
        learn_from_closed_trades(session)


def snapshot(session) -> None:
    from app.broker.monitor import take_equity_snapshot
    take_equity_snapshot(session, get_broker())


def calendar_check(session) -> None:
    from datetime import timedelta
    from app.broker.monitor import check_calendar
    today = datetime.now(ET).date()
    check_calendar(session, get_broker(), today, today + timedelta(days=14))
