"""Builds the APScheduler with all jobs (times in America/New_York)."""
from __future__ import annotations

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from app.scheduler import jobs

TZ = "America/New_York"
WEEKDAYS = "mon-fri"

# (job id, function, trigger kwargs)
SCHEDULE = [
    ("news_cycle_market", jobs.news_cycle, dict(day_of_week=WEEKDAYS, hour="7-15", minute="*/5")),
    ("news_cycle_offhours", jobs.news_cycle, dict(hour="0-6,16-23", minute="0,30")),
    ("entries", jobs.entries, dict(day_of_week=WEEKDAYS, hour="9-15", minute="0,15,30,45")),
    ("exits", jobs.exits, dict(day_of_week=WEEKDAYS, hour="9-15", minute="*/5")),
    ("eod_cancel", jobs.eod_cancel, dict(day_of_week=WEEKDAYS, hour="15", minute="55")),
    ("snapshot_market", jobs.snapshot, dict(day_of_week=WEEKDAYS, hour="9-16", minute="*/5")),
    ("snapshot_hourly", jobs.snapshot, dict(minute="7")),
    ("calendar_check", jobs.calendar_check, dict(day_of_week=WEEKDAYS, hour="8", minute="0")),
]


def build_scheduler() -> BackgroundScheduler:
    sched = BackgroundScheduler(timezone=TZ, job_defaults={"coalesce": True, "max_instances": 1,
                                                           "misfire_grace_time": 120})
    for job_id, fn, trig in SCHEDULE:
        sched.add_job(jobs.safe_job, CronTrigger(timezone=TZ, **trig), args=[job_id, fn], id=job_id,
                      name=job_id, replace_existing=True)
    return sched
