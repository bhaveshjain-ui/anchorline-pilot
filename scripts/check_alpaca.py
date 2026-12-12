"""READ-ONLY Alpaca paper account check. Places NO orders.

Usage: python scripts/check_alpaca.py
"""
from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from alpaca.trading.client import TradingClient  # noqa: E402

from app.config import assert_paper_only, get_settings  # noqa: E402

ET = ZoneInfo("America/New_York")
IST = ZoneInfo("Asia/Kolkata")


def both(ts: datetime) -> str:
    return f"{ts.astimezone(ET):%a %d %b %Y %H:%M %Z} | {ts.astimezone(IST):%a %d %b %Y %H:%M} IST"


def main() -> int:
    assert_paper_only()  # NEVER REMOVE
    s = get_settings()
    if not s.ALPACA_API_KEY or not s.ALPACA_SECRET_KEY:
        print("ALPACA_API_KEY / ALPACA_SECRET_KEY missing in .env")
        return 1

    # paper=True forces the paper endpoint inside alpaca-py as well.
    client = TradingClient(s.ALPACA_API_KEY, s.ALPACA_SECRET_KEY, paper=True)

    acct = client.get_account()
    print("=== Account (paper) ===")
    print(f"account_number : {acct.account_number}")
    print(f"status         : {acct.status}")
    print(f"equity         : ${float(acct.equity):,.2f}")
    print(f"cash           : ${float(acct.cash):,.2f}")
    print(f"buying_power   : ${float(acct.buying_power):,.2f}  (includes margin: never size from this)")
    print(f"trading_blocked: {acct.trading_blocked}")
    print(f"account_blocked: {acct.account_blocked}")

    clock = client.get_clock()
    print("\n=== Market clock ===")
    print(f"now        : {both(clock.timestamp)}")
    print(f"is_open    : {clock.is_open}")
    print(f"next_open  : {both(clock.next_open)}")
    print(f"next_close : {both(clock.next_close)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
