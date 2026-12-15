"""Risk guard: every buy and sell must pass here before app/execution may submit it.

All limits come from the ACTIVE RuleSet in the DB (app.rules.get_active_rules); nothing is hard-coded.
Every decision is written to the risk_decisions table with its reasons.

The portfolio snapshot deliberately has NO buying_power field: sizing uses real cash only.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from typing import Iterable, Optional
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import Settings, assert_paper_only, get_settings
from app.models import RiskDecision, RunLog, SystemFlag, Trade
from app.news.sanitize import looks_like_article_url
from app.risk.calendar import NYSE_HOLIDAYS, add_trading_days
from app.rules import Rules, get_active_rules

ET = ZoneInfo("America/New_York")

FLAG_BUYING_HALTED = "buying_halted"   # non-empty value = halted, value is the reason
FLAG_TRADING_ENABLED = "trading_enabled"  # "false" = switched off from the DB

_SYMBOL_RE = re.compile(r"^[A-Z]{1,5}([.][A-Z])?$")  # plain US tickers incl. BRK.B; no option/crypto symbols


# ---------------------------------------------------------------- inputs / outputs
@dataclass
class Position:
    symbol: str
    qty: float
    market_value: float
    price: float
    sector: Optional[str] = None


@dataclass
class PortfolioState:
    """Snapshot from the broker. equity and cash are real values; never pass buying_power."""
    equity: float
    cash: float
    positions: dict[str, Position] = field(default_factory=dict)
    pending_buy_notional: float = 0.0
    pending_buy_symbols: set[str] = field(default_factory=set)


@dataclass
class AssetInfo:
    symbol: str
    price: float
    asset_class: str = "us_equity"
    exchange: str = "NASDAQ"
    tradable: bool = True
    status: str = "active"
    avg_dollar_volume: float = 0.0
    sector: Optional[str] = None


@dataclass
class BuyRequest:
    symbol: str
    notional: float
    news_url: str
    reason_text: str
    signal_id: Optional[int] = None


@dataclass
class Decision:
    approved: bool
    kind: str
    symbol: str
    qty: float = 0.0
    notional: float = 0.0
    reasons: list[str] = field(default_factory=list)
    decision_id: Optional[int] = None


# ---------------------------------------------------------------- helpers
def _now_utc(now: Optional[datetime]) -> datetime:
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    return now.astimezone(timezone.utc)


def _parse_hhmm(s: str) -> time:
    h, m = s.split(":")
    return time(int(h), int(m))


def _et_day_bounds_utc(d: date) -> tuple[datetime, datetime]:
    start = datetime.combine(d, time(0, 0), ET).astimezone(timezone.utc)
    return start, start + timedelta(days=1)


def _db_dt(session: Session, dt: datetime) -> datetime:
    # SQLite drops tz info (we always store UTC), so compare as naive UTC there; Postgres keeps tz-aware.
    dt = dt.astimezone(timezone.utc)
    return dt.replace(tzinfo=None) if session.get_bind().dialect.name == "sqlite" else dt


def get_flag(session: Session, key: str) -> Optional[str]:
    return session.scalar(select(SystemFlag.value).where(SystemFlag.key == key))


def set_flag(session: Session, key: str, value: Optional[str]) -> None:
    row = session.scalar(select(SystemFlag).where(SystemFlag.key == key))
    if row is None:
        session.add(SystemFlag(key=key, value=value))
    else:
        row.value = value
    session.flush()


def _record(session: Session, d: Decision, rules: Optional[Rules], *, requested_qty=None,
            requested_notional=None, signal_id=None, context=None) -> Decision:
    row = RiskDecision(
        kind=d.kind, symbol=d.symbol, approved=d.approved,
        requested_qty=requested_qty, approved_qty=d.qty if d.approved else 0,
        requested_notional=requested_notional, approved_notional=round(d.notional, 2) if d.approved else 0,
        reasons=list(d.reasons), signal_id=signal_id,
        rule_set_version=rules.version if rules else None, context=context,
    )
    session.add(row)
    session.commit()
    d.decision_id = row.id
    return d


def is_valid_news_url(url: str) -> bool:
    try:
        p = urlparse((url or "").strip())
    except ValueError:
        return False
    return p.scheme in ("http", "https") and bool(p.netloc) and "." in p.netloc


def buys_today(session: Session, today_et: date) -> int:
    lo, hi = _et_day_bounds_utc(today_et)
    return session.scalar(
        select(func.count()).select_from(Trade).where(
            Trade.status != "cancelled",
            func.coalesce(Trade.entry_time, Trade.created_at) >= _db_dt(session, lo),
            func.coalesce(Trade.entry_time, Trade.created_at) < _db_dt(session, hi),
        )
    ) or 0


def sold_today_symbols(session: Session, today_et: date) -> set[str]:
    lo, hi = _et_day_bounds_utc(today_et)
    rows = session.scalars(
        select(Trade.symbol).where(Trade.exit_time.is_not(None),
                                   Trade.exit_time >= _db_dt(session, lo), Trade.exit_time < _db_dt(session, hi))
    )
    return {s.upper() for s in rows}


def must_sell_by(entry_day: date, rules: Rules, holidays: Iterable[date] = NYSE_HOLIDAYS) -> date:
    """Up to max_holding_trading_days trading days after entry, never later than the pilot's last day."""
    deadline = add_trading_days(entry_day, rules.max_holding_trading_days, holidays)
    return min(deadline, date.fromisoformat(rules.pilot_end_date))


# ---------------------------------------------------------------- kill switch
def check_drawdown(session: Session, equity: float, rules: Optional[Rules] = None) -> bool:
    """True if the loss limit is breached. On breach, halts new buying and records why."""
    rules = rules or get_active_rules(session)
    loss_pct = (rules.starting_equity - equity) / rules.starting_equity * 100
    if loss_pct > rules.max_drawdown_kill_pct:
        if not get_flag(session, FLAG_BUYING_HALTED):
            reason = (f"Auto kill switch: equity ${equity:,.2f} is {loss_pct:.2f}% below starting "
                      f"${rules.starting_equity:,.2f} (limit {rules.max_drawdown_kill_pct}%). New buying halted.")
            set_flag(session, FLAG_BUYING_HALTED, reason)
            session.add(RunLog(job="risk.kill_switch", status="error", message=reason))
            session.add(RiskDecision(kind="kill_switch", symbol=None, approved=False, reasons=[reason],
                                     rule_set_version=rules.version, context={"equity": equity}))
            session.commit()
        return True
    return False


# ---------------------------------------------------------------- buy
def check_buy(session: Session, req: BuyRequest, asset: AssetInfo, pf: PortfolioState, *,
              now: Optional[datetime] = None, settings: Optional[Settings] = None) -> Decision:
    sym = (req.symbol or "").strip().upper()
    ctx = {"equity": pf.equity, "cash": pf.cash, "price": asset.price, "positions": sorted(pf.positions)}
    rules: Optional[Rules] = None

    def reject(reason: str) -> Decision:
        return _record(session, Decision(False, "buy", sym, reasons=[reason]), rules,
                       requested_notional=req.notional, signal_id=req.signal_id, context=ctx)

    # 1. paper account only
    try:
        assert_paper_only(settings or get_settings())
    except Exception as e:  # noqa: BLE001
        return reject(f"Not the paper account: {e}")

    rules = get_active_rules(session)
    s = settings or get_settings()
    now_utc = _now_utc(now)
    now_et = now_utc.astimezone(ET)
    today = now_et.date()
    ctx["now_et"] = now_et.isoformat()

    # 2. switched off / kill switch
    if not s.TRADING_ENABLED:
        return reject("Trading is switched off (TRADING_ENABLED=false)")
    if (get_flag(session, FLAG_TRADING_ENABLED) or "").lower() == "false":
        return reject("Trading is switched off (system flag)")
    if check_drawdown(session, pf.equity, rules):
        return reject(f"Kill switch: {get_flag(session, FLAG_BUYING_HALTED)}")
    halted = get_flag(session, FLAG_BUYING_HALTED)
    if halted:
        return reject(f"Buying halted: {halted}")

    # 3. instrument quality (long-only buy; no options/crypto; real listed stock)
    if not _SYMBOL_RE.match(sym):
        return reject(f"'{sym}' is not a plain US stock ticker (options/crypto/other not allowed)")
    if asset.asset_class not in rules.allowed_asset_classes:
        return reject(f"Asset class '{asset.asset_class}' not allowed (only {rules.allowed_asset_classes})")
    if (asset.exchange or "").upper() not in {x.upper() for x in rules.allowed_exchanges}:
        return reject(f"Exchange '{asset.exchange}' not allowed (only {rules.allowed_exchanges})")
    if not asset.tradable or asset.status != "active":
        return reject("Asset is not tradable/active")
    if asset.price is None or asset.price < rules.min_price:
        return reject(f"Price ${asset.price} below minimum ${rules.min_price} (penny stock)")
    if asset.avg_dollar_volume < rules.min_avg_dollar_volume:
        return reject(f"Avg dollar volume ${asset.avg_dollar_volume:,.0f} below "
                      f"${rules.min_avg_dollar_volume:,.0f} (too illiquid)")
    if req.notional is None or req.notional <= 0:
        return reject("Requested amount must be positive (no short selling)")

    # 4. news link + written reason
    if not is_valid_news_url(req.news_url):
        return reject("No valid news link (http/https URL) - no reason, no trade")
    if not looks_like_article_url(req.news_url):
        return reject("News link is a section/listing page, not the story itself - graders must be able to check it")
    if len((req.reason_text or "").strip()) < rules.min_reason_chars:
        return reject(f"Written reason missing or shorter than {rules.min_reason_chars} characters")

    # 5. time of day / pilot window
    pilot_end = date.fromisoformat(rules.pilot_end_date)
    if today > pilot_end:
        return reject(f"Pilot ended on {pilot_end}")
    if today == pilot_end and now_et.time() >= _parse_hhmm(rules.last_day_no_entries_after_et):
        return reject(f"Too late for the last day of the pilot: {now_et:%H:%M} ET is at/after "
                      f"{rules.last_day_no_entries_after_et} ET last-day cut-off")
    if now_et.time() >= _parse_hhmm(rules.no_entries_after_et):
        return reject(f"Too late: {now_et:%H:%M} ET is at/after {rules.no_entries_after_et} ET cut-off")

    # 6. already own / pending / sold today
    if sym in {p.upper() for p in pf.positions} or sym in {p.upper() for p in pf.pending_buy_symbols}:
        return reject(f"Already own or have a pending buy in {sym}")
    if sym in sold_today_symbols(session, today):
        return reject(f"{sym} was sold earlier today: no same-day re-buy")

    # 7. count limits
    n_today = buys_today(session, today)
    if n_today >= rules.max_new_entries_per_day:
        return reject(f"Already {n_today} buys today (limit {rules.max_new_entries_per_day})")
    held = len(set(pf.positions) | set(pf.pending_buy_symbols))
    if held >= rules.max_concurrent_positions:
        return reject(f"Already holding {held} stocks (limit {rules.max_concurrent_positions})")

    # 8. bans
    if sym in rules.banned_symbols_set:
        return reject(f"{sym} is banned by rule set v{rules.version}")
    if asset.sector and asset.sector.strip().lower() in rules.banned_sectors_set:
        return reject(f"Sector '{asset.sector}' is banned by rule set v{rules.version}")

    # ---- sizing: shrink rather than reject
    notes: list[str] = []
    notional = float(req.notional)
    if pf.equity <= 0:
        return reject("Equity is not positive")
    target_cap = rules.target_position_pct / 100 * pf.equity
    if notional > target_cap:
        notes.append(f"Shrunk from ${notional:,.2f} to ${target_cap:,.2f} ({rules.target_position_pct}% target)")
        notional = target_cap
    spare_cash = pf.cash - pf.pending_buy_notional - rules.cash_floor_pct / 100 * pf.equity
    if notional > spare_cash:
        notes.append(f"Shrunk from ${notional:,.2f} to ${max(spare_cash, 0):,.2f} to keep "
                     f"{rules.cash_floor_pct}% cash floor (cash ${pf.cash:,.2f}, buying_power never used)")
        notional = max(spare_cash, 0.0)
    qty = math.floor(notional / asset.price)
    final_notional = qty * asset.price
    if final_notional < rules.min_order_usd:
        return reject("; ".join(notes + [f"Trade would be ${final_notional:,.2f}, below "
                                         f"${rules.min_order_usd:,.0f} minimum"]))
    # hard backstop: never above max_position_pct
    if final_notional > rules.max_position_pct / 100 * pf.equity:
        return reject(f"Would exceed {rules.max_position_pct}% hard limit")

    d = Decision(True, "buy", sym, qty=qty, notional=final_notional,
                 reasons=notes + [f"Approved {qty} x {sym} @ ~${asset.price:,.2f} = ${final_notional:,.2f}"])
    return _record(session, d, rules, requested_notional=req.notional, signal_id=req.signal_id, context=ctx)


# ---------------------------------------------------------------- sell
def check_sell(session: Session, symbol: str, qty: float, pf: PortfolioState, *, kind: str = "sell",
               reason: str = "", settings: Optional[Settings] = None) -> Decision:
    """Selling what we own is always allowed (even if trading is off), never more than we own."""
    sym = (symbol or "").strip().upper()
    ctx = {"reason": reason, "equity": pf.equity}
    rules: Optional[Rules] = None
    try:
        assert_paper_only(settings or get_settings())
    except Exception as e:  # noqa: BLE001
        return _record(session, Decision(False, kind, sym, reasons=[f"Not the paper account: {e}"]),
                       rules, requested_qty=qty, context=ctx)
    try:
        rules = get_active_rules(session)
    except Exception:  # noqa: BLE001 - selling must still work without rules
        rules = None
    pos = {k.upper(): v for k, v in pf.positions.items()}.get(sym)
    if pos is None or pos.qty <= 0:
        return _record(session, Decision(False, kind, sym, reasons=[f"We do not own {sym}: cannot sell (no shorting)"]),
                       rules, requested_qty=qty, context=ctx)
    if qty is None or qty <= 0:
        return _record(session, Decision(False, kind, sym, reasons=["Sell quantity must be positive"]),
                       rules, requested_qty=qty, context=ctx)
    reasons = [reason] if reason else []
    sell_qty = qty
    if qty > pos.qty:
        reasons.append(f"Reduced sell from {qty} to {pos.qty} shares (never sell more than we own)")
        sell_qty = pos.qty
    reasons.append(f"Approved sell {sell_qty} x {sym}")
    d = Decision(True, kind, sym, qty=sell_qty, notional=sell_qty * pos.price, reasons=reasons)
    return _record(session, d, rules, requested_qty=qty, context=ctx)


# ---------------------------------------------------------------- portfolio scans
@dataclass
class SellSuggestion:
    symbol: str
    qty: float
    reason: str


def find_trims(session: Session, pf: PortfolioState) -> list[SellSuggestion]:
    """Positions above trim_threshold_pct of equity: sell enough to get back to target_position_pct."""
    rules = get_active_rules(session)
    out: list[SellSuggestion] = []
    for p in pf.positions.values():
        weight = p.market_value / pf.equity * 100
        if weight > rules.trim_threshold_pct and p.price > 0:
            excess = p.market_value - rules.target_position_pct / 100 * pf.equity
            qty = min(math.ceil(excess / p.price), p.qty)
            out.append(SellSuggestion(p.symbol.upper(), qty,
                                      f"{p.symbol} is {weight:.2f}% of portfolio (> {rules.trim_threshold_pct}%); "
                                      f"trim {qty} shares back to {rules.target_position_pct}%"))
    return out


def find_banned_holdings(session: Session, pf: PortfolioState) -> list[SellSuggestion]:
    """Positions whose symbol or sector is banned by the active rule set: sell them all."""
    rules = get_active_rules(session)
    out: list[SellSuggestion] = []
    for p in pf.positions.values():
        sym = p.symbol.upper()
        if sym in rules.banned_symbols_set:
            out.append(SellSuggestion(sym, p.qty, f"{sym} banned by rule set v{rules.version}"))
        elif p.sector and p.sector.strip().lower() in rules.banned_sectors_set:
            out.append(SellSuggestion(sym, p.qty, f"Sector '{p.sector}' banned by rule set v{rules.version}"))
    return out
