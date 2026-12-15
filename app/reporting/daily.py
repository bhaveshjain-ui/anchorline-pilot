"""19:00 IST daily email report: what was bought/sold in the last 24 hours, why, and what happened to
earlier trades. On a quiet day it still says that nothing was done and why.

Read-only: builds text from the database (and, if a broker is given, latest prices for open positions).
Sending lives in app.email_io.smtp; scheduling in app.scheduler (job "daily_report", 19:00 Asia/Kolkata)."""
from __future__ import annotations

import html
import logging
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.models import CostLedger, EquitySnapshot, LearningLog, Signal, Source, SystemFlag, Trade
from app.risk.calendar import is_trading_day
from app.rules import get_active_rules

log = logging.getLogger(__name__)
IST = ZoneInfo("Asia/Kolkata")
ET = ZoneInfo("America/New_York")
UTC = timezone.utc
TARGET_ROUND_TRIPS = 20


@dataclass
class Report:
    report_date: date            # IST date the report is sent
    subject: str
    text: str
    html: str
    quiet: bool
    counts: dict = field(default_factory=dict)


def _aware(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _money(x) -> str:
    return "n/a" if x is None else f"${float(x):,.2f}"


def _signed(x, pct: bool = False) -> str:
    if x is None:
        return "n/a"
    x = float(x)
    return f"{x:+.2f}%" if pct else (f"+${x:,.2f}" if x >= 0 else f"-${-x:,.2f}")


def _when(dt: Optional[datetime]) -> str:
    dt = _aware(dt)
    if dt is None:
        return "n/a"
    return f"{dt.astimezone(ET):%a %d %b %H:%M} ET ({dt.astimezone(IST):%H:%M} IST)"


def short_reason(reason_text: str, max_chars: int = 360) -> str:
    """First sentences of the written reason (before the score details), cut at a sentence end."""
    import re
    core = (reason_text or "").split(" | ")[0].split(" News: ")[0].strip()
    out = ""
    for sent in re.split(r"(?<=[.!?])\s+", core):
        if out and len(out) + len(sent) + 1 > max_chars:
            break
        out = f"{out} {sent}".strip()
        if out.count(". ") + 1 >= 2 and len(out) > 160:
            break
    return out[:max_chars]


def _reason_bucket(reason: str) -> str:
    r = (reason or "").strip()
    if r.startswith("Filter"):
        return "not important enough (routine filing, minor update or no concrete facts)"
    if r.startswith("AI decided SKIP"):
        return "the AI read the story and decided not to buy"
    if r.startswith("Pre-check"):
        return "failed a basic check before the AI (penny stock, too little trading, or no direct story link)"
    if r.startswith("Already") and "buys today" in r:
        return "daily buy limit already reached"
    return "refused by the risk rules: " + r[:90]


def build_report(session: Session, now: Optional[datetime] = None, broker=None,
                 settings: Optional[Settings] = None) -> Report:
    s = settings or get_settings()
    now = (now or datetime.now(UTC)).astimezone(UTC)
    since = now - timedelta(hours=24)
    rules = get_active_rules(session)
    starting = float(getattr(rules, "starting_equity", 100_000) or 100_000)
    pilot_end = date.fromisoformat(rules.pilot_end_date)
    today_ist = now.astimezone(IST).date()

    def in_window(dt):
        dt = _aware(dt)
        return dt is not None and since <= dt <= now

    trades = list(session.scalars(select(Trade).where(Trade.status != "cancelled").order_by(Trade.id)))
    sources = {x.id: x.name for x in session.scalars(select(Source))}
    bought = [t for t in trades if in_window(t.entry_time)]
    sold = [t for t in trades if t.status == "closed" and in_window(t.exit_time)]
    still_open = [t for t in trades if t.status == "open" and t not in bought]
    closed_all = [t for t in trades if t.status == "closed"]

    prices: dict[str, Optional[float]] = {}
    if broker is not None:
        for t in [*bought, *still_open]:
            if t.symbol not in prices:
                try:
                    prices[t.symbol] = broker.get_latest_price(t.symbol)
                except Exception as e:  # noqa: BLE001 - report still goes out without live prices
                    log.warning("price for %s failed: %s", t.symbol, e)
                    prices[t.symbol] = None

    snap = session.scalar(select(EquitySnapshot).order_by(EquitySnapshot.ts.desc()).limit(1))
    equity = float(snap.equity) if snap else None
    cash = float(snap.cash) if snap else None
    realized = sum(float(t.realized_pnl or 0) for t in closed_all)
    ai_cost = float(session.scalar(select(func.coalesce(func.sum(CostLedger.usd), 0)).where(
        CostLedger.date >= since.date(), CostLedger.date <= now.date())) or 0)
    ai_total = float(session.scalar(select(func.coalesce(func.sum(CostLedger.usd), 0))) or 0)

    signals = [x for x in session.scalars(select(Signal).where(Signal.created_at >= since))
               if in_window(x.created_at)]
    rejected = Counter(_reason_bucket(x.rejection_reason) for x in signals if x.status == "rejected")
    ideas_waiting = sum(1 for x in signals if x.status == "new" and x.direction == "long")
    learned = [x for x in session.scalars(select(LearningLog).order_by(LearningLog.ts)) if in_window(x.ts)]
    halted = {f.key: f.value for f in session.scalars(select(SystemFlag))}
    quiet = not bought and not sold

    # ------------------------------------------------------------------ text
    L: list[str] = []
    L.append(f"Anchorline Pilot - daily report for {today_ist:%A %d %b %Y} (19:00 IST)")
    L.append("Paper trading only (Alpaca paper account, no real money).")
    L.append(f"Covers the last 24 hours: {_when(since)} to {_when(now)}.")
    L.append("")
    L.append("SUMMARY")
    L.append(f"- Portfolio value: {_money(equity)} (started at {_money(starting)}; "
             f"change {_signed(None if equity is None else equity - starting)})")
    L.append(f"- Cash: {_money(cash)}")
    L.append(f"- Bought: {len(bought)}   Sold: {len(sold)}   Still holding: {len(still_open) + len(bought)}")
    L.append(f"- Completed round trips (bought and sold): {len(closed_all)} of {TARGET_ROUND_TRIPS} target; "
             f"realised profit/loss so far {_signed(realized)}")
    L.append(f"- AI running cost: {_money(ai_cost)} in this period, {_money(ai_total)} in total")
    L.append("")

    L.append("BOUGHT")
    if not bought:
        L.append("- Nothing bought.")
    for t in bought:
        px = prices.get(t.symbol)
        move = (f"; now {_money(px)} ({_signed((px / float(t.entry_price) - 1) * 100, True)})"
                if px and t.entry_price else "")
        L.append(f"- {t.symbol}: {float(t.qty):g} shares at {_money(t.entry_price)} on {_when(t.entry_time)}{move}")
        L.append(f"  Why: {short_reason(t.reason_text)}")
        L.append(f"  News: {t.news_url}")
        L.append(f"  Source: {sources.get(t.source_id, 'n/a')}; must be sold by {t.deadline_date or 'n/a'}")
    L.append("")

    L.append("SOLD")
    if not sold:
        L.append("- Nothing sold.")
    for t in sold:
        L.append(f"- {t.symbol}: {float(t.qty):g} shares, bought {_money(t.entry_price)}, sold {_money(t.exit_price)} "
                 f"on {_when(t.exit_time)}: {_signed(t.realized_pnl)} ({_signed(t.realized_pnl_pct, True)})")
        L.append(f"  Why sold: {t.exit_reason or 'n/a'}")
        L.append(f"  Original news: {t.news_url}")
    L.append("")

    L.append("EARLIER TRADES STILL OPEN")
    if not still_open:
        L.append("- None.")
    for t in still_open:
        px = prices.get(t.symbol)
        if px and t.entry_price:
            pnl = (px - float(t.entry_price)) * float(t.qty)
            state = f"now {_money(px)}, {_signed(pnl)} ({_signed((px / float(t.entry_price) - 1) * 100, True)}) so far"
        else:
            state = "latest price not available"
        L.append(f"- {t.symbol}: {float(t.qty):g} shares bought at {_money(t.entry_price)} on {_when(t.entry_time)}; "
                 f"{state}; must be sold by {t.deadline_date or 'n/a'}")
        L.append(f"  News: {t.news_url}")
    L.append("")

    if quiet:
        L.append("WHY NOTHING WAS DONE")
        prev_et = now.astimezone(ET).date() - timedelta(days=1)
        if halted.get("trading_enabled") == "false" or halted.get("buying_halted") == "true":
            L.append("- New buying was switched off (safety switch). Selling stays allowed.")
        if not is_trading_day(prev_et) and not is_trading_day(now.astimezone(ET).date()):
            L.append("- The US market was closed (weekend or holiday).")
        if not signals:
            L.append("- No new stories about tradable US stocks were analysed in this period.")
        for why, n in rejected.most_common(5):
            L.append(f"- {n} idea(s): {why}")
        if ideas_waiting:
            L.append(f"- {ideas_waiting} buy idea(s) scored below the bar or arrived after the day's last buy time.")
        if not still_open:
            L.append("- With nothing held, there was nothing to sell.")
        else:
            L.append("- No holding hit its profit target, stop-loss or must-sell-by day, so nothing was sold.")
        L.append("We only trade when a specific, checkable news event supports it: no trade beats a bad trade.")
        L.append("")
    elif rejected:
        L.append("IDEAS NOT TAKEN")
        for why, n in rejected.most_common(4):
            L.append(f"- {n}: {why}")
        L.append("")

    if learned:
        L.append("SOURCE TRUST UPDATES (learning from closed trades)")
        for x in learned:
            L.append(f"- {sources.get(x.source_id, x.source_id)}: {x.old_trust:.2f} -> {x.new_trust:.2f}. "
                     f"{(x.explanation or '')[:200]}")
        L.append("")

    if today_ist > pilot_end:
        L.append("The pilot week has ended; all positions were to be sold by Friday 15:45 ET.")
        L.append("")
    if s.DASHBOARD_PUBLIC_URL or s.PUBLISH_URL:
        L.append(f"Live dashboard: {s.DASHBOARD_PUBLIC_URL or s.PUBLISH_URL}")
    L.append("This report is generated automatically by the Anchorline Pilot system.")
    text = "\n".join(L)

    subject = (f"Anchorline Pilot daily report {today_ist:%a %d %b}: "
               + ("quiet day, no trades" if quiet else f"{len(bought)} bought, {len(sold)} sold")
               + f" | portfolio {_money(equity)}")
    return Report(report_date=today_ist, subject=subject, text=text, html=_to_html(text), quiet=quiet,
                  counts={"bought": len(bought), "sold": len(sold), "open": len(still_open) + len(bought),
                          "closed_total": len(closed_all)})


def _to_html(text: str) -> str:
    """Same content as the text part; headings bold, links clickable. Everything is escaped."""
    out = []
    for line in text.split("\n"):
        esc = html.escape(line)
        if line.isupper() and line.strip():
            out.append(f"<h3 style='margin:16px 0 4px'>{esc}</h3>")
            continue
        for prefix in ("News: ", "Original news: ", "Live dashboard: "):
            if line.strip().startswith(prefix):
                url = line.strip()[len(prefix):]
                if url.startswith(("http://", "https://")):
                    esc = esc.replace(html.escape(url), f"<a href=\"{html.escape(url, quote=True)}\">{html.escape(url)}</a>")
        out.append(f"<div>{esc or '&nbsp;'}</div>")
    return ("<!doctype html><html><body style='font-family:Arial,sans-serif;font-size:14px;line-height:1.45'>"
            + "\n".join(out) + "</body></html>")
