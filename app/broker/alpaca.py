"""The ONLY wrapper around alpaca-py. Paper endpoint only. Every call has a timeout and retries.

submit_order() accepts nothing but an OrderApproval from app.risk and re-verifies it in the DB.
It is only called from app/execution.
"""
from __future__ import annotations

import json
import logging
import statistics
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Optional

from sqlalchemy.orm import Session

from app.broker.types import (AccountInfo, AssetQuote, BrokerOrder, BrokerPosition, CalendarDay,
                              MarketClock)
from app.config import Settings, assert_paper_only, get_settings
from app.retry import ExternalCallError, call_with_retries, http_status
from app.risk.approval import OrderApproval, verify_approval

log = logging.getLogger(__name__)
HTTP_TIMEOUT_S = 15


class BrokerError(ExternalCallError):
    pass


def _f(x: Any) -> Optional[float]:
    return None if x is None or x == "" else float(x)


def _s(x: Any) -> str:
    v = getattr(x, "value", x)
    return "" if v is None else str(v)


def _with_timeout(client: Any) -> Any:
    sess = getattr(client, "_session", None)
    if sess is not None and not getattr(sess, "_anchorline_timeout", False):
        orig = sess.request

        def request(method, url, **kw):
            kw.setdefault("timeout", HTTP_TIMEOUT_S)
            return orig(method, url, **kw)

        sess.request = request
        sess._anchorline_timeout = True
    return client


def _to_order(o: Any) -> BrokerOrder:
    raw = o.model_dump(mode="json") if hasattr(o, "model_dump") else dict(getattr(o, "__dict__", {}))
    raw = json.loads(json.dumps(raw, default=str))  # always JSON-safe for the DB
    return BrokerOrder(
        id=str(o.id), client_order_id=str(o.client_order_id), symbol=str(o.symbol), side=_s(o.side),
        qty=_f(o.qty) or 0.0, filled_qty=_f(o.filled_qty) or 0.0, filled_avg_price=_f(o.filled_avg_price),
        status=_s(o.status), submitted_at=getattr(o, "submitted_at", None),
        filled_at=getattr(o, "filled_at", None), raw=raw,
    )


class AlpacaBroker:
    def __init__(self, settings: Optional[Settings] = None, *, trading_client: Any = None,
                 data_client: Any = None, sector_lookup: Optional[Callable[[str], Optional[str]]] = None,
                 sleep: Callable[[float], None] = time.sleep, attempts: int = 4):
        self.settings = settings or get_settings()
        assert_paper_only(self.settings)  # NEVER REMOVE
        if trading_client is None:
            from alpaca.trading.client import TradingClient
            trading_client = _with_timeout(TradingClient(self.settings.ALPACA_API_KEY,
                                                         self.settings.ALPACA_SECRET_KEY, paper=True))
        if data_client is None:
            from alpaca.data.historical import StockHistoricalDataClient
            data_client = _with_timeout(StockHistoricalDataClient(self.settings.ALPACA_API_KEY,
                                                                  self.settings.ALPACA_SECRET_KEY))
        self.trading = trading_client
        self.data = data_client
        self._sector = sector_lookup
        self._sleep = sleep
        self._attempts = attempts
        self._adv_cache: dict[tuple[str, date], tuple[float, float]] = {}

    @property
    def dry_run(self) -> bool:
        return bool(self.settings.DRY_RUN)

    def _call(self, what: str, fn: Callable[[], Any]) -> Any:
        try:
            return call_with_retries(fn, what=f"alpaca {what}", attempts=self._attempts, sleep=self._sleep)
        except ExternalCallError as e:
            raise BrokerError(e.what, e.cause) from e.cause

    # ------------------------------------------------------------ account / positions / orders
    def get_account(self) -> AccountInfo:
        a = self._call("get_account", self.trading.get_account)
        return AccountInfo(equity=float(a.equity), cash=float(a.cash), status=_s(a.status),
                           trading_blocked=bool(a.trading_blocked), account_blocked=bool(a.account_blocked),
                           account_number=str(getattr(a, "account_number", "")),
                           last_equity=_f(getattr(a, "last_equity", None)))

    def get_positions(self) -> list[BrokerPosition]:
        rows = self._call("get_all_positions", self.trading.get_all_positions)
        return [BrokerPosition(symbol=str(p.symbol).upper(), qty=float(p.qty), market_value=float(p.market_value),
                               current_price=float(p.current_price), avg_entry_price=float(p.avg_entry_price),
                               lastday_price=_f(getattr(p, "lastday_price", None)))
                for p in rows]

    def get_open_orders(self) -> list[BrokerOrder]:
        from alpaca.trading.enums import QueryOrderStatus
        from alpaca.trading.requests import GetOrdersRequest
        req = GetOrdersRequest(status=QueryOrderStatus.OPEN, limit=500)
        return [_to_order(o) for o in self._call("get_orders(open)", lambda: self.trading.get_orders(filter=req))]

    def get_recent_orders(self, after: datetime) -> list[BrokerOrder]:
        from alpaca.trading.enums import QueryOrderStatus
        from alpaca.trading.requests import GetOrdersRequest
        req = GetOrdersRequest(status=QueryOrderStatus.ALL, after=after, limit=500)
        return [_to_order(o) for o in self._call("get_orders(all)", lambda: self.trading.get_orders(filter=req))]

    def get_order_by_client_id(self, client_order_id: str) -> Optional[BrokerOrder]:
        def go():
            try:
                return self.trading.get_order_by_client_id(client_order_id)
            except Exception as e:  # noqa: BLE001
                if http_status(e) == 404:
                    return None
                raise
        o = self._call(f"get_order_by_client_id({client_order_id})", go)
        return _to_order(o) if o is not None else None

    def cancel_order(self, alpaca_order_id: str) -> None:
        def go():
            try:
                self.trading.cancel_order_by_id(alpaca_order_id)
            except Exception as e:  # noqa: BLE001
                if http_status(e) in (404, 422):  # already gone / already final
                    return None
                raise
        self._call(f"cancel_order({alpaca_order_id})", go)

    # ------------------------------------------------------------ clock / calendar
    def get_clock(self) -> MarketClock:
        c = self._call("get_clock", self.trading.get_clock)
        return MarketClock(timestamp=c.timestamp, is_open=bool(c.is_open), next_open=c.next_open,
                           next_close=c.next_close)

    def get_calendar(self, start: date, end: date) -> list[CalendarDay]:
        from alpaca.trading.requests import GetCalendarRequest
        req = GetCalendarRequest(start=start, end=end)
        rows = self._call("get_calendar", lambda: self.trading.get_calendar(filters=req))
        return [CalendarDay(date=r.date, open=r.open, close=r.close) for r in rows]

    # ------------------------------------------------------------ market data
    def get_latest_price(self, symbol: str) -> Optional[float]:
        from alpaca.data.enums import DataFeed
        from alpaca.data.requests import StockLatestTradeRequest
        sym = symbol.upper()
        req = StockLatestTradeRequest(symbol_or_symbols=sym, feed=DataFeed.IEX)
        res = self._call(f"latest_trade({sym})", lambda: self.data.get_stock_latest_trade(req))
        t = res.get(sym) if isinstance(res, dict) else None
        return _f(getattr(t, "price", None))

    def get_avg_volume(self, symbol: str, days: int = 20) -> tuple[float, float]:
        """(avg daily share volume, avg daily dollar volume) over the last `days` sessions.
        Uses consolidated SIP bars (free plan: delayed >15 min, fine for daily bars); falls back to IEX."""
        from alpaca.data.enums import DataFeed
        from alpaca.data.requests import StockBarsRequest
        from alpaca.data.timeframe import TimeFrame
        sym = symbol.upper()
        today = datetime.now(timezone.utc).date()
        if (sym, today) in self._adv_cache:
            return self._adv_cache[(sym, today)]
        end = datetime.now(timezone.utc) - timedelta(minutes=16)
        start = end - timedelta(days=days * 2 + 10)
        bars: list = []
        for feed in (DataFeed.SIP, DataFeed.IEX):
            req = StockBarsRequest(symbol_or_symbols=sym, timeframe=TimeFrame.Day, start=start, end=end, feed=feed)
            try:
                res = self._call(f"bars({sym},{feed.value})", lambda: self.data.get_stock_bars(req))
                data = getattr(res, "data", res) or {}
                bars = list(data.get(sym, []))[-days:]
            except BrokerError as e:
                log.warning("daily bars via %s failed for %s: %s", feed.value, sym, e)
                bars = []
            if bars:
                break
        if not bars:
            return 0.0, 0.0
        out = (statistics.fmean(float(b.volume) for b in bars),
               statistics.fmean(float(b.volume) * float(b.close) for b in bars))
        self._adv_cache[(sym, today)] = out
        return out

    def get_price_at(self, symbol: str, ts: datetime) -> Optional[float]:
        """Last traded price at/just before `ts` (1-min bars; SIP for data older than 16 min, else IEX)."""
        from alpaca.data.enums import DataFeed
        from alpaca.data.requests import StockBarsRequest
        from alpaca.data.timeframe import TimeFrame
        sym = symbol.upper()
        ts = ts.astimezone(timezone.utc)
        recent = datetime.now(timezone.utc) - ts < timedelta(minutes=16)
        start = ts - timedelta(days=4)  # covers weekends/overnight: last bar before the news
        for feed in ((DataFeed.IEX,) if recent else (DataFeed.SIP, DataFeed.IEX)):
            req = StockBarsRequest(symbol_or_symbols=sym, timeframe=TimeFrame.Minute, start=start, end=ts, feed=feed)
            try:
                res = self._call(f"bars_at({sym},{feed.value})", lambda: self.data.get_stock_bars(req))
                bars = list((getattr(res, "data", res) or {}).get(sym, []))
            except BrokerError:
                bars = []
            if bars:
                return float(bars[-1].close)
        return None

    def get_asset_quote(self, symbol: str) -> AssetQuote:
        sym = symbol.upper()
        a = self._call(f"get_asset({sym})", lambda: self.trading.get_asset(sym))
        price = self.get_latest_price(sym)
        avg_vol, adv = self.get_avg_volume(sym)
        sector = None
        if self._sector:
            try:
                sector = self._sector(sym)
            except Exception as e:  # noqa: BLE001
                log.warning("sector lookup failed for %s: %s", sym, e)
        return AssetQuote(symbol=sym, price=price, avg_dollar_volume=adv, avg_volume=avg_vol,
                          tradable=bool(a.tradable), status=_s(a.status), asset_class=_s(getattr(a, "asset_class", "")),
                          exchange=_s(a.exchange).upper(), fractionable=bool(getattr(a, "fractionable", False)),
                          shortable=bool(getattr(a, "shortable", False)), sector=sector)

    def get_tradable_assets(self) -> dict[str, str]:
        """{symbol: company name} for all active, tradable US equities on Alpaca (cached per UTC day)."""
        today = datetime.now(timezone.utc).date()
        if getattr(self, "_tradable", None) and self._tradable[0] == today:
            return self._tradable[1]
        from alpaca.trading.enums import AssetClass, AssetStatus
        from alpaca.trading.requests import GetAssetsRequest
        req = GetAssetsRequest(status=AssetStatus.ACTIVE, asset_class=AssetClass.US_EQUITY)
        rows = self._call("get_all_assets", lambda: self.trading.get_all_assets(req))
        assets = {str(a.symbol).upper(): str(getattr(a, "name", "") or "") for a in rows if getattr(a, "tradable", False)}
        self._tradable = (today, assets)
        return assets

    def get_tradable_symbols(self) -> set[str]:
        return set(self.get_tradable_assets())

    # ------------------------------------------------------------ orders (approval required)
    def submit_order(self, session: Session, approval: OrderApproval, *, ref_price: Optional[float] = None) -> BrokerOrder:
        """Submit a market DAY order. Requires a DB-verified OrderApproval. Idempotent by client_order_id."""
        verify_approval(session, approval)
        assert_paper_only(self.settings)  # NEVER REMOVE
        cid = approval.client_order_id
        if self.dry_run:
            now = datetime.now(timezone.utc)
            return BrokerOrder(id=f"dryrun-{cid}", client_order_id=cid, symbol=approval.symbol, side=approval.side,
                               qty=approval.qty, filled_qty=approval.qty, filled_avg_price=ref_price,
                               status="dry_run", submitted_at=now, filled_at=now, raw={"dry_run": True})

        from alpaca.trading.enums import OrderSide, TimeInForce
        from alpaca.trading.requests import MarketOrderRequest
        req = MarketOrderRequest(symbol=approval.symbol, qty=approval.qty,
                                 side=OrderSide.BUY if approval.side == "buy" else OrderSide.SELL,
                                 time_in_force=TimeInForce.DAY, client_order_id=cid)

        def go():
            # Before every (re)try, check whether a previous attempt already reached Alpaca.
            try:
                existing = self.trading.get_order_by_client_id(cid)
            except Exception as e:  # noqa: BLE001
                if http_status(e) != 404:
                    raise
                existing = None
            if existing is not None:
                return existing
            try:
                return self.trading.submit_order(order_data=req)
            except Exception as e:  # noqa: BLE001
                if http_status(e) == 422 and "client_order_id" in str(e).lower():
                    return self.trading.get_order_by_client_id(cid)
                raise

        return _to_order(self._call(f"submit_order({cid})", go))
