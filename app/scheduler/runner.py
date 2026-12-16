"""Builds the APScheduler with all jobs (cron times in America/New_York)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.combining import OrTrigger
from apscheduler.triggers.date import DateTrigger

from app.scheduler import jobs

TZ = "America/New_York"
IST = "Asia/Kolkata"
REPORT_LATE_OK_S = 4 * 3600  # if the laptop slept through 19:00 IST, still send the report up to 4 h late
WD = "mon-fri"
T, A = jobs.TRADING_LOCK, jobs.AI_LOCK

# (job id, function, lock, cron kwargs)
SCHEDULE = [
    ("news", jobs.news, A, dict(minute="*/5")),
    ("analysis", jobs.analysis, A, dict(day_of_week=WD, hour="6-15", minute="1-59/5")),
    ("entries", jobs.entries, T, "ENTRIES"),  # 09:45, then every 15 min; run_entries enforces the cutoff
    ("exits", jobs.exits, T, dict(day_of_week=WD, hour="9-15", minute="*/5")),
    ("final_selloff", jobs.final_selloff, T, dict(day_of_week="fri", hour="15", minute="45", second="30")),
    ("eod_cancel", jobs.eod_cancel, T, dict(day_of_week=WD, hour="15", minute="55")),
    ("reconcile", jobs.reconcile_job, T, dict(minute="2-59/10")),
    ("snapshot_market", jobs.snapshot, None, dict(day_of_week=WD, hour="9-16", minute="*/5")),
    ("snapshot_hourly", jobs.snapshot_offhours, None, dict(minute="7")),
    ("calendar_check", jobs.calendar_check, None, dict(day_of_week=WD, hour="8", minute="0")),
    ("publish", jobs.publish, None, dict(minute="*/2", second="40")),
    ("heartbeat", jobs.heartbeat, None, dict(minute="*", second="20")),
    # Render free plan sleeps after 15 min without visits: visit our own public URL (no-op off Render)
    ("keep_awake", jobs.keep_awake, None, dict(minute="*/5", second="40")),
    # inbox may sell (rule change -> run_exits), so it shares the trading lock
    ("inbox", jobs.inbox, T, dict(minute="*/5", second="30")),
]
MISFIRE_GRACE_S = 900  # after a short pause, a missed run still happens (up to 15 min late) instead of being skipped


def build_scheduler(startup_jobs: bool = True) -> BackgroundScheduler:
    sched = BackgroundScheduler(timezone=TZ, job_defaults={"coalesce": True, "max_instances": 1,
                                                           "misfire_grace_time": MISFIRE_GRACE_S})
    for job_id, fn, lock, trig in SCHEDULE:
        trigger = (OrTrigger([CronTrigger(timezone=TZ, day_of_week=WD, hour=9, minute=45),
                              CronTrigger(timezone=TZ, day_of_week=WD, hour="10-14", minute="0,15,30,45")])
                   if trig == "ENTRIES" else CronTrigger(timezone=TZ, **trig))
        sched.add_job(jobs.safe_job, trigger, args=[job_id, fn, lock], id=job_id,
                      name=job_id, replace_existing=True)
    sched.add_job(jobs.safe_job, CronTrigger(timezone=IST, hour=19, minute=0),
                  args=["daily_report", jobs.daily_report, None], id="daily_report", name="daily_report",
                  replace_existing=True, misfire_grace_time=REPORT_LATE_OK_S)
    if startup_jobs:  # after a (re)start: claim the trading lease, sync with Alpaca, then news, then sells
        soon = datetime.now(timezone.utc) + timedelta(seconds=5)
        sched.add_job(jobs.safe_job, DateTrigger(soon - timedelta(seconds=3)),
                      args=["claim_startup", jobs.claim_startup, None], id="claim_startup")
        sched.add_job(jobs.safe_job, DateTrigger(soon), args=["reconcile_startup", jobs.reconcile_job, T],
                      id="reconcile_startup")
        sched.add_job(jobs.safe_job, DateTrigger(soon + timedelta(seconds=20)),
                      args=["news_startup", jobs.news, A], id="news_startup")
        # catch up on sells at once (only acts while the market is open; risk guard + order ids prevent repeats)
        sched.add_job(jobs.safe_job, DateTrigger(soon + timedelta(seconds=40)),
                      args=["exits_startup", jobs.exits, T], id="exits_startup")
    return sched
