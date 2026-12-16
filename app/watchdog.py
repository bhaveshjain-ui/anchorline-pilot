"""Watchdog: notices when the trading scheduler has stopped running jobs, and says why.

- The scheduler writes a heartbeat (SystemFlag "scheduler_heartbeat") every minute.
- scripts/run_live.py checks every minute. It restarts the app (which re-syncs with Alpaca first) when
  * the computer was asleep / paused (the watchdog's own 1-minute tick arrived far too late), or
  * no heartbeat for STALE_AFTER_S (scheduler stuck), after a start-up grace period.
- Every restart is logged to run_log (shown on the dashboard) and, if configured, emailed to
  BUILDER_ALERT_EMAIL. Restarting never duplicates orders: every order has a fixed client_order_id."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import RunLog, SystemFlag

log = logging.getLogger(__name__)
HEARTBEAT_KEY = "scheduler_heartbeat"
STALE_AFTER_S = 600      # no job for 10 minutes -> restart
SLEEP_GAP_S = 180        # a 60 s tick that arrives >3 min late means the computer was asleep/paused
STARTUP_GRACE_S = 300    # give a fresh start 5 minutes before judging the heartbeat
IST = ZoneInfo("Asia/Kolkata")


def record_heartbeat(session: Session, now: Optional[datetime] = None) -> None:
    now = now or datetime.now(timezone.utc)
    row = session.scalar(select(SystemFlag).where(SystemFlag.key == HEARTBEAT_KEY))
    if row is None:
        session.add(SystemFlag(key=HEARTBEAT_KEY, value=now.isoformat()))
    else:
        row.value = now.isoformat()
    session.commit()


def heartbeat_age_s(session: Session, now: Optional[datetime] = None) -> Optional[float]:
    now = now or datetime.now(timezone.utc)
    v = session.scalar(select(SystemFlag.value).where(SystemFlag.key == HEARTBEAT_KEY))
    if not v:
        return None
    try:
        ts = datetime.fromisoformat(v)
    except ValueError:
        return None
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return max(0.0, (now - ts).total_seconds())


@dataclass
class Decision:
    action: str                 # ok | restart
    reason: str = ""
    kind: str = ""              # sleep | stuck


def _ist(dt: datetime) -> str:
    return dt.astimezone(IST).strftime("%d %b %H:%M IST")


def decide(*, now: datetime, last_tick: Optional[datetime], heartbeat_age: Optional[float],
           started_at: datetime, stale_after: float = STALE_AFTER_S, sleep_gap: float = SLEEP_GAP_S,
           startup_grace: float = STARTUP_GRACE_S) -> Decision:
    if last_tick is not None and (now - last_tick).total_seconds() > sleep_gap:
        mins = (now - last_tick).total_seconds() / 60
        return Decision("restart", f"The computer was asleep or paused from {_ist(last_tick)} to {_ist(now)} "
                                   f"({mins:.0f} min); no jobs could run. Restarting to re-sync with Alpaca and "
                                   f"catch up.", "sleep")
    if (now - started_at).total_seconds() < startup_grace:
        return Decision("ok")
    if heartbeat_age is None or heartbeat_age > stale_after:
        what = "never" if heartbeat_age is None else f"{heartbeat_age / 60:.0f} min ago"
        return Decision("restart", f"No scheduler job has run for over {stale_after / 60:.0f} min "
                                   f"(last heartbeat: {what}). Restarting the trading app.", "stuck")
    return Decision("ok")


def log_restart(session: Session, d: Decision, settings=None, now: Optional[datetime] = None) -> None:
    """Record the restart (dashboard log) and email an alert if BUILDER_ALERT_EMAIL is configured."""
    now = now or datetime.now(timezone.utc)
    session.add(RunLog(job="watchdog", status="error" if d.kind == "stuck" else "warning", message=d.reason))
    session.commit()
    if settings is None:
        return
    to = getattr(settings, "BUILDER_ALERT_EMAIL", "")
    if not (to and settings.GMAIL_ADDRESS and settings.GMAIL_APP_PASSWORD):
        return
    try:
        from app.email_io.smtp import send_email
        send_email(session, to=to, subject=f"Anchorline watchdog: restarted the trading app ({d.kind})",
                   text=d.reason, html=None, kind="alert", settings=settings,
                   message_id=f"<anchorline-watchdog-{now.strftime('%Y%m%d%H%M%S')}@anchorline.pilot>")
    except Exception as e:  # noqa: BLE001 - an alert failure must never stop the watchdog
        log.warning("watchdog alert email failed: %s", e)
