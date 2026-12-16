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


# ---------------------------------------------------------------- one trading copy at a time
from app.watchdog import LEASE_STALE_S, claim_trading, holds_trading, release_trading  # noqa: E402


def test_only_one_copy_can_hold_the_trading_lease(session):
    assert claim_trading(session, "laptop-1", T0)
    assert holds_trading(session, "laptop-1", T0)
    # a second copy (e.g. Render's new instance during a deploy) is refused while the first renews
    assert not claim_trading(session, "render-2", T0 + timedelta(seconds=60))
    assert claim_trading(session, "laptop-1", T0 + timedelta(seconds=60))
    assert not holds_trading(session, "render-2", T0 + timedelta(seconds=90))


def test_lease_taken_over_when_old_copy_stops(session):
    assert claim_trading(session, "laptop-1", T0)
    later = T0 + timedelta(seconds=LEASE_STALE_S + 1)
    assert not holds_trading(session, "laptop-1", later)          # expired: the old copy may not trade
    assert claim_trading(session, "render-2", later)
    assert holds_trading(session, "render-2", later)
    msg = session.scalar(select(RunLog).where(RunLog.job == "watchdog", RunLog.status == "ok")).message
    assert "taken over by render-2" in msg
    release_trading(session, "render-2")
    assert claim_trading(session, "laptop-3", later)              # released -> free at once


def test_not_owner_copy_skips_trading_jobs(session, monkeypatch):
    from app.scheduler import jobs
    monkeypatch.setattr(jobs, "SessionLocal", lambda: session)
    monkeypatch.setattr(session, "close", lambda: None)
    monkeypatch.setattr(jobs, "_is_owner", lambda: False)
    monkeypatch.setattr(jobs, "_last_not_owner_log", 0.0)
    ran = []
    jobs.safe_job("entries", lambda s: ran.append(1))
    jobs.safe_job("publish", lambda s: ran.append(2))      # dashboard upload is allowed on every copy
    assert ran == [2]
    assert "not the trading copy" in session.scalar(select(RunLog).where(RunLog.job == "entries")).message


def test_health_returns_503_when_scheduler_quiet(monkeypatch):
    from app.scheduler import jobs
    monkeypatch.setattr(jobs, "STARTED_AT", datetime.now(UTC) - timedelta(hours=1))
    monkeypatch.setattr(jobs, "_last_heartbeat", datetime.now(UTC) - timedelta(minutes=11))
    assert not jobs.scheduler_alive()
    monkeypatch.setattr(jobs, "_last_heartbeat", datetime.now(UTC) - timedelta(seconds=30))
    assert jobs.scheduler_alive()
    monkeypatch.setattr(jobs, "STARTED_AT", datetime.now(UTC))   # fresh start: grace period
    monkeypatch.setattr(jobs, "_last_heartbeat", None)
    assert jobs.scheduler_alive()


def test_alert_goes_to_bot_address_with_oauth(session, monkeypatch):
    sent = {}
    import app.email_io.smtp as smtp
    monkeypatch.setattr(smtp, "send_email", lambda session, **kw: sent.update(kw) or "sent")
    d = decide(now=T0, last_tick=T0 - timedelta(hours=1), heartbeat_age=3600, started_at=T0 - timedelta(hours=2))
    log_restart(session, d, Settings(_env_file=None, GMAIL_ADDRESS="bot@example.com", GMAIL_TOKEN_JSON='{"x":1}'))
    assert sent["to"] == "bot@example.com" and sent["kind"] == "alert"


def test_run_live_refuses_to_start_when_scheduler_off(monkeypatch):
    """The retired laptop copy must not start (only one copy may trade): RUN_SCHEDULER=false -> exit, no uvicorn."""
    import importlib.util
    import subprocess as sp
    from types import SimpleNamespace
    spec = importlib.util.spec_from_file_location("run_live_t", "scripts/run_live.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "assert_paper_only", lambda: None)
    monkeypatch.setattr(mod, "get_settings", lambda: SimpleNamespace(RUN_SCHEDULER=False, DASHBOARD_PUBLIC_URL="x"))
    def boom(*a, **k):
        raise AssertionError("must not start uvicorn")
    monkeypatch.setattr(sp, "Popen", boom)
    assert mod.main() == 0


def test_keep_awake_visits_own_public_url_only_on_render(monkeypatch):
    from types import SimpleNamespace
    from app.scheduler import jobs, runner
    calls = []
    http = SimpleNamespace(get=lambda url, timeout: calls.append(url) or SimpleNamespace(status_code=200))
    monkeypatch.delenv("RENDER_EXTERNAL_URL", raising=False)
    jobs.keep_awake(None, http=http)
    assert calls == []                                   # laptop / tests: nothing happens
    monkeypatch.setenv("RENDER_EXTERNAL_URL", "https://anchorline-pilot-x.onrender.com/")
    jobs.keep_awake(None, http=http)
    assert calls == ["https://anchorline-pilot-x.onrender.com/health"]
    assert "keep_awake" in jobs.OWNER_FREE_JOBS          # runs even on a copy that does not trade
    assert any(name == "keep_awake" for name, *_ in runner.SCHEDULE)


def test_takeover_after_startup_runs_alpaca_sync_and_exits(monkeypatch):
    """A new copy that only gets the lease after its start-up (old copy still running) catches up at once."""
    from app.scheduler import jobs
    ran = []
    monkeypatch.setattr("app.watchdog.claim_trading", lambda s, me, now=None: True)
    monkeypatch.setattr("app.watchdog.record_heartbeat", lambda s, now=None: None)
    monkeypatch.setattr(jobs, "safe_job", lambda name, fn, lock=None: ran.append(name))
    monkeypatch.setattr(jobs, "_was_owner", False)
    monkeypatch.setattr(jobs, "STARTED_AT", datetime.now(timezone.utc) - timedelta(minutes=4))
    jobs.heartbeat(None)
    assert ran == ["reconcile_takeover", "exits_takeover"]
    ran.clear()
    jobs.heartbeat(None)                      # already the owner: no repeat
    assert ran == []


def test_lease_released_on_shutdown(monkeypatch):
    from app.scheduler import jobs
    released = []
    monkeypatch.setattr("app.watchdog.release_trading", lambda s, me: released.append(me))
    jobs.release_lease()
    assert released == [jobs.INSTANCE_ID]
