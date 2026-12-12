"""NYSE trading-day calendar (offline). The broker layer may later cross-check with Alpaca's calendar."""
from __future__ import annotations

from datetime import date, timedelta
from typing import Iterable

# Full-day NYSE closures. Early closes (e.g. 24 Dec 2026, 1pm) are still trading days.
NYSE_HOLIDAYS: frozenset[date] = frozenset({
    date(2026, 1, 1), date(2026, 1, 19), date(2026, 2, 16), date(2026, 4, 3), date(2026, 5, 25),
    date(2026, 6, 19), date(2026, 7, 3), date(2026, 9, 7), date(2026, 11, 26), date(2026, 12, 25),
    date(2027, 1, 1), date(2027, 1, 18), date(2027, 2, 15), date(2027, 3, 26), date(2027, 5, 31),
    date(2027, 6, 18), date(2027, 7, 5), date(2027, 9, 6), date(2027, 11, 25), date(2027, 12, 24),
})


def is_trading_day(d: date, holidays: Iterable[date] = NYSE_HOLIDAYS) -> bool:
    return d.weekday() < 5 and d not in set(holidays)


def add_trading_days(start: date, n: int, holidays: Iterable[date] = NYSE_HOLIDAYS) -> date:
    """The n-th trading day strictly after `start`."""
    hol = set(holidays)
    d, count = start, 0
    while count < n:
        d += timedelta(days=1)
        if is_trading_day(d, hol):
            count += 1
    return d
