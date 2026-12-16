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
EVERY_MIN = 45  # owner's choice (16 Dec 2026): the frequent jobs run every 45 min, not every 5 min


def every_45(offset: int = 0, hours: str = "0-23", second: int = 0, day_of_week: str | None = None) -> dict:
    """A true every-45-minutes clock (00:00+offset, 00:45, 01:30, ... repeats daily since 1440/45 = 32),
    limited to `hours` ("a-b"). Returned as {"EVERY": [cron kwargs, ...]} and combined with OrTrigger."""
    lo, hi = (int(x) for x in hours.split("-"))
    by_minute: dict[int, list[int]] = {}
    for m in range(offset, 24 * 60, EVERY_MIN):
        h, mm = divmod(m, 60)
        if lo <= h <= hi:
            by_minute.setdefault(mm, []).append(h)
    crons = []
    for mm, hs in sorted(by_minute.items()):
        kw = dict(hour=",".join(map(str, hs)), minute=str(mm), second=str(second))
        if day_of_week:
            kw["day_of_week"] = day_of_week
        crons.append(kw)
    return {"EVERY": crons}

# (job id, function, lock, cron kwargs)
SCHEDULE = [
    ("news", jobs.news, A, every_45()),
    ("analysis", jobs.analysis, A, every_45(offset=3, hours="6-15", day_of_week=WD)),  # 3 min after news
    ("entries", jobs.entries, T, "ENTRIES"),  # 09:45, then every 15 min; run_entries enforces the cutoff
    # every 45 min (09:45 ... 15:00, 15:45 = must-sell time) + one safety run at 15:50 before the close
    ("exits", jobs.exits, T, {"EVERY": every_45(hours="9-15", day_of_week=WD)["EVERY"]
                              + [dict(day_of_week=WD, hour="15", minute="50")]}),
    ("final_selloff", jobs.final_selloff, T, dict(day_of_week="fri", hour="15", minute="45", second="30")),
    ("eod_cancel", jobs.eod_cancel, T, dict(day_of_week=WD, hour="15", minute="55")),
    ("reconcile", jobs.reconcile_job, T, dict(minute="2-59/10")),
    ("snapshot_market", jobs.snapshot, None, every_45(offset=1, hours="9-16", day_of_week=WD)),
    ("snapshot_hourly", jobs.snapshot_offhours, None, dict(minute="7")),
    ("calendar_check", jobs.calendar_check, None, dict(day_of_week=WD, hour="8", minute="0")),
    ("publish", jobs.publish, None, dict(minute="*/2", second="40")),
    ("heartbeat", jobs.heartbeat, None, dict(minute="*", second="20")),
    # Render free plan sleeps after 15 min without visits: visit our own public URL (no-op off Render).
    # Must stay under 15 min, otherwise the whole service (and every job) goes to sleep.
    ("keep_awake", jobs.keep_awake, None, dict(minute="*/10", second="40")),
    # inbox may sell (rule change -> run_exits), so it shares the trading lock
    ("inbox", jobs.inbox, T, every_45(second=30)),
]
MISFIRE_GRACE_S = 900  # after a short pause, a missed run still happens (up to 15 min late) instead of being skipped


def build_scheduler(startup_jobs: bool = True) -> BackgroundScheduler:
    sched = BackgroundScheduler(timezone=TZ, job_defaults={"coalesce": True, "max_instances": 1,
                                                           "misfire_grace_time": MISFIRE_GRACE_S})
    for job_id, fn, lock, trig in SCHEDULE:
        trigger = (OrTrigger([CronTrigger(timezone=TZ, day_of_week=WD, hour=9, minute=45),
                              CronTrigger(timezone=TZ, day_of_week=WD, hour="10-14", minute="0,15,30,45")])
                   if trig == "ENTRIES"
                   else OrTrigger([CronTrigger(timezone=TZ, **kw) for kw in trig["EVERY"]]) if "EVERY" in trig
                   else CronTrigger(timezone=TZ, **trig))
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
