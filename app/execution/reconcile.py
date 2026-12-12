"""Reconciliation: make our DB match Alpaca (orders, fills, partial fills, positions). Idempotent."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.broker.alpaca import AlpacaBroker, BrokerError
from app.broker.types import FINAL_ORDER_STATUSES
from app.models import OrderRecord, RunLog, Trade

NOT_SENT_AFTER = timedelta(minutes=2)


@dataclass
class ReconcileReport:
    orders_checked: int = 0
    orders_updated: int = 0
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def _aware(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def recompute_trade(trade: Trade) -> None:
    """Derive a trade's state purely from its orders' fills, so re-running never double-counts."""
    buys = [o for o in trade.orders if o.side == "buy"]
    sells = [o for o in trade.orders if o.side == "sell"]
    bought = sum(float(o.filled_qty or 0) for o in buys)
    sold = sum(float(o.filled_qty or 0) for o in sells)
    if bought <= 0:
        if buys and all((o.status or "") in FINAL_ORDER_STATUSES for o in buys):
            trade.status = "cancelled"
        return
    entry = sum(float(o.filled_qty or 0) * float(o.filled_avg_price or 0) for o in buys) / bought
    trade.qty = bought
    trade.entry_price = round(entry, 6)
    fill_times = [_aware(o.filled_at or o.submitted_at) for o in buys if o.filled_qty]
    trade.entry_time = min(t for t in fill_times if t) if any(fill_times) else trade.entry_time
    if sold > 0:
        proceeds = sum(float(o.filled_qty or 0) * float(o.filled_avg_price or 0) for o in sells)
        trade.realized_pnl = round(proceeds - sold * entry, 4)
    if sold + 1e-9 >= bought:
        trade.status = "closed"
        trade.exit_price = round(proceeds / sold, 6)
        trade.exit_time = max(_aware(o.filled_at or o.submitted_at) for o in sells if o.filled_qty)
        trade.realized_pnl_pct = round((trade.exit_price / entry - 1) * 100, 4) if entry else None
    else:
        trade.status = "open"


def reconcile(session: Session, broker: AlpacaBroker, now: Optional[datetime] = None) -> ReconcileReport:
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    rep = ReconcileReport()
    touched: set[int] = set()

    # 1. every non-final order of ours: fetch by client_order_id and copy the truth from Alpaca
    pending = session.scalars(select(OrderRecord).where(OrderRecord.status.not_in(list(FINAL_ORDER_STATUSES))))
    for rec in list(pending):
        rep.orders_checked += 1
        try:
            o = broker.get_order_by_client_id(rec.client_order_id)
        except BrokerError as e:
            rep.errors.append(f"{rec.client_order_id}: {e}")
            continue
        if o is None:
            age = now - (_aware(rec.created_at) or now)
            if rec.status in ("new", "submit_error") and age > NOT_SENT_AFTER:
                rec.status = "not_sent"
                rep.warnings.append(f"{rec.client_order_id}: never reached Alpaca; marked not_sent (not retried)")
                rep.orders_updated += 1
                if rec.trade_id:
                    touched.add(rec.trade_id)
            continue
        changed = (rec.status != o.status or float(rec.filled_qty or 0) != o.filled_qty
                   or (rec.filled_avg_price is None) != (o.filled_avg_price is None))
        rec.alpaca_order_id = o.id
        rec.status = o.status
        rec.filled_qty = o.filled_qty
        rec.filled_avg_price = o.filled_avg_price
        rec.submitted_at = rec.submitted_at or o.submitted_at
        rec.filled_at = o.filled_at
        rec.raw = o.raw
        if changed:
            rep.orders_updated += 1
        if rec.trade_id:
            touched.add(rec.trade_id)
    session.flush()
    for tid in touched:
        t = session.get(Trade, tid)
        session.refresh(t, ["orders"])
        recompute_trade(t)

    # 2. positions: Alpaca vs our open trades (excluding simulated dry-run trades)
    try:
        positions = {p.symbol: p.qty for p in broker.get_positions()}
        open_trades = session.scalars(select(Trade).where(Trade.status.in_(("open", "pending")))).all()
        ours: dict[str, float] = {}
        for t in open_trades:
            if any((o.status or "") == "dry_run" for o in t.orders):
                continue
            bought = sum(float(o.filled_qty or 0) for o in t.orders if o.side == "buy")
            sold = sum(float(o.filled_qty or 0) for o in t.orders if o.side == "sell")
            if bought - sold > 0:
                ours[t.symbol.upper()] = ours.get(t.symbol.upper(), 0) + bought - sold
        for sym in sorted(set(positions) | set(ours)):
            a, b = positions.get(sym, 0.0), ours.get(sym, 0.0)
            if abs(a - b) > 1e-6:
                rep.warnings.append(f"Position mismatch {sym}: Alpaca {a} vs DB {b}")
        # 3. orders at Alpaca that we did not create
        for o in broker.get_recent_orders(after=now - timedelta(days=7)):
            if not o.client_order_id.startswith("AL-"):
                rep.warnings.append(f"Unknown Alpaca order {o.id} ({o.side} {o.qty} {o.symbol}) not created by us")
    except BrokerError as e:
        rep.errors.append(str(e))

    status = "error" if rep.errors else "ok"
    msg = (f"checked={rep.orders_checked} updated={rep.orders_updated} "
           f"warnings={rep.warnings} errors={rep.errors}")
    session.add(RunLog(job="execution.reconcile", status=status, message=msg[:4000]))
    session.commit()
    return rep
