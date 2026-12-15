"""In-memory fake of the alpaca-py clients. Never touches the network."""
from __future__ import annotations

import itertools
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace as NS


class FakeAPIError(Exception):
    def __init__(self, status_code, msg="error"):
        super().__init__(msg)
        self.status_code = status_code


class FakeTrading:
    def __init__(self, equity=100_000.0, cash=100_000.0):
        self.account = NS(equity=str(equity), cash=str(cash), buying_power=str(cash * 2), status="ACTIVE",
                          trading_blocked=False, account_blocked=False, account_number="PAFAKE")
        self.positions: dict[str, NS] = {}
        self.orders: dict[str, NS] = {}  # by client_order_id
        self.submit_calls = 0
        self.fail_next: list[Exception] = []  # raised by the next calls to any method
        self.lose_response_after_submit = False
        self.calendar_days: list[date] = []
        self._ids = itertools.count(1)
        self.assets = {}

    def _maybe_fail(self):
        if self.fail_next:
            raise self.fail_next.pop(0)

    def get_account(self):
        self._maybe_fail()
        return self.account

    def get_all_positions(self):
        self._maybe_fail()
        return list(self.positions.values())

    def get_orders(self, filter=None):
        self._maybe_fail()
        st = getattr(getattr(filter, "status", None), "value", "all")
        if st == "open":
            return [o for o in self.orders.values() if o.status in ("new", "accepted", "partially_filled")]
        return list(self.orders.values())

    def get_order_by_client_id(self, cid):
        self._maybe_fail()
        if cid not in self.orders:
            raise FakeAPIError(404, "order not found")
        return self.orders[cid]

    def submit_order(self, order_data):
        self._maybe_fail()
        self.submit_calls += 1
        cid = order_data.client_order_id
        if cid in self.orders:
            raise FakeAPIError(422, "client_order_id must be unique")
        o = NS(id=f"alp-{next(self._ids)}", client_order_id=cid, symbol=order_data.symbol,
               side=order_data.side.value, qty=str(order_data.qty), filled_qty="0", filled_avg_price=None,
               status="accepted", submitted_at=datetime.now(timezone.utc), filled_at=None)
        self.orders[cid] = o
        if self.lose_response_after_submit:
            self.lose_response_after_submit = False
            raise TimeoutError("read timed out")
        return o

    def cancel_order_by_id(self, oid):
        self._maybe_fail()
        for o in self.orders.values():
            if o.id == oid:
                o.status = "canceled"
                return None
        raise FakeAPIError(404)

    def get_clock(self):
        self._maybe_fail()
        now = datetime(2026, 12, 12, 11, 33, tzinfo=timezone.utc)
        return NS(timestamp=now, is_open=False, next_open=datetime(2026, 12, 14, 14, 30, tzinfo=timezone.utc),
                  next_close=datetime(2026, 12, 14, 21, 0, tzinfo=timezone.utc))

    def get_calendar(self, filters=None):
        self._maybe_fail()
        return [NS(date=d, open=datetime.combine(d, datetime.min.time()), close=datetime.combine(d, datetime.min.time()))
                for d in self.calendar_days if filters.start <= d <= filters.end]

    def get_asset(self, sym):
        self._maybe_fail()
        return self.assets.get(sym, NS(symbol=sym, tradable=True, status="active", asset_class="us_equity",
                                       exchange="NASDAQ", fractionable=True, shortable=True))

    # ---- helpers for tests
    def fill(self, cid, qty, price, final=True):
        o = self.orders[cid]
        o.filled_qty = str(qty)
        o.filled_avg_price = str(price)
        o.filled_at = datetime.now(timezone.utc)
        o.status = "filled" if final and float(qty) >= float(o.qty) else "partially_filled"
        sym = o.symbol
        cur = float(self.positions[sym].qty) if sym in self.positions else 0.0
        new = cur + (float(qty) if o.side == "buy" else -float(qty))
        if new > 0:
            self.positions[sym] = NS(symbol=sym, qty=str(new), market_value=str(new * price),
                                     current_price=str(price), avg_entry_price=str(price))
        else:
            self.positions.pop(sym, None)


class FakeData:
    def __init__(self, prices=None, daily_volume=50_000_000):
        self.prices = prices or {"AAPL": 200.0, "SPY": 600.0, "MSFT": 400.0}
        self.daily_volume = daily_volume
        self.bars_calls = []
        self.sip_fails = False

    def get_stock_latest_trade(self, req):
        sym = req.symbol_or_symbols
        return {sym: NS(price=self.prices[sym])} if sym in self.prices else {}

    def get_stock_bars(self, req):
        self.bars_calls.append(req.feed.value)
        if self.sip_fails and req.feed.value == "sip":
            raise FakeAPIError(403, "subscription does not permit querying recent SIP data")
        sym = req.symbol_or_symbols
        px = self.prices.get(sym, 10.0)
        start = date(2026, 11, 1)
        px = getattr(self, "bar_prices", {}).get(sym, px)
        bars = [NS(volume=self.daily_volume, close=px, timestamp=start + timedelta(days=i)) for i in range(30)]
        return NS(data={sym: bars})
