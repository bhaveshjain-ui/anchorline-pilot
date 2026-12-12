"""READ-ONLY Alpaca paper account check via the broker layer. Places NO orders.

Usage: python scripts/check_alpaca.py [SYMBOL]
"""
from __future__ import annotations

import sys
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.broker.alpaca import AlpacaBroker  # noqa: E402
from app.broker.monitor import check_calendar  # noqa: E402
from app.broker.sector import SecSectorLookup  # noqa: E402
from app.config import assert_paper_only, get_settings  # noqa: E402
from app.db import SessionLocal  # noqa: E402

ET, IST = ZoneInfo("America/New_York"), ZoneInfo("Asia/Kolkata")


def both(ts: datetime) -> str:
    return f"{ts.astimezone(ET):%a %d %b %H:%M %Z} | {ts.astimezone(IST):%a %d %b %H:%M} IST"


def main() -> int:
    assert_paper_only()  # NEVER REMOVE
    s = get_settings()
    sym = (sys.argv[1] if len(sys.argv) > 1 else "AAPL").upper()
    b = AlpacaBroker(s, sector_lookup=SecSectorLookup())

    a = b.get_account()
    print("=== Account (paper) ===")
    print(f"account   : {a.account_number}  status={a.status}")
    print(f"equity    : ${a.equity:,.2f}")
    print(f"cash      : ${a.cash:,.2f}   (decisions use cash only, never buying_power)")
    print(f"blocked   : trading={a.trading_blocked} account={a.account_blocked}")
    print(f"positions : {[(p.symbol, p.qty) for p in b.get_positions()] or 'none'}")
    print(f"open orders: {[(o.symbol, o.side, o.qty) for o in b.get_open_orders()] or 'none'}")
    print(f"mode      : TRADING_ENABLED={s.TRADING_ENABLED} DRY_RUN={s.DRY_RUN}")

    c = b.get_clock()
    print("\n=== Market clock ===")
    print(f"now       : {both(c.timestamp)}")
    print(f"is_open   : {c.is_open}")
    print(f"next_open : {both(c.next_open)}")
    print(f"next_close: {both(c.next_close)}")

    print("\n=== Trading calendar 14-18 Dec 2026 (Alpaca) ===")
    for d in b.get_calendar(date(2026, 12, 14), date(2026, 12, 18)):
        o = datetime.combine(d.date, d.open.time() if isinstance(d.open, datetime) else d.open, ET)
        cl = datetime.combine(d.date, d.close.time() if isinstance(d.close, datetime) else d.close, ET)
        print(f"{d.date:%a %d %b}: {o:%H:%M}-{cl:%H:%M} ET  |  {o.astimezone(IST):%H:%M}-{cl.astimezone(IST):%H:%M} IST")
    with SessionLocal() as session:
        diffs = check_calendar(session, b, date(2026, 12, 1), date(2027, 1, 31))
    print("calendar check vs built-in (Dec 2026-Jan 2027):", "agree" if not diffs else diffs)

    q = b.get_asset_quote(sym)
    print(f"\n=== {sym} ===")
    print(f"last price      : ${q.price:,.2f}" if q.price else "last price      : n/a")
    print(f"avg daily volume: {q.avg_volume:,.0f} shares  (~${q.avg_dollar_volume:,.0f}/day, 20 sessions)")
    print(f"tradable={q.tradable} status={q.status} class={q.asset_class} exchange={q.exchange}")
    print(f"industry        : {q.sector or 'n/a'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
