"""Read-only broker jobs: equity snapshots (with SPY) and calendar cross-check."""
from __future__ import annotations

from datetime import date
from typing import Optional

from sqlalchemy.orm import Session

from app.broker.alpaca import AlpacaBroker, BrokerError
from app.models import EquitySnapshot, RunLog
from app.risk.calendar import NYSE_HOLIDAYS, is_trading_day
from datetime import timedelta


def take_equity_snapshot(session: Session, broker: AlpacaBroker) -> Optional[EquitySnapshot]:
    try:
        acct = broker.get_account()
        positions_value = sum(p.market_value for p in broker.get_positions())
    except BrokerError as e:
        session.add(RunLog(job="broker.snapshot", status="error", message=str(e)))
        session.commit()
        return None
    try:
        spy = broker.get_latest_price("SPY")
    except BrokerError:
        spy = None
    snap = EquitySnapshot(equity=acct.equity, cash=acct.cash, positions_value=positions_value, spy_price=spy)
    session.add(snap)
    session.add(RunLog(job="broker.snapshot", status="ok",
                       message=f"equity={acct.equity:.2f} cash={acct.cash:.2f} spy={spy}"))
    session.commit()
    return snap


def check_calendar(session: Session, broker: AlpacaBroker, start: date, end: date) -> list[str]:
    """Compare Alpaca's trading calendar with our built-in one; warn (RunLog) on any difference."""
    try:
        alpaca_days = {d.date for d in broker.get_calendar(start, end)}
    except BrokerError as e:
        session.add(RunLog(job="broker.calendar_check", status="error", message=str(e)))
        session.commit()
        return [f"calendar unavailable: {e}"]
    diffs = []
    d = start
    while d <= end:
        ours = is_trading_day(d, NYSE_HOLIDAYS)
        theirs = d in alpaca_days
        if ours != theirs:
            diffs.append(f"{d}: built-in says {'open' if ours else 'closed'}, Alpaca says {'open' if theirs else 'closed'}")
        d += timedelta(days=1)
    session.add(RunLog(job="broker.calendar_check", status="error" if diffs else "ok",
                       message="; ".join(diffs) if diffs else f"calendars agree {start}..{end}"))
    session.commit()
    return diffs
