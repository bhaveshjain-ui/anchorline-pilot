"""19:00 IST daily email report: content (busy and quiet days), send-once, failures, schedule."""
import smtplib
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from app.config import Settings
from app.email_io.smtp import EmailNotConfigured, send_email
from app.models import EmailRecord, EquitySnapshot, LearningLog, RunLog, Signal, NewsItem, Source, Trade
from app.reporting.daily import build_report, short_reason
from app.reporting.send_daily import report_message_id, send_daily_report
from scripts.init_db import seed

IST = ZoneInfo("Asia/Kolkata")
UTC = timezone.utc
NOW = datetime(2026, 12, 16, 19, 0, tzinfo=IST).astimezone(UTC)          # Wed 19:00 IST
CFG = Settings(_env_file=None, GMAIL_ADDRESS="bot@example.com", GMAIL_APP_PASSWORD="app-pass",
               REPORT_TO="squad_1@pg27.mesaschool.co", PUBLISH_URL="https://anchorline-pilot-two.vercel.app")
REASON = ("Acme won a $2 billion defence contract. The market has not priced it in yet. Risk: delays. "
          "| Event: contract. Score 0.6 News: https://example.com/acme-wins-big-contract")


class FakeSMTP:
    sent: list = []
    fail_with = None
    logins = 0

    def __init__(self, host, port, timeout):
        self.host, self.port = host, port

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def login(self, user, pw):
        FakeSMTP.logins += 1
        if FakeSMTP.fail_with:
            raise FakeSMTP.fail_with

    def send_message(self, msg):
        FakeSMTP.sent.append(msg)


@pytest.fixture(autouse=True)
def _reset():
    FakeSMTP.sent, FakeSMTP.fail_with, FakeSMTP.logins = [], None, 0


class Prices:
    def get_latest_price(self, sym):
        return {"ACME": 55.0, "OLDY": 18.0}.get(sym)


def _src(session):
    return session.scalar(select(Source))


def _trade(session, sym, entry, entry_time, status="open", exit_price=None, exit_time=None, pnl=None, pct=None):
    t = Trade(symbol=sym, qty=10, entry_price=entry, entry_time=entry_time, status=status, reason_text=REASON,
              news_url=f"https://example.com/news/{sym.lower()}-wins-big-contract", source_id=_src(session).id,
              exit_price=exit_price, exit_time=exit_time, realized_pnl=pnl, realized_pnl_pct=pct,
              exit_reason="Take-profit target +4% reached" if status == "closed" else None,
              deadline_date=(entry_time + timedelta(days=3)).date())
    session.add(t)
    session.commit()
    return t


def test_busy_day_lists_buys_sells_and_earlier_trades(session):
    seed(session)
    session.add(EquitySnapshot(ts=NOW - timedelta(hours=2), equity=101_000, cash=60_000, positions_value=41_000))
    _trade(session, "ACME", 50.0, NOW - timedelta(hours=5))                                  # bought today
    _trade(session, "SOLD", 20.0, NOW - timedelta(days=2), status="closed", exit_price=20.8,
           exit_time=NOW - timedelta(hours=6), pnl=8.0, pct=4.0)                              # sold today
    _trade(session, "OLDY", 20.0, NOW - timedelta(days=2))                                   # earlier, still open
    session.add(LearningLog(ts=NOW - timedelta(hours=6), source_id=_src(session).id, old_trust=0.7, new_trust=0.75,
                            explanation="SOLD beat SPY"))
    session.commit()
    rep = build_report(session, now=NOW, broker=Prices(), settings=CFG)
    t = rep.text
    assert not rep.quiet and "1 bought, 1 sold" in rep.subject and "$101,000.00" in rep.subject
    assert "ACME: 10 shares at $50.00" in t and "now $55.00 (+10.00%)" in t
    assert "Why: Acme won a $2 billion defence contract." in t and "Score" not in t.split("BOUGHT")[1].split("SOLD")[0]
    assert "News: https://example.com/news/acme-wins-big-contract" in t
    assert "SOLD: 10 shares, bought $20.00, sold $20.80" in t and "+$8.00 (+4.00%)" in t and "Take-profit" in t
    assert "OLDY: 10 shares bought at $20.00" in t and "-$20.00 (-10.00%) so far" in t
    assert "1 of 20 target" in t and "0.70 -> 0.75" in t
    assert "Live dashboard: https://anchorline-pilot-two.vercel.app" in t
    assert '<a href="https://example.com/news/acme-wins-big-contract">' in rep.html


def test_quiet_day_still_reports_and_says_why(session):
    seed(session)
    n = NewsItem(source_id=_src(session).id, url="https://example.com/news/x-files-routine-8k-123456",
                 headline="X files 8-K", published_at=NOW - timedelta(hours=3), symbols=["X"])
    session.add(n)
    session.commit()
    session.add_all([Signal(news_item_id=n.id, symbol="X", direction="skip", status="rejected",
                            rejection_reason="Filter: routine 8-K", created_at=NOW - timedelta(hours=3)),
                     Signal(news_item_id=n.id, symbol="X", direction="skip", status="rejected",
                            rejection_reason="AI decided SKIP: already priced in", created_at=NOW - timedelta(hours=3))])
    session.commit()
    rep = build_report(session, now=NOW, settings=CFG)
    assert rep.quiet and "quiet day, no trades" in rep.subject
    assert "WHY NOTHING WAS DONE" in rep.text and "Nothing bought." in rep.text and "Nothing sold." in rep.text
    assert "1 idea(s): not important enough" in rep.text and "1 idea(s): the AI read the story" in rep.text
    assert "no trade beats a bad trade" in rep.text


def test_quiet_day_with_no_news_at_all(session):
    seed(session)
    rep = build_report(session, now=NOW, settings=CFG)
    assert rep.quiet and "No new stories" in rep.text and "nothing to sell" in rep.text


def test_html_escapes_untrusted_text(session):
    seed(session)
    t = _trade(session, "ACME", 50.0, NOW - timedelta(hours=5))
    t.reason_text = "<script>alert(1)</script> Big contract won today. More text."
    session.commit()
    rep = build_report(session, now=NOW, settings=CFG)
    assert "<script>" not in rep.html and "&lt;script&gt;" in rep.html


def test_short_reason_keeps_first_sentences():
    assert short_reason(REASON) == "Acme won a $2 billion defence contract. The market has not priced it in yet. Risk: delays."
    long = " ".join(f"Sentence number {i} is here and it is fairly long to fill space." for i in range(20))
    assert len(short_reason(long)) <= 360 and short_reason(long).endswith(".")


def test_sends_once_per_day_to_karthik(session):
    seed(session)
    assert send_daily_report(session, now=NOW, settings=CFG, smtp_factory=FakeSMTP) == "sent"
    assert send_daily_report(session, now=NOW + timedelta(minutes=30), settings=CFG, smtp_factory=FakeSMTP) == "already_sent"
    assert len(FakeSMTP.sent) == 1
    msg = FakeSMTP.sent[0]
    assert msg["To"] == "squad_1@pg27.mesaschool.co" and msg["Message-ID"] == report_message_id(NOW.astimezone(IST).date())
    assert msg.get_body(("plain",)) and msg.get_body(("html",))
    rec = session.scalar(select(EmailRecord))
    assert rec.direction == "out" and rec.action_taken == "sent" and rec.classification == "daily_report"
    assert session.scalar(select(RunLog).where(RunLog.job == "email.daily_report", RunLog.status == "ok"))


def test_not_configured_is_logged_not_silent(session):
    seed(session)
    s = Settings(_env_file=None, REPORT_TO="squad_1@pg27.mesaschool.co")
    with pytest.raises(EmailNotConfigured):
        send_daily_report(session, now=NOW, settings=s, smtp_factory=FakeSMTP)
    err = session.scalar(select(RunLog).where(RunLog.job == "email.daily_report", RunLog.status == "error"))
    assert "GMAIL_APP_PASSWORD" in err.message and not FakeSMTP.sent


def test_wrong_password_not_retried_and_logged_without_password(session):
    seed(session)
    FakeSMTP.fail_with = smtplib.SMTPAuthenticationError(535, b"Username and Password not accepted")
    from app.retry import ExternalCallError
    with pytest.raises(ExternalCallError, match="SMTPAuthenticationError"):
        send_daily_report(session, now=NOW, settings=CFG, smtp_factory=FakeSMTP)
    assert FakeSMTP.logins == 1
    err = session.scalar(select(RunLog).where(RunLog.job == "email.daily_report", RunLog.status == "error"))
    assert "app-pass" not in err.message
    assert session.scalar(select(EmailRecord)).action_taken.startswith("failed")
    FakeSMTP.fail_with = None  # a later run (password fixed) sends it
    assert send_daily_report(session, now=NOW, settings=CFG, smtp_factory=FakeSMTP) == "sent"


def test_network_error_is_retried(session):
    seed(session)
    calls = {"n": 0}

    class Flaky(FakeSMTP):
        def login(self, user, pw):
            calls["n"] += 1
            if calls["n"] == 1:
                raise OSError("connection reset")

    assert send_email(session, to="a@b.co", subject="s", text="t", html=None, message_id="<m1@x>", kind="test",
                      settings=CFG, smtp_factory=Flaky, sleep=lambda x: None) == "sent"
    assert calls["n"] == 2


def test_report_days_cover_pilot_plus_saturday(session):
    seed(session)
    before = datetime(2026, 12, 13, 19, 0, tzinfo=IST)
    saturday = datetime(2026, 12, 19, 19, 0, tzinfo=IST)
    sunday = datetime(2026, 12, 20, 19, 0, tzinfo=IST)
    assert send_daily_report(session, now=before, settings=CFG, smtp_factory=FakeSMTP) == "outside_window"
    assert send_daily_report(session, now=saturday, settings=CFG, smtp_factory=FakeSMTP) == "sent"
    assert send_daily_report(session, now=sunday, settings=CFG, smtp_factory=FakeSMTP) == "outside_window"


def test_scheduler_runs_report_at_1900_ist_and_tolerates_sleep():
    from app.scheduler.runner import build_scheduler
    sch = build_scheduler(startup_jobs=False)
    job = sch.get_job("daily_report")
    nxt = job.trigger.get_next_fire_time(None, datetime(2026, 12, 16, 10, 0, tzinfo=IST))
    assert nxt.astimezone(IST).hour == 19 and nxt.astimezone(IST).minute == 0
    assert job.misfire_grace_time >= 3 * 3600
