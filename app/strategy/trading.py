"""Entry and exit logic. All limits come from the active RuleSet; all orders go through app/execution
(which runs the risk guard). Pure decision helpers (pace, size_factor, decide_exit) are unit-tested."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.broker.alpaca import BrokerError
from app.broker.types import FINAL_ORDER_STATUSES
from app.config import Settings
from app.execution.orders import build_portfolio_state, cancel_open_orders, execute_buy, execute_sell, remaining_qty
from app.execution.reconcile import reconcile
from app.models import NewsItem, OrderRecord, RunLog, Signal, Source, Trade
from app.risk.calendar import NYSE_HOLIDAYS, add_trading_days, is_trading_day
from app.risk.guard import BuyRequest, find_banned_holdings, find_trims
from app.rules import Rules, get_active_rules

log = logging.getLogger(__name__)
ET = ZoneInfo("America/New_York")


def _hm(s: str) -> time:
    h, m = s.split(":")
    return time(int(h), int(m))


def _aware(dt: Optional[datetime]) -> Optional[datetime]:
    return None if dt is None else (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc))


def _runlog(session: Session, job: str, status: str, msg: str) -> None:
    session.add(RunLog(job=job, status=status, message=msg[:4000]))
    session.commit()


# ------------------------------------------------------------------ pace toward the trade target
@dataclass
class Pace:
    completed: int
    open: int
    expected_by_today: float
    behind: bool
    day_index: int
    total_days: int


def pilot_days(start: date, end: date) -> list[date]:
    d, out = start, []
    while d <= end:
        if is_trading_day(d, NYSE_HOLIDAYS):
            out.append(d)
        d += timedelta(days=1)
    return out


def pace(session: Session, rules: Rules, today: date, pilot_start: date) -> Pace:
    days = pilot_days(pilot_start, date.fromisoformat(rules.pilot_end_date))
    idx = sum(1 for d in days if d <= today)
    completed = session.scalar(select(func.count()).select_from(Trade).where(Trade.status == "closed")) or 0
    open_ = session.scalar(select(func.count()).select_from(Trade).where(Trade.status.in_(("open", "pending")))) or 0
    expected = rules.min_completed_trades_target * idx / max(len(days), 1)
    return Pace(completed, open_, round(expected, 1), (completed + open_) < expected, idx, len(days))


def size_factor(confidence: float) -> float:
    """1.0 at confidence >= 0.9, scaling down to 0.5 at confidence <= 0.5."""
    return round(0.5 + 0.5 * min(max((confidence - 0.5) / 0.4, 0.0), 1.0), 3)


# ------------------------------------------------------------------ entries
def run_entries(session: Session, broker, now: Optional[datetime] = None, settings: Optional[Settings] = None) -> int:
    settings = settings or broker.settings
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    now_et = now.astimezone(ET)
    today = now_et.date()
    rules = get_active_rules(session)
    pilot_end = date.fromisoformat(rules.pilot_end_date)
    cutoff = _hm(rules.last_day_no_entries_after_et if today == pilot_end else rules.no_entries_after_et)
    if not is_trading_day(today) or not (_hm(rules.first_entry_et) <= now_et.time() < cutoff) or today > pilot_end:
        _runlog(session, "strategy.entries", "skipped", f"outside entry window ({now_et:%a %H:%M} ET)")
        return 0

    # expire ideas whose news is now too old
    max_age = timedelta(hours=rules.news_max_age_hours)
    for sig in session.scalars(select(Signal).where(Signal.status == "new")):
        if now - _aware(sig.news_item.published_at) > max_age:
            sig.status, sig.rejection_reason = "expired", f"News older than {rules.news_max_age_hours}h before it could be bought"
    session.commit()

    p = pace(session, rules, today, settings.PILOT_START)
    threshold = rules.min_score_floor if p.behind else rules.min_score
    cands = list(session.scalars(select(Signal).where(Signal.status == "new", Signal.direction == "long",
                                                      Signal.final_score >= threshold)
                                 .order_by(Signal.final_score.desc())))
    if not cands:
        _runlog(session, "strategy.entries", "ok", f"no ideas >= {threshold} (pace: {p.completed} done + {p.open} open, "
                                                   f"expected {p.expected_by_today} by today)")
        return 0
    try:
        equity = broker.get_account().equity
    except BrokerError as e:
        _runlog(session, "strategy.entries", "error", f"account unavailable: {e}")
        return 0

    bought = 0
    seen: set[str] = set()
    for sig in cands:
        if sig.symbol in seen:
            sig.status, sig.rejection_reason = "rejected", "Another idea for the same stock ranked higher"
            session.commit()
            continue
        seen.add(sig.symbol)
        news = sig.news_item
        src = session.get(Source, news.source_id)
        hold = min(sig.holding_days or rules.max_holding_trading_days, rules.max_holding_trading_days)
        if p.behind:
            hold = min(hold, 2)
        notional = equity * rules.target_position_pct / 100 * size_factor(sig.confidence or 0.5)
        reason = (f"{sig.thesis} | Event: {sig.event_type}. Score {sig.final_score:.2f} = confidence "
                  f"{sig.confidence:.2f} x {src.name} trust {src.trust_score:.2f} x freshness. "
                  f"Plan: hold up to {hold} trading day(s), target +{max(rules.take_profit_min_pct, sig.expected_move_pct or 0):.1f}%, "
                  f"stop -{rules.stop_loss_pct}%. News: {news.url}")
        res = execute_buy(session, broker, BuyRequest(sig.symbol, notional, news.url, reason, signal_id=sig.id),
                          source_id=src.id, now=now, settings=settings)
        if res.ok and res.trade_id:
            t = session.get(Trade, res.trade_id)
            t.deadline_date = min(t.deadline_date, add_trading_days(today, hold), pilot_end)
            session.commit()
            bought += 1
        elif res.decision is not None and any(k in " ".join(res.decision.reasons) for k in ("buys today", "Already holding", "switched off", "halted", "Kill switch")):
            break  # a limit that applies to every remaining idea
    _runlog(session, "strategy.entries", "ok", f"bought {bought} (threshold {threshold}, behind={p.behind})")
    return bought


# ------------------------------------------------------------------ exits
def decide_exit(trade: Trade, price: float, rules: Rules, now_et: datetime,
                expected_move_pct: Optional[float]) -> Optional[tuple[str, str]]:
    """Return (kind, plain-English reason) if this position must be sold now, else None."""
    entry = float(trade.entry_price or 0)
    if entry <= 0 or price <= 0:
        return None
    today, t = now_et.date(), now_et.time()
    final = _hm(rules.final_close_et)
    pilot_end = date.fromisoformat(rules.pilot_end_date)
    pnl = (price / entry - 1) * 100
    peak = max(float(trade.peak_price or entry), price)
    peak_gain = (peak / entry - 1) * 100
    if today >= pilot_end and t >= final:
        return "deadline_exit", f"Pilot ends {pilot_end}: selling everything by {rules.final_close_et} ET ({pnl:+.2f}%)"
    if trade.deadline_date and (today > trade.deadline_date or (today == trade.deadline_date and t >= final)):
        return "deadline_exit", f"Must-sell-by day {trade.deadline_date} reached ({pnl:+.2f}%)"
    if pnl <= -rules.stop_loss_pct:
        return "stop_exit", f"Stop loss: down {pnl:.2f}% (limit -{rules.stop_loss_pct}%)"
    target = max(rules.take_profit_min_pct, expected_move_pct or 0)
    if pnl >= target:
        return "target_exit", f"Take profit: up {pnl:+.2f}% (target +{target:.1f}%)"
    if peak_gain >= rules.trailing_activate_pct and price <= peak * (1 - rules.trailing_stop_pct / 100):
        return "stop_exit", (f"Trailing stop: peaked at +{peak_gain:.2f}%, now {pnl:+.2f}% "
                             f"(fell {rules.trailing_stop_pct}% from the high)")
    return None


def _has_pending_sell(t: Trade) -> bool:
    return any(o.side == "sell" and (o.status or "") not in FINAL_ORDER_STATUSES for o in t.orders)


def run_exits(session: Session, broker, now: Optional[datetime] = None, settings: Optional[Settings] = None) -> int:
    settings = settings or broker.settings
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    now_et = now.astimezone(ET)
    rules = get_active_rules(session)
    sold = 0
    for t in list(session.scalars(select(Trade).where(Trade.status == "open"))):
        if _has_pending_sell(t) or remaining_qty(t) <= 0:
            continue
        try:
            price = broker.get_latest_price(t.symbol)
        except BrokerError as e:
            _runlog(session, "strategy.exits", "error", f"{t.symbol}: no price: {e}")
            continue
        if not price:
            continue
        if price > float(t.peak_price or 0):
            t.peak_price = price
            session.commit()
        sig = session.get(Signal, t.signal_id) if t.signal_id else None
        d = decide_exit(t, price, rules, now_et, sig.expected_move_pct if sig else None)
        if d:
            res = execute_sell(session, broker, t, reason=d[1], kind=d[0], now=now, settings=settings)
            sold += int(res.ok)

    # trims (> trim threshold) and holdings banned by a rule change
    try:
        pf = build_portfolio_state(session, broker)
    except BrokerError as e:
        _runlog(session, "strategy.exits", "error", f"portfolio unavailable: {e}")
        return sold
    open_by_sym = {t.symbol.upper(): t for t in session.scalars(select(Trade).where(Trade.status == "open"))}
    for kind, items in (("banned_exit", find_banned_holdings(session, pf)), ("trim", find_trims(session, pf))):
        for it in items:
            t = open_by_sym.get(it.symbol)
            if t is None or _has_pending_sell(t):
                continue
            res = execute_sell(session, broker, t, reason=it.reason, kind=kind, qty=it.qty, now=now, settings=settings)
            sold += int(res.ok)
    _runlog(session, "strategy.exits", "ok", f"sell orders placed: {sold}")
    return sold


def run_eod_cancel(session: Session, broker) -> int:
    """15:55 ET: cancel any unfilled orders, then record the final state."""
    n = cancel_open_orders(session, broker)
    reconcile(session, broker)
    return n
