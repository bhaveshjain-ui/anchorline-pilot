"""Execution: the ONLY place orders are submitted, always via the risk guard + a bound approval.

client_order_id format: AL-T<trade id>-<B|S>-D<risk decision id>
  -> look up trades.id for the written reason and news link; risk_decisions.id for the safety check.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.broker.alpaca import AlpacaBroker, BrokerError
from app.config import Settings
from app.models import OrderRecord, RunLog, Signal, Source, Trade
from app.risk.approval import bind_approval
from app.risk.guard import (AssetInfo, BuyRequest, Decision, PortfolioState, Position, check_buy, check_sell,
                            must_sell_by)
from app.rules import get_active_rules

log = logging.getLogger(__name__)
ET = ZoneInfo("America/New_York")
OPEN_TRADE_STATUSES = ("pending", "open")


@dataclass
class ExecutionResult:
    ok: bool
    decision: Optional[Decision]
    trade_id: Optional[int] = None
    client_order_id: Optional[str] = None
    order_status: Optional[str] = None
    message: str = ""


def client_order_id_for(trade_id: int, side: str, decision_id: int) -> str:
    return f"AL-T{trade_id}-{'B' if side == 'buy' else 'S'}-D{decision_id}"


def _log(session: Session, job: str, status: str, msg: str) -> None:
    session.add(RunLog(job=job, status=status, message=msg[:4000]))
    session.commit()


def remaining_qty(trade: Trade) -> float:
    bought = sum(float(o.filled_qty or 0) for o in trade.orders if o.side == "buy")
    sold = sum(float(o.filled_qty or 0) for o in trade.orders if o.side == "sell")
    return max(bought - sold, 0.0)


def build_portfolio_state(session: Session, broker: AlpacaBroker,
                          sector_of=None) -> PortfolioState:
    """Real cash + equity from Alpaca (never buying_power), positions, and waiting buys.
    DB trades that are pending/open but not yet visible at Alpaca also count as 'pending' so we never double-buy.
    In DRY_RUN, simulated open trades are treated as real holdings paid from cash."""
    acct = broker.get_account()
    positions = {p.symbol: Position(p.symbol, p.qty, p.market_value, p.current_price,
                                    sector_of(p.symbol) if sector_of else None)
                 for p in broker.get_positions()}
    pending_notional, pending_syms = 0.0, set()
    for o in broker.get_open_orders():
        if o.side == "buy":
            px = o.filled_avg_price or (positions[o.symbol].price if o.symbol in positions else None)
            px = px or broker.get_latest_price(o.symbol) or 0.0
            pending_notional += max(o.qty - o.filled_qty, 0) * px
            pending_syms.add(o.symbol.upper())
    cash = acct.cash
    sim_pnl = 0.0  # DRY_RUN: simulated holdings are marked to the latest price
    for t in session.scalars(select(Trade).where(Trade.status.in_(OPEN_TRADE_STATUSES))):
        sym = t.symbol.upper()
        is_dry = any((o.status or "") == "dry_run" for o in t.orders)
        if is_dry and broker.dry_run:
            qty = remaining_qty(t)
            if qty > 0:
                entry = float(t.entry_price or 0)
                try:
                    px = broker.get_latest_price(sym) or entry
                except BrokerError:
                    px = entry
                positions[sym] = Position(sym, qty, qty * px, px, sector_of(sym) if sector_of else None)
                cash -= qty * entry
                sim_pnl += qty * (px - entry)
        elif sym not in positions:
            pending_syms.add(sym)
    return PortfolioState(equity=acct.equity + sim_pnl, cash=cash, positions=positions,
                          pending_buy_notional=pending_notional, pending_buy_symbols=pending_syms)


def _apply_submission(session: Session, rec: OrderRecord, order, trade: Trade, now: datetime) -> None:
    rec.alpaca_order_id = order.id
    rec.status = order.status
    rec.filled_qty = order.filled_qty
    rec.filled_avg_price = order.filled_avg_price
    rec.submitted_at = order.submitted_at or now
    rec.filled_at = order.filled_at
    rec.raw = order.raw
    session.flush()
    from app.execution.reconcile import recompute_trade
    recompute_trade(trade)


def execute_buy(session: Session, broker: AlpacaBroker, req: BuyRequest, *, source_id: Optional[int] = None,
                now: Optional[datetime] = None, settings: Optional[Settings] = None) -> ExecutionResult:
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    settings = settings or broker.settings
    try:
        q = broker.get_asset_quote(req.symbol)
        pf = build_portfolio_state(session, broker)
    except BrokerError as e:
        _log(session, "execution.buy", "error", f"{req.symbol}: broker data unavailable: {e}")
        return ExecutionResult(False, None, message=str(e))
    asset = AssetInfo(symbol=q.symbol, price=q.price or 0.0, asset_class=q.asset_class, exchange=q.exchange,
                      tradable=q.tradable, status=q.status, avg_dollar_volume=q.avg_dollar_volume, sector=q.sector)
    d = check_buy(session, req, asset, pf, now=now, settings=settings)
    sig = session.get(Signal, req.signal_id) if req.signal_id else None
    if not d.approved:
        if sig:
            sig.status, sig.rejection_reason = "rejected", "; ".join(d.reasons)
            session.commit()
        return ExecutionResult(False, d, message="; ".join(d.reasons))

    rules = get_active_rules(session)
    src = session.get(Source, source_id) if source_id else None
    trade = Trade(signal_id=req.signal_id, symbol=d.symbol, qty=d.qty, reason_text=req.reason_text,
                  news_url=req.news_url, source_id=source_id, source_trust_at_entry=src.trust_score if src else None,
                  status="pending", deadline_date=must_sell_by(now.astimezone(ET).date(), rules),
                  rule_set_version=rules.version)
    session.add(trade)
    session.flush()
    cid = client_order_id_for(trade.id, "buy", d.decision_id)
    approval = bind_approval(session, d, cid)
    rec = OrderRecord(trade=trade, side="buy", client_order_id=cid, status="new", qty=d.qty)
    session.add(rec)
    if sig:
        sig.status = "traded"
    session.commit()  # persist the tag BEFORE sending, so a crash can never lead to a duplicate

    try:
        order = broker.submit_order(session, approval, ref_price=asset.price)
    except BrokerError as e:
        rec.status = "submit_error"
        session.commit()
        _log(session, "execution.buy", "error", f"{cid}: submit failed, reconcile will resolve: {e}")
        return ExecutionResult(False, d, trade.id, cid, "submit_error", str(e))
    _apply_submission(session, rec, order, trade, now)
    session.commit()
    _log(session, "execution.buy", "ok", f"{cid}: {order.status} {d.qty} x {d.symbol}"
         + (" [DRY RUN - not sent]" if order.status == "dry_run" else ""))
    return ExecutionResult(True, d, trade.id, cid, order.status, "; ".join(d.reasons))


def execute_sell(session: Session, broker: AlpacaBroker, trade: Trade, *, reason: str, kind: str = "sell",
                 qty: Optional[float] = None, now: Optional[datetime] = None,
                 settings: Optional[Settings] = None) -> ExecutionResult:
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    settings = settings or broker.settings
    try:
        pf = build_portfolio_state(session, broker)
        ref_price = broker.get_latest_price(trade.symbol)
    except BrokerError as e:
        _log(session, "execution.sell", "error", f"{trade.symbol}: broker data unavailable: {e}")
        return ExecutionResult(False, None, trade.id, message=str(e))
    want = qty if qty is not None else remaining_qty(trade)
    d = check_sell(session, trade.symbol, want, pf, kind=kind, reason=reason, settings=settings)
    if not d.approved:
        return ExecutionResult(False, d, trade.id, message="; ".join(d.reasons))
    cid = client_order_id_for(trade.id, "sell", d.decision_id)
    approval = bind_approval(session, d, cid)
    rec = OrderRecord(trade=trade, side="sell", client_order_id=cid, status="new", qty=d.qty)
    session.add(rec)
    trade.exit_reason = reason
    session.commit()
    try:
        order = broker.submit_order(session, approval, ref_price=ref_price)
    except BrokerError as e:
        rec.status = "submit_error"
        session.commit()
        _log(session, "execution.sell", "error", f"{cid}: submit failed, reconcile will resolve: {e}")
        return ExecutionResult(False, d, trade.id, cid, "submit_error", str(e))
    _apply_submission(session, rec, order, trade, now)
    session.commit()
    _log(session, "execution.sell", "ok", f"{cid}: {order.status} {d.qty} x {d.symbol} ({reason})")
    return ExecutionResult(True, d, trade.id, cid, order.status, "; ".join(d.reasons))


def cancel_open_orders(session: Session, broker: AlpacaBroker, side: Optional[str] = None) -> int:
    """Cancel our waiting orders at Alpaca (reconcile then records the final state)."""
    n = 0
    rows = session.scalars(select(OrderRecord).where(OrderRecord.alpaca_order_id.is_not(None),
                                                     OrderRecord.status.in_(("new", "accepted", "pending_new",
                                                                             "partially_filled", "held"))))
    for rec in rows:
        if side and rec.side != side:
            continue
        try:
            broker.cancel_order(rec.alpaca_order_id)
            n += 1
        except BrokerError as e:
            _log(session, "execution.cancel", "error", f"{rec.client_order_id}: {e}")
    _log(session, "execution.cancel", "ok", f"cancel requested for {n} order(s)")
    return n
