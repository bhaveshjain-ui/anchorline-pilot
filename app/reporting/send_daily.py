"""Build and send the 19:00 IST daily report (once per IST date)."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Optional

from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.email_io.smtp import send_email
from app.models import RunLog
from app.reporting.daily import IST, build_report
from app.rules import get_active_rules


def report_message_id(d: date) -> str:
    return f"<anchorline-daily-report-{d.isoformat()}@anchorline.pilot>"


def in_report_window(session: Session, now: datetime, settings: Settings) -> bool:
    """Reports go out every evening from the pilot's first day until the evening after its last day
    (that Saturday report covers Friday's US session)."""
    d = now.astimezone(IST).date()
    end = date.fromisoformat(get_active_rules(session).pilot_end_date)
    return settings.PILOT_START <= d <= end + timedelta(days=1)


def send_daily_report(session: Session, now: Optional[datetime] = None, broker=None,
                      settings: Optional[Settings] = None, smtp_factory=None, force: bool = False) -> str:
    s = settings or get_settings()
    now = now or datetime.now(timezone.utc)
    if not force and not in_report_window(session, now, s):
        session.add(RunLog(job="daily_report", status="skipped", message="outside the pilot's report days"))
        session.commit()
        return "outside_window"
    rep = build_report(session, now=now, broker=broker, settings=s)
    kw = {"smtp_factory": smtp_factory} if smtp_factory else {}
    return send_email(session, to=s.REPORT_TO, subject=rep.subject, text=rep.text, html=rep.html,
                      message_id=report_message_id(rep.report_date), kind="daily_report", settings=s, **kw)
