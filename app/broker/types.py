"""Plain data returned by the broker layer (no alpaca-py objects leak out)."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Optional


@dataclass
class AccountInfo:
    equity: float
    cash: float
    status: str
    trading_blocked: bool
    account_blocked: bool
    account_number: str = ""
    last_equity: Optional[float] = None    # equity at the previous market close (for the day change)
    # buying_power is deliberately NOT exposed: it includes margin and must never drive decisions.


@dataclass
class BrokerPosition:
    symbol: str
    qty: float
    market_value: float
    current_price: float
    avg_entry_price: float
    lastday_price: Optional[float] = None  # previous close (for the day change)


@dataclass
class BrokerOrder:
    id: str
    client_order_id: str
    symbol: str
    side: str
    qty: float
    filled_qty: float
    filled_avg_price: Optional[float]
    status: str
    submitted_at: Optional[datetime] = None
    filled_at: Optional[datetime] = None
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class MarketClock:
    timestamp: datetime
    is_open: bool
    next_open: datetime
    next_close: datetime


@dataclass
class CalendarDay:
    date: date
    open: datetime
    close: datetime


@dataclass
class AssetQuote:
    symbol: str
    price: Optional[float]
    avg_dollar_volume: float
    avg_volume: float
    tradable: bool
    status: str
    asset_class: str
    exchange: str
    fractionable: bool = False
    shortable: bool = False
    sector: Optional[str] = None


FINAL_ORDER_STATUSES = {"filled", "canceled", "expired", "rejected", "done_for_day", "replaced",
                        "dry_run", "not_sent"}
