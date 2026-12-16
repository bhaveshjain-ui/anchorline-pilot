"""Watchdog: detects sleep and a stuck scheduler, logs every restart, never alerts without config."""
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app.config import Settings
from app.models import RunLog
from app.watchdog import decide, heartbeat_age_s, log_restart, record_heartbeat

UTC = timezone.utc
T0 = datetime(2026, 12, 15, 19, 45, tzinfo=UTC)   # 01:15 IST


def test_heartbeat_roundtrip(session):
    assert heartbeat_age_s(session, T0) is None
    record_heartbeat(session, T0)
    assert heartbeat_age_s(session, T0 + timedelta(seconds=90)) == 90
    record_heartbeat(session, T0 + timedelta(minutes=5))
    assert heartbeat_age_s(session, T0 + timedelta(minutes=5)) == 0


def test_sleep_gap_triggers_restart_like_last_night():
    """Last night: lid closed 01:15 IST, woke 11:41 IST -> one 10-hour gap between 60 s ticks."""
    woke = datetime(2026, 12, 16, 6, 11, tzinfo=UTC)
    d = decide(now=woke, last_tick=T0, heartbeat_age=10 * 3600, started_at=T0 - timedelta(hours=2))
    assert d.action == "restart" and d.kind == "sleep"
    assert "asleep" in d.reason and "01:15 IST" in d.reason and "11:41 IST" in d.reason


def test_stuck_scheduler_triggers_restart_after_10_minutes():
    started = T0 - timedelta(hours=1)
    ok = decide(now=T0, last_tick=T0 - timedelta(seconds=60), heartbeat_age=9 * 60, started_at=started)
    stuck = decide(now=T0, last_tick=T0 - timedelta(seconds=60), heartbeat_age=11 * 60, started_at=started)
    never = decide(now=T0, last_tick=T0 - timedelta(seconds=60), heartbeat_age=None, started_at=started)
    assert ok.action == "ok"
    assert stuck.action == "restart" and stuck.kind == "stuck" and "10 min" in stuck.reason
    assert never.action == "restart"


def test_fresh_start_gets_grace_period():
    d = decide(now=T0, last_tick=T0 - timedelta(seconds=60), heartbeat_age=None, started_at=T0 - timedelta(minutes=2))
    assert d.action == "ok"


def test_normal_ticks_are_ok():
    d = decide(now=T0, last_tick=T0 - timedelta(seconds=61), heartbeat_age=30, started_at=T0 - timedelta(hours=3))
    assert d.action == "ok"


def test_restart_is_logged_and_no_email_without_config(session):
    d = decide(now=T0, last_tick=T0 - timedelta(hours=1), heartbeat_age=3600, started_at=T0 - timedelta(hours=2))
    log_restart(session, d, Settings(_env_file=None))
    row = session.scalar(select(RunLog).where(RunLog.job == "watchdog"))
    assert row.status == "warning" and "asleep" in row.message


def test_scheduler_has_heartbeat_catchup_and_longer_grace():
    from app.scheduler.runner import build_scheduler
    sch = build_scheduler(startup_jobs=True)
    ids = {j.id for j in sch.get_jobs()}
    assert {"heartbeat", "reconcile_startup", "news_startup", "exits_startup"} <= ids
    assert sch._job_defaults["misfire_grace_time"] >= 600


def test_launcher_keeps_display_awake_and_runs_watchdog():
    src = open("scripts/run_live.py", encoding="utf-8").read()
    assert "ES_DISPLAY_REQUIRED" in src and "watchdog_loop" in src and "assert_paper_only()" in src
