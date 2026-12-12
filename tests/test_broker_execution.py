"""Broker + execution + reconciliation tests against fake Alpaca clients (no network, no real orders)."""
import ast
import pathlib
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from app.broker.alpaca import AlpacaBroker, BrokerError
from app.broker.monitor import check_calendar, take_equity_snapshot
from app.config import LiveTradingForbidden, Settings
from app.execution.orders import build_portfolio_state, cancel_open_orders, execute_buy, execute_sell
from app.execution.reconcile import reconcile
from app.models import EquitySnapshot, OrderRecord, RiskDecision, RunLog, Trade
from app.risk.approval import OrderApproval, UnapprovedOrder
from app.risk.guard import BuyRequest
from scripts.init_db import seed
from tests.fakes import FakeAPIError, FakeData, FakeTrading

ET = ZoneInfo("America/New_York")
NOW = datetime(2026, 12, 15, 10, 30, tzinfo=ET)
URL = "https://www.businesswire.com/news/home/20261215000001/en/Example-raises-guidance"
REASON = "Company raised full-year revenue guidance 10% above consensus in a press release this morning."
LIVE = Settings(_env_file=None, TRADING_ENABLED=True, DRY_RUN=False)
DRY = Settings(_env_file=None, TRADING_ENABLED=True, DRY_RUN=True)


@pytest.fixture
def db(session):
    seed(session)
    return session


def make(settings=LIVE, **kw):
    t, d = FakeTrading(**kw), FakeData()
    return AlpacaBroker(settings, trading_client=t, data_client=d, sleep=lambda s: None,
                        sector_lookup=lambda s: "Technology"), t, d


def req(sym="AAPL", notional=8_000):
    return BuyRequest(sym, notional, URL, REASON)


# ---------------------------------------------------------------- paper only
def test_broker_refuses_live_url():
    with pytest.raises(LiveTradingForbidden):
        AlpacaBroker(Settings(_env_file=None, ALPACA_BASE_URL="https://api.alpaca.markets"),
                     trading_client=FakeTrading(), data_client=FakeData())


# ---------------------------------------------------------------- 1-4 reads
def test_account_uses_cash_not_buying_power():
    b, t, _ = make(cash=50_000)
    a = b.get_account()
    assert a.cash == 50_000 and a.equity == 100_000 and a.trading_blocked is False
    assert not hasattr(a, "buying_power")


def test_positions_and_open_orders(db):
    b, t, _ = make()
    execute_buy(db, b, req(), now=NOW)
    assert [o.symbol for o in b.get_open_orders()] == ["AAPL"]
    t.fill(next(iter(t.orders)), 40, 200.0)
    assert [(p.symbol, p.qty) for p in b.get_positions()] == [("AAPL", 40.0)]


def test_clock():
    b, _, _ = make()
    c = b.get_clock()
    assert c.is_open is False and c.next_open.astimezone(ET).hour == 9


def test_asset_quote_price_volume_sector():
    b, _, d = make()
    q = b.get_asset_quote("AAPL")
    assert q.price == 200.0 and q.avg_volume == 50_000_000 and q.avg_dollar_volume == 200.0 * 50_000_000
    assert q.tradable and q.exchange == "NASDAQ" and q.sector == "Technology"
    assert d.bars_calls == ["sip"]


def test_avg_volume_falls_back_to_iex_when_sip_denied():
    b, _, d = make()
    d.sip_fails = True
    assert b.get_avg_volume("MSFT")[0] == 50_000_000
    assert d.bars_calls == ["sip", "iex"]


def test_calendar_check_agrees_and_warns(db):
    b, t, _ = make()
    t.calendar_days = [date(2026, 12, d) for d in (14, 15, 16, 17, 18)]
    assert check_calendar(db, b, date(2026, 12, 14), date(2026, 12, 20)) == []
    t.calendar_days.remove(date(2026, 12, 16))
    diffs = check_calendar(db, b, date(2026, 12, 14), date(2026, 12, 20))
    assert len(diffs) == 1 and "2026-12-16" in diffs[0]
    assert db.scalars(select(RunLog).where(RunLog.job == "broker.calendar_check")).all()[-1].status == "error"


# ---------------------------------------------------------------- 10. retries, never crash
def test_retries_transient_errors_then_succeeds():
    b, t, _ = make()
    t.fail_next = [FakeAPIError(503), TimeoutError("slow"), FakeAPIError(429)]
    assert b.get_account().cash == 100_000


def test_gives_up_with_brokererror_after_retries():
    b, t, _ = make()
    t.fail_next = [FakeAPIError(500)] * 10
    with pytest.raises(BrokerError):
        b.get_account()


def test_does_not_retry_client_errors():
    b, t, _ = make()
    t.fail_next = [FakeAPIError(403), FakeAPIError(500)]
    with pytest.raises(BrokerError):
        b.get_account()
    assert len(t.fail_next) == 1  # only one attempt was made


def test_buy_when_alpaca_down_does_not_crash(db):
    b, t, _ = make()
    t.fail_next = [FakeAPIError(500)] * 20
    r = execute_buy(db, b, req(), now=NOW)
    assert r.ok is False and t.submit_calls == 0
    assert db.scalar(select(RunLog).where(RunLog.job == "execution.buy")).status == "error"


# ---------------------------------------------------------------- 5-6. orders only via guard, tagged, idempotent
def test_buy_goes_through_guard_and_is_tagged(db):
    b, t, _ = make()
    r = execute_buy(db, b, req(), now=NOW)
    assert r.ok and r.order_status == "accepted"
    trade = db.get(Trade, r.trade_id)
    rec = db.scalar(select(OrderRecord).where(OrderRecord.trade_id == trade.id))
    assert rec.client_order_id == f"AL-T{trade.id}-B-D{r.decision.decision_id}" == r.client_order_id
    assert rec.client_order_id in t.orders and rec.alpaca_order_id == t.orders[rec.client_order_id].id
    assert trade.reason_text == REASON and trade.news_url == URL and trade.qty == 40  # 8% of 100k / $200
    assert trade.deadline_date == date(2026, 12, 18)
    assert db.get(RiskDecision, r.decision.decision_id).client_order_id == rec.client_order_id


def test_rejected_buy_sends_nothing(db):
    b, t, _ = make()
    r = execute_buy(db, b, BuyRequest("AAPL", 8000, "", REASON), now=NOW)
    assert not r.ok and t.submit_calls == 0 and db.scalar(select(Trade)) is None


def test_cannot_submit_without_approval(db):
    b, t, _ = make()
    with pytest.raises(UnapprovedOrder):
        b.submit_order(db, OrderApproval(999, "buy", "AAPL", 10, "AL-FAKE"))
    with pytest.raises(UnapprovedOrder):
        b.submit_order(db, "buy AAPL")  # type: ignore[arg-type]
    assert t.submit_calls == 0


def test_cannot_reuse_or_inflate_an_approval(db):
    b, t, _ = make()
    r = execute_buy(db, b, req(), now=NOW)
    good = OrderApproval(r.decision.decision_id, "buy", "AAPL", 40, r.client_order_id)
    with pytest.raises(UnapprovedOrder):  # same decision, different order tag
        b.submit_order(db, OrderApproval(good.decision_id, "buy", "AAPL", 40, "AL-OTHER"))
    with pytest.raises(UnapprovedOrder):  # more shares than approved
        b.submit_order(db, OrderApproval(good.decision_id, "buy", "AAPL", 41, good.client_order_id))
    with pytest.raises(UnapprovedOrder):  # wrong side
        b.submit_order(db, OrderApproval(good.decision_id, "sell", "AAPL", 40, good.client_order_id))
    assert t.submit_calls == 1


def test_resubmitting_same_approval_never_duplicates(db):
    b, t, _ = make()
    r = execute_buy(db, b, req(), now=NOW)
    again = OrderApproval(r.decision.decision_id, "buy", "AAPL", 40, r.client_order_id)
    o = b.submit_order(db, again)
    assert o.client_order_id == r.client_order_id and t.submit_calls == 1 and len(t.orders) == 1


def test_lost_response_retry_does_not_duplicate(db):
    b, t, _ = make()
    t.lose_response_after_submit = True  # order reaches Alpaca but the reply times out
    r = execute_buy(db, b, req(), now=NOW)
    assert r.ok and t.submit_calls == 1 and len(t.orders) == 1


def test_no_code_outside_broker_calls_alpaca_submit_and_only_execution_calls_broker_submit():
    root = pathlib.Path(__file__).resolve().parents[1] / "app"
    for py in root.rglob("*.py"):
        tree = ast.parse(py.read_text(encoding="utf-8"))
        rel = py.relative_to(root).as_posix()
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "submit_order":
                owner = ast.unparse(node.func.value)
                if owner == "self.trading":
                    assert rel == "broker/alpaca.py", f"{rel} calls Alpaca submit_order directly"
                else:
                    assert rel.startswith("execution/"), f"{rel} calls submit_order outside app/execution"


# ---------------------------------------------------------------- sells
def test_sell_flow_closes_trade_with_pnl(db):
    b, t, _ = make()
    r = execute_buy(db, b, req(), now=NOW)
    t.fill(r.client_order_id, 40, 200.0)
    reconcile(db, b, now=NOW)
    trade = db.get(Trade, r.trade_id)
    assert trade.status == "open" and float(trade.entry_price) == 200.0
    s = execute_sell(db, b, trade, reason="deadline", now=NOW)
    assert s.ok and s.client_order_id.startswith(f"AL-T{trade.id}-S-D")
    t.fill(s.client_order_id, 40, 210.0)
    reconcile(db, b, now=NOW)
    db.refresh(trade)
    assert trade.status == "closed" and float(trade.exit_price) == 210.0
    assert float(trade.realized_pnl) == 400.0 and trade.realized_pnl_pct == pytest.approx(5.0)
    assert trade.exit_reason == "deadline"


def test_sell_allowed_when_trading_switched_off(db):
    b, t, _ = make()
    r = execute_buy(db, b, req(), now=NOW)
    t.fill(r.client_order_id, 40, 200.0)
    reconcile(db, b, now=NOW)
    off = Settings(_env_file=None, TRADING_ENABLED=False, DRY_RUN=False)
    s = execute_sell(db, b, db.get(Trade, r.trade_id), reason="exit", now=NOW, settings=off)
    assert s.ok


# ---------------------------------------------------------------- 7. cancel
def test_cancel_waiting_orders_and_reconcile_marks_trade_cancelled(db):
    b, t, _ = make()
    r = execute_buy(db, b, req(), now=NOW)
    assert cancel_open_orders(db, b) == 1
    reconcile(db, b, now=NOW)
    assert db.get(Trade, r.trade_id).status == "cancelled"
    assert db.scalar(select(OrderRecord)).status == "canceled"


# ---------------------------------------------------------------- 8. reconciliation incl. partial fills
def test_partial_fill_then_cancel_keeps_filled_part(db):
    b, t, _ = make()
    r = execute_buy(db, b, req(), now=NOW)
    t.fill(r.client_order_id, 15, 199.0, final=False)
    reconcile(db, b, now=NOW)
    trade = db.get(Trade, r.trade_id)
    assert trade.status == "open" and float(trade.qty) == 15 and float(trade.entry_price) == 199.0
    t.orders[r.client_order_id].status = "canceled"
    rep = reconcile(db, b, now=NOW)
    assert db.get(Trade, r.trade_id).status == "open" and float(db.get(Trade, r.trade_id).qty) == 15
    assert rep.warnings == []


def test_reconcile_is_idempotent(db):
    b, t, _ = make()
    r = execute_buy(db, b, req(), now=NOW)
    t.fill(r.client_order_id, 40, 200.0)
    reconcile(db, b, now=NOW)
    rep2 = reconcile(db, b, now=NOW)
    assert rep2.orders_checked == 0 and float(db.get(Trade, r.trade_id).qty) == 40


def test_reconcile_recovers_order_after_submit_error(db):
    b, t, _ = make()
    t.lose_response_after_submit = True
    b._attempts = 1  # first attempt's timeout is final -> submit_error recorded locally
    r = execute_buy(db, b, req(), now=NOW)
    assert r.order_status == "submit_error" and len(t.orders) == 1
    b._attempts = 4
    t.fill(r.client_order_id, 40, 200.0)
    reconcile(db, b, now=NOW)
    assert db.get(Trade, r.trade_id).status == "open"


def test_reconcile_marks_never_sent_order_without_resending(db):
    b, t, _ = make()
    def always_500(order_data):  # every submit attempt fails before reaching Alpaca
        raise FakeAPIError(500)
    t.submit_order = always_500
    r = execute_buy(db, b, req(), now=NOW)
    assert r.order_status == "submit_error" and len(t.orders) == 0
    reconcile(db, b, now=datetime.now(timezone.utc) + timedelta(minutes=5))
    assert db.scalar(select(OrderRecord)).status == "not_sent"
    assert db.get(Trade, r.trade_id).status == "cancelled" and len(t.orders) == 0


def test_reconcile_warns_on_position_mismatch_and_unknown_orders(db):
    b, t, _ = make()
    from types import SimpleNamespace as NS
    t.positions["TSLA"] = NS(symbol="TSLA", qty="5", market_value="2000", current_price="400", avg_entry_price="400")
    t.orders["manual-1"] = NS(id="x1", client_order_id="manual-1", symbol="TSLA", side="buy", qty="5",
                              filled_qty="5", filled_avg_price="400", status="filled",
                              submitted_at=None, filled_at=None)
    rep = reconcile(db, b, now=NOW)
    assert any("TSLA" in w and "mismatch" in w for w in rep.warnings)
    assert any("Unknown Alpaca order" in w for w in rep.warnings)


def test_portfolio_state_counts_waiting_buys(db):
    b, t, _ = make()
    execute_buy(db, b, req(), now=NOW)
    pf = build_portfolio_state(db, b)
    assert "AAPL" in pf.pending_buy_symbols and pf.pending_buy_notional == pytest.approx(8_000)
    # a second buy of the same stock is blocked while the first is still waiting
    assert execute_buy(db, b, req(), now=NOW).ok is False


# ---------------------------------------------------------------- 9. snapshots
def test_equity_snapshot_with_spy(db):
    b, t, _ = make(equity=101_000, cash=60_000)
    from types import SimpleNamespace as NS
    t.positions["AAPL"] = NS(symbol="AAPL", qty="205", market_value="41000", current_price="200", avg_entry_price="190")
    snap = take_equity_snapshot(db, b)
    assert float(snap.equity) == 101_000 and float(snap.cash) == 60_000
    assert float(snap.positions_value) == 41_000 and float(snap.spy_price) == 600.0


def test_snapshot_failure_is_logged_not_raised(db):
    b, t, _ = make()
    t.fail_next = [FakeAPIError(500)] * 10
    assert take_equity_snapshot(db, b) is None
    assert db.scalar(select(EquitySnapshot)) is None
    assert db.scalar(select(RunLog).where(RunLog.job == "broker.snapshot")).status == "error"


# ---------------------------------------------------------------- 11. dry run
def test_dry_run_records_but_never_sends(db):
    b, t, _ = make(settings=DRY)
    r = execute_buy(db, b, req(), now=NOW, settings=DRY)
    assert r.ok and r.order_status == "dry_run" and t.submit_calls == 0 and t.orders == {}
    trade = db.get(Trade, r.trade_id)
    assert trade.status == "open" and float(trade.entry_price) == 200.0
    assert "DRY RUN" in db.scalars(select(RunLog).where(RunLog.job == "execution.buy")).all()[-1].message
    # simulated holding blocks a duplicate and uses up cash
    pf = build_portfolio_state(db, b)
    assert "AAPL" in pf.positions and pf.cash == pytest.approx(92_000)
    assert execute_buy(db, b, req(), now=NOW, settings=DRY).ok is False
    # simulated sell closes the trade, still nothing sent
    s = execute_sell(db, b, trade, reason="test exit", now=NOW, settings=DRY)
    db.refresh(trade)
    assert s.ok and trade.status == "closed" and t.submit_calls == 0
    # reconcile leaves dry-run records alone
    rep = reconcile(db, b, now=NOW)
    assert rep.orders_checked == 0 and rep.warnings == []
