"""Scheduled jobs. Every job runs inside safe_job(): errors are written to RunLog and swallowed, so one
failing job never stops the others. Trading jobs share one lock (never two order-touching jobs at once);
news/AI jobs share another. Market open/closed comes from the Alpaca clock (offline NYSE calendar fallback)."""
from __future__ import annotations

import logging
import threading
import time as _time
import traceback
from datetime import date, datetime, time, timedelta, timezone
from typing import Callable, Optional
from zoneinfo import ZoneInfo

import httpx

from app.config import get_settings
from app.db import SessionLocal
from app.models import RunLog
from app.risk.calendar import is_trading_day

log = logging.getLogger(__name__)
ET = ZoneInfo("America/New_York")

TRADING_LOCK = threading.Lock()   # entries, exits, reconcile, EOD cancel, final sell-off
AI_LOCK = threading.Lock()        # news collection + AI analysis
LOCK_WAIT_S = 240

_broker = None
_llm = None
_tradable: tuple[Optional[date], object] = (None, None)
_clock_cache: tuple[float, Optional[bool]] = (0.0, None)

# one trading copy at a time (app.watchdog lease in the shared DB); jobs below run on every copy
INSTANCE_ID = f"{get_settings().INSTANCE_NAME}-{__import__('uuid').uuid4().hex[:8]}"
OWNER_FREE_JOBS = {"heartbeat", "claim_startup", "publish", "keep_awake"}
STARTED_AT = datetime.now(timezone.utc)
_last_heartbeat: Optional[datetime] = None      # in-process: proves THIS copy's scheduler runs jobs
_last_not_owner_log = 0.0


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


def market_open(now: Optional[datetime] = None, use_alpaca: bool = True) -> bool:
    """Alpaca clock (cached 60 s) when checking 'now'; offline NYSE calendar as fallback or for a given time."""
    global _clock_cache
    if now is None and use_alpaca:
        ts, val = _clock_cache
        if val is not None and _time.monotonic() - ts < 60:
            return val
        try:
            val = bool(get_broker().get_clock().is_open)
            _clock_cache = (_time.monotonic(), val)
            return val
        except Exception as e:  # noqa: BLE001
            log.warning("Alpaca clock unavailable (%s); using offline calendar", e)
    et = (now or datetime.now(timezone.utc)).astimezone(ET)
    return is_trading_day(et.date()) and time(9, 30) <= et.time() < time(16, 0)


def _is_owner() -> bool:
    from app.watchdog import holds_trading
    s = SessionLocal()
    try:
        return holds_trading(s, INSTANCE_ID)
    except Exception:  # noqa: BLE001 - if the DB cannot be read, do not trade
        log.exception("could not read the trading lease")
        return False
    finally:
        s.close()


def safe_job(name: str, fn: Callable[[object], object], lock: Optional[threading.Lock] = None) -> None:
    global _last_not_owner_log
    if name not in OWNER_FREE_JOBS and not _is_owner():
        if _time.monotonic() - _last_not_owner_log > 600:   # say it at most every 10 minutes
            _last_not_owner_log = _time.monotonic()
            _log(name, "skipped", f"{INSTANCE_ID} is not the trading copy (another copy holds the lease)")
        return
    if lock is not None and not lock.acquire(timeout=LOCK_WAIT_S):
        _log(name, "skipped", f"previous job still running after {LOCK_WAIT_S}s; skipped this run")
        return
    session = SessionLocal()
    t0 = _time.monotonic()
    try:
        fn(session)
        log.info("job %s done in %.1fs", name, _time.monotonic() - t0)
    except Exception as e:  # noqa: BLE001 - never let a job kill the scheduler
        session.rollback()
        log.exception("job %s failed", name)
        _log(name, "error", f"{type(e).__name__}: {e}\n{traceback.format_exc()[-2500:]}")
    finally:
        session.close()
        if lock is not None:
            lock.release()


def _log(job: str, status: str, msg: str) -> None:
    s = SessionLocal()
    try:
        s.add(RunLog(job=job, status=status, message=msg[:4000]))
        s.commit()
    except Exception:  # noqa: BLE001
        log.exception("could not write RunLog for %s", job)
    finally:
        s.close()


# ------------------------------------------------------------------ job bodies
def news(session) -> None:
    """Collect news from all sources (every 45 min, all the time)."""
    global _tradable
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


def analysis(session) -> None:
    """AI analysis of new stories. Runs on trading days 06:00-15:30 ET, so the budget is spent when we can act."""
    from app.analysis.engine import run_analysis
    from app.analysis.llm import llm_configured
    s = get_settings()
    et = datetime.now(ET)
    if not is_trading_day(et.date()) or not (time(6, 0) <= et.time() <= time(15, 30)):
        return
    if not llm_configured(s):
        session.add(RunLog(job="analysis.run", status="skipped", message="no AI API key set (GEMINI_API_KEY)"))
        session.commit()
        return
    run_analysis(session, get_llm(), get_broker())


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


def final_selloff(session) -> None:
    """Fri 18 Dec 15:45 ET: sell everything (decide_exit sells all on the pilot end day from 15:45)."""
    from app.rules import get_active_rules
    if datetime.now(ET).date() >= date.fromisoformat(get_active_rules(session).pilot_end_date):
        exits(session)


def eod_cancel(session) -> None:
    from app.learning.trust import learn_from_closed_trades
    from app.strategy.trading import run_eod_cancel
    if is_trading_day(datetime.now(ET).date()):
        run_eod_cancel(session, get_broker())
        learn_from_closed_trades(session)


def reconcile_job(session) -> None:
    from app.execution.reconcile import reconcile
    from app.learning.trust import learn_from_closed_trades
    reconcile(session, get_broker())
    learn_from_closed_trades(session)


def snapshot(session) -> None:
    from app.broker.monitor import take_equity_snapshot
    take_equity_snapshot(session, get_broker())


def snapshot_offhours(session) -> None:
    if not market_open():
        snapshot(session)


def calendar_check(session) -> None:
    from app.broker.monitor import check_calendar
    today = datetime.now(ET).date()
    check_calendar(session, get_broker(), today, today + timedelta(days=14))


def publish(session) -> None:
    """Push the dashboard pages to the public Vercel site (only if PUBLISH_URL/PUBLISH_SIGNING_KEY are set)."""
    from app.reporting.publish import publish_dashboard
    try:
        broker = get_broker()
    except Exception:  # noqa: BLE001 - publish with the last snapshot instead of live prices
        broker = None
    publish_dashboard(session, broker=broker)


def daily_report(session) -> None:
    """19:00 IST email report to REPORT_TO (once per IST date; quiet days included)."""
    from app.reporting.send_daily import send_daily_report
    try:
        broker = get_broker()
    except Exception:  # noqa: BLE001 - the report still goes out without live prices
        broker = None
    send_daily_report(session, broker=broker)


_was_owner = False


def heartbeat(session) -> None:
    """Every minute: proves the scheduler is running jobs, and takes/renews the one-trading-copy lease.
    If this copy takes over trading later than its start-up (the old copy was still running then, so the
    start-up sync was skipped), it syncs with Alpaca and checks sells right away."""
    global _last_heartbeat, _was_owner
    from app.watchdog import claim_trading, record_heartbeat
    owner = claim_trading(session, INSTANCE_ID)
    if owner:
        record_heartbeat(session)
    _last_heartbeat = datetime.now(timezone.utc)
    took_over = owner and not _was_owner and (_last_heartbeat - STARTED_AT).total_seconds() > 60
    _was_owner = owner
    if took_over:
        safe_job("reconcile_takeover", reconcile_job, TRADING_LOCK)
        safe_job("exits_takeover", exits, TRADING_LOCK)


def release_lease() -> None:
    """On shutdown: give up the trading lease so the next copy can take over within a minute."""
    from app.watchdog import release_trading
    s = SessionLocal()
    try:
        release_trading(s, INSTANCE_ID)
    except Exception:  # noqa: BLE001 - shutting down anyway; the lease goes stale after 3 minutes
        log.exception("could not release the trading lease")
    finally:
        s.close()


def claim_startup(session) -> None:
    """At start: report any downtime (gap since the last heartbeat in the DB), then claim the lease."""
    from app.watchdog import Decision, STALE_AFTER_S, heartbeat_age_s, log_restart
    age = heartbeat_age_s(session)
    if age is not None and age > STALE_AFTER_S:
        now = datetime.now(timezone.utc)
        ist = ZoneInfo("Asia/Kolkata")
        d = Decision("restart", f"{INSTANCE_ID} started after {age / 60:.0f} min without any scheduler activity "
                                f"(last heartbeat {(now - timedelta(seconds=age)).astimezone(ist):%d %b %H:%M} IST). "
                                f"Re-syncing with Alpaca and catching up.", "sleep")
        log_restart(session, d, get_settings())
    heartbeat(session)


def scheduler_alive(max_quiet_s: float = 600, grace_s: float = 300) -> bool:
    """For /health: False once this copy's scheduler has not run its 1-minute heartbeat for 10 minutes."""
    now = datetime.now(timezone.utc)
    if (now - STARTED_AT).total_seconds() < grace_s:
        return True
    return _last_heartbeat is not None and (now - _last_heartbeat).total_seconds() < max_quiet_s


def keep_awake(session, http=None) -> None:
    """Every 10 min: call our own PUBLIC address. Render's free plan stops a service after 15 min without
    outside visits (the scheduler would stop with it); this request goes out through Render's front door, so
    it counts as a visit. Render sets RENDER_EXTERNAL_URL itself; elsewhere (laptop, tests) this does nothing."""
    import os
    url = os.environ.get("RENDER_EXTERNAL_URL", "").strip()
    if not url:
        return
    from app.retry import call_with_retries
    client = http or httpx
    r = call_with_retries(lambda: client.get(url.rstrip("/") + "/health", timeout=30), what="keep_awake", attempts=2)
    if r.status_code >= 500:
        raise RuntimeError(f"own /health answered {r.status_code}")


def inbox(session) -> None:
    """Every 45 min: read unread Gmail, act on authenticated rule changes/questions, log the rest."""
    s = get_settings()
    if not (s.INBOX_CHECK_ENABLED and (s.GMAIL_TOKEN_JSON or "").strip()):
        return
    from app.email_io.inbox import check_inbox
    check_inbox(session, get_llm(), get_broker(), s)
