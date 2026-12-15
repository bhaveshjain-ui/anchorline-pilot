"""Tests for app/risk: every safety rule, sizing, sells, deadlines, trims, bans and logging."""
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from app.config import Settings
from app.models import RiskDecision, RuleSet, RunLog, SystemFlag, Trade
from app.risk import (AssetInfo, BuyRequest, PortfolioState, Position, check_buy, check_drawdown,
                      check_sell, find_banned_holdings, find_trims, must_sell_by)
from app.risk.guard import FLAG_BUYING_HALTED, FLAG_TRADING_ENABLED, set_flag
from app.rules import get_active_rules
from scripts.init_db import RULES_V1, seed

ET = ZoneInfo("America/New_York")
TUE_1030 = datetime(2026, 12, 15, 10, 30, tzinfo=ET)
ON = Settings(_env_file=None, TRADING_ENABLED=True)
URL = "https://www.sec.gov/Archives/edgar/data/320193/000032019326000001/form8-k.htm"
REASON = "8-K filed: company raised full-year guidance by 12%, above consensus; expect post-news drift."


@pytest.fixture
def db(session):
    seed(session)
    return session


def change_rules(session, **changes):
    """Simulate Karthik's emailed rule change: new active version, old one deactivated."""
    cur = session.scalar(select(RuleSet).where(RuleSet.active.is_(True)))
    cur.active = False
    session.add(RuleSet(version=cur.version + 1, rules={**cur.rules, **changes}, active=True,
                        change_summary=f"test change {changes}"))
    session.commit()


def asset(sym="AAPL", price=100.0, **kw):
    base = dict(symbol=sym, price=price, asset_class="us_equity", exchange="NASDAQ", tradable=True,
                status="active", avg_dollar_volume=5e9, sector="Technology")
    base.update(kw)
    return AssetInfo(**base)


def pf(equity=100_000.0, cash=100_000.0, positions=None, **kw):
    return PortfolioState(equity=equity, cash=cash, positions=positions or {}, **kw)


def buy(db, sym="AAPL", notional=5_000, a=None, p=None, now=TUE_1030, settings=ON, url=URL, reason=REASON):
    return check_buy(db, BuyRequest(sym, notional, url, reason), a or asset(sym), p or pf(),
                     now=now, settings=settings)


def assert_rejected(d, fragment):
    assert d.approved is False, d.reasons
    assert any(fragment.lower() in r.lower() for r in d.reasons), d.reasons


# ---------------------------------------------------------------- happy path + logging
def test_good_buy_is_approved_and_logged(db):
    d = buy(db)
    assert d.approved and d.qty == 50 and d.notional == 5_000
    row = db.get(RiskDecision, d.decision_id)
    assert row.approved and row.kind == "buy" and row.symbol == "AAPL" and row.rule_set_version == 1


def test_every_rejection_is_logged_with_reason(db):
    d = buy(db, url="")
    row = db.get(RiskDecision, d.decision_id)
    assert row.approved is False and row.reasons and "news link" in row.reasons[0]


# ---------------------------------------------------------------- 1. paper only
def test_rejects_live_account(db):
    live = Settings(_env_file=None, TRADING_ENABLED=True, ALPACA_BASE_URL="https://api.alpaca.markets")
    assert_rejected(buy(db, settings=live), "paper")


def test_sell_also_rejected_on_live_account(db):
    live = Settings(_env_file=None, ALPACA_BASE_URL="https://api.alpaca.markets")
    p = pf(positions={"AAPL": Position("AAPL", 10, 1000, 100)})
    assert_rejected(check_sell(db, "AAPL", 10, p, settings=live), "paper")


# ---------------------------------------------------------------- 2. switched off / kill switch
def test_rejects_when_trading_disabled_in_settings(db):
    assert_rejected(buy(db, settings=Settings(_env_file=None, TRADING_ENABLED=False)), "switched off")


def test_rejects_when_trading_disabled_by_db_flag(db):
    set_flag(db, FLAG_TRADING_ENABLED, "false")
    assert_rejected(buy(db), "switched off")


def test_rejects_when_buying_halted_flag_set(db):
    set_flag(db, FLAG_BUYING_HALTED, "manual halt")
    assert_rejected(buy(db), "halted")


def test_drawdown_over_limit_trips_kill_switch_and_records_why(db):
    d = buy(db, p=pf(equity=91_900, cash=91_900))  # -8.1%
    assert_rejected(d, "kill switch")
    flag = db.scalar(select(SystemFlag).where(SystemFlag.key == FLAG_BUYING_HALTED))
    assert flag and "8.10%" in flag.value
    assert db.scalar(select(RunLog).where(RunLog.job == "risk.kill_switch")).status == "error"
    # stays halted even if equity recovers
    assert_rejected(buy(db, p=pf()), "halted")


def test_drawdown_exactly_at_limit_does_not_trip(db):
    assert check_drawdown(db, 92_000) is False
    assert buy(db, p=pf(equity=92_000, cash=92_000)).approved


def test_drawdown_limit_read_from_rules(db):
    change_rules(db, max_drawdown_kill_pct=5)
    assert_rejected(buy(db, p=pf(equity=94_000, cash=94_000)), "kill switch")


# ---------------------------------------------------------------- 3. instrument quality
def test_rejects_penny_stock(db):
    assert_rejected(buy(db, a=asset(price=4.99)), "penny")


def test_rejects_illiquid_stock(db):
    assert_rejected(buy(db, a=asset(avg_dollar_volume=1_000_000)), "illiquid")


def test_rejects_crypto(db):
    assert_rejected(buy(db, sym="BTC/USD", a=asset("BTC/USD", asset_class="crypto")), "ticker")
    assert_rejected(buy(db, sym="BTCX", a=asset("BTCX", asset_class="crypto")), "asset class")


def test_rejects_option_symbol(db):
    assert_rejected(buy(db, sym="AAPL261218C00200000", a=asset("AAPL261218C00200000")), "ticker")


def test_rejects_otc_exchange(db):
    assert_rejected(buy(db, a=asset(exchange="OTC")), "exchange")


def test_rejects_untradable_asset(db):
    assert_rejected(buy(db, a=asset(tradable=False)), "tradable")


def test_rejects_short_or_negative_amount(db):
    assert_rejected(buy(db, notional=-5000), "short")
    assert_rejected(buy(db, notional=0), "positive")


def test_min_price_read_from_rules(db):
    change_rules(db, min_price=150)
    assert_rejected(buy(db), "penny")


# ---------------------------------------------------------------- 4. news link + reason
@pytest.mark.parametrize("url", ["", "not a url", "ftp://x.com/a", "javascript:alert(1)", "https://"])
def test_rejects_missing_or_bad_news_link(db, url):
    assert_rejected(buy(db, url=url), "news link")


@pytest.mark.parametrize("reason", ["", "   ", "good news"])
def test_rejects_missing_or_short_reason(db, reason):
    assert_rejected(buy(db, reason=reason), "reason")


# ---------------------------------------------------------------- 5. time / pilot window
def test_rejects_after_cutoff(db):
    assert_rejected(buy(db, now=datetime(2026, 12, 15, 15, 0, tzinfo=ET)), "too late")
    assert buy(db, now=datetime(2026, 12, 15, 14, 59, tzinfo=ET)).approved


def test_cutoff_read_from_rules(db):
    change_rules(db, no_entries_after_et="10:00")
    assert_rejected(buy(db), "too late")


def test_last_pilot_day_allows_buys_before_noon(db):
    d = buy(db, now=datetime(2026, 12, 18, 11, 59, tzinfo=ET))
    assert d.approved
    assert must_sell_by(date(2026, 12, 18), get_active_rules(db)) == date(2026, 12, 18)


def test_last_pilot_day_rejects_buys_from_noon(db):
    assert_rejected(buy(db, now=datetime(2026, 12, 18, 12, 0, tzinfo=ET)), "last day")


def test_last_day_cutoff_read_from_rules(db):
    change_rules(db, last_day_no_entries_after_et="10:00")
    assert_rejected(buy(db, now=datetime(2026, 12, 18, 10, 30, tzinfo=ET)), "last day")
    assert buy(db, sym="MSFT", a=asset("MSFT"), now=datetime(2026, 12, 18, 9, 45, tzinfo=ET)).approved


def test_last_day_cutoff_does_not_apply_on_other_days(db):
    assert buy(db, now=datetime(2026, 12, 17, 13, 0, tzinfo=ET)).approved


def test_rejects_after_pilot_end(db):
    assert_rejected(buy(db, now=datetime(2026, 12, 21, 10, 0, tzinfo=ET)), "pilot ended")


def test_cutoff_uses_new_york_time_not_utc(db):
    # 19:30 UTC = 14:30 ET (allowed); 20:30 UTC = 15:30 ET (blocked)
    assert buy(db, now=datetime(2026, 12, 15, 19, 30, tzinfo=timezone.utc)).approved
    assert_rejected(buy(db, sym="MSFT", a=asset("MSFT"),
                        now=datetime(2026, 12, 15, 20, 30, tzinfo=timezone.utc)), "too late")


# ---------------------------------------------------------------- 6. already own / sold today
def test_rejects_if_already_owned(db):
    p = pf(positions={"AAPL": Position("AAPL", 10, 1000, 100)})
    assert_rejected(buy(db, p=p), "already own")


def test_rejects_if_buy_pending(db):
    assert_rejected(buy(db, p=pf(pending_buy_symbols={"AAPL"})), "already own")


def test_rejects_if_sold_earlier_today(db):
    db.add(Trade(symbol="AAPL", qty=10, reason_text=REASON, news_url=URL, status="closed",
                 entry_time=datetime(2026, 12, 14, 15, 0, tzinfo=timezone.utc),
                 exit_time=datetime(2026, 12, 15, 14, 45, tzinfo=timezone.utc)))  # 09:45 ET today
    db.commit()
    assert_rejected(buy(db), "sold earlier today")


def test_sold_yesterday_is_fine(db):
    db.add(Trade(symbol="AAPL", qty=10, reason_text=REASON, news_url=URL, status="closed",
                 entry_time=datetime(2026, 12, 14, 15, 0, tzinfo=timezone.utc),
                 exit_time=datetime(2026, 12, 14, 19, 0, tzinfo=timezone.utc)))
    db.commit()
    assert buy(db).approved


# ---------------------------------------------------------------- 7. count limits
def _add_buys_today(db, n):
    for i in range(n):
        db.add(Trade(symbol=f"X{i}", qty=1, reason_text=REASON, news_url=URL, status="open",
                     entry_time=datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)))
    db.commit()


def test_rejects_too_many_buys_today(db):
    _add_buys_today(db, 8)
    assert_rejected(buy(db), "buys today")


def test_cancelled_buys_do_not_count(db):
    _add_buys_today(db, 7)
    db.add(Trade(symbol="Z", qty=1, reason_text=REASON, news_url=URL, status="cancelled",
                 entry_time=datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)))
    db.commit()
    assert buy(db).approved


def test_daily_buy_limit_read_from_rules(db):
    change_rules(db, max_new_entries_per_day=2)
    _add_buys_today(db, 2)
    assert_rejected(buy(db), "buys today")


def test_rejects_too_many_holdings(db):
    positions = {f"S{i}": Position(f"S{i}", 1, 100, 100) for i in range(10)}
    assert_rejected(buy(db, p=pf(positions=positions)), "holding")


def test_pending_buys_count_as_holdings(db):
    positions = {f"S{i}": Position(f"S{i}", 1, 100, 100) for i in range(9)}
    assert_rejected(buy(db, p=pf(positions=positions, pending_buy_symbols={"P1"})), "holding")


# ---------------------------------------------------------------- 8. bans (changeable by email)
def test_rejects_banned_symbol_after_rule_change(db):
    assert buy(db).approved
    change_rules(db, banned_symbols=["aapl"])
    assert_rejected(buy(db, p=pf()), "banned")


def test_rejects_banned_sector(db):
    change_rules(db, banned_sectors=["technology"])
    assert_rejected(buy(db), "sector")


# ---------------------------------------------------------------- sizing (shrink, don't reject)
def test_shrinks_to_target_8pct(db):
    d = buy(db, notional=20_000)
    assert d.approved and d.notional == 8_000 and d.qty == 80
    assert any("8" in r and "target" in r for r in d.reasons)


def test_target_read_from_rules(db):
    change_rules(db, target_position_pct=5, trim_threshold_pct=6)
    d = buy(db, notional=20_000)
    assert d.approved and d.notional == 5_000


def test_shrinks_to_cash_keeping_10pct_floor(db):
    d = buy(db, p=pf(equity=100_000, cash=15_000), notional=8_000)  # spare = 15k - 10k = 5k
    assert d.approved and d.notional == 5_000 and any("cash floor" in r for r in d.reasons)


def test_pending_buys_reduce_spare_cash(db):
    d = buy(db, p=pf(cash=15_000, pending_buy_notional=3_000), notional=8_000)  # spare 2k
    assert d.approved and d.notional == 2_000


def test_rejects_when_shrunk_below_500(db):
    assert_rejected(buy(db, p=pf(cash=10_400), notional=8_000), "below $500")


def test_rejects_when_no_spare_cash(db):
    assert_rejected(buy(db, p=pf(cash=9_000), notional=8_000), "minimum")


def test_whole_shares_and_min_order_after_rounding(db):
    d = buy(db, a=asset(price=333.0), notional=1_000)
    assert d.approved and d.qty == 3 and d.notional == pytest.approx(999.0)
    assert_rejected(buy(db, sym="MSFT", a=asset("MSFT", price=450.0), notional=800), "minimum")  # 1 share = $450 < $500


def test_never_uses_buying_power(db):
    # PortfolioState has no buying_power at all; sizing can only see cash.
    assert not hasattr(pf(), "buying_power")
    d = buy(db, p=pf(equity=100_000, cash=12_000), notional=8_000)
    assert d.notional == 2_000


def test_never_exceeds_10pct(db):
    d = buy(db, notional=1_000_000)
    assert d.approved and d.notional <= 10_000


# ---------------------------------------------------------------- sells
def test_sell_allowed_even_when_trading_off(db):
    set_flag(db, FLAG_TRADING_ENABLED, "false")
    set_flag(db, FLAG_BUYING_HALTED, "halt")
    off = Settings(_env_file=None, TRADING_ENABLED=False)
    p = pf(positions={"AAPL": Position("AAPL", 10, 1000, 100)})
    d = check_sell(db, "AAPL", 10, p, settings=off)
    assert d.approved and d.qty == 10
    assert db.get(RiskDecision, d.decision_id).kind == "sell"


def test_sell_never_more_than_owned(db):
    p = pf(positions={"AAPL": Position("AAPL", 10, 1000, 100)})
    d = check_sell(db, "AAPL", 25, p, settings=ON)
    assert d.approved and d.qty == 10 and any("never sell more" in r for r in d.reasons)


def test_sell_rejected_if_not_owned(db):
    assert_rejected(check_sell(db, "TSLA", 5, pf(), settings=ON), "do not own")


def test_sell_rejects_zero_qty(db):
    p = pf(positions={"AAPL": Position("AAPL", 10, 1000, 100)})
    assert_rejected(check_sell(db, "AAPL", 0, p, settings=ON), "positive")


# ---------------------------------------------------------------- must-sell-by
def test_must_sell_by_three_trading_days(db):
    r = get_active_rules(db)
    assert must_sell_by(date(2026, 12, 14), r) == date(2026, 12, 17)  # Mon -> Thu


def test_must_sell_by_capped_at_pilot_end(db):
    r = get_active_rules(db)
    assert must_sell_by(date(2026, 12, 16), r) == date(2026, 12, 18)  # Wed -> would be Mon 21
    assert must_sell_by(date(2026, 12, 17), r) == date(2026, 12, 18)


def test_must_sell_by_skips_weekend_and_holiday(db):
    change_rules(db, pilot_end_date="2027-01-31")
    r = get_active_rules(db)
    assert must_sell_by(date(2026, 12, 23), r) == date(2026, 12, 29)  # skips 25 Dec + weekend


def test_must_sell_by_reads_holding_days_from_rules(db):
    change_rules(db, max_holding_trading_days=1)
    assert must_sell_by(date(2026, 12, 14), get_active_rules(db)) == date(2026, 12, 15)


# ---------------------------------------------------------------- trims
def test_find_trims_above_9_5pct(db):
    p = pf(positions={
        "AAPL": Position("AAPL", 100, 9_600, 96.0),   # 9.6% -> trim to 8%
        "MSFT": Position("MSFT", 10, 9_400, 940.0),   # 9.4% -> fine
    })
    trims = find_trims(db, p)
    assert [t.symbol for t in trims] == ["AAPL"]
    assert trims[0].qty == 17  # ceil((9600-8000)/96)


def test_trim_threshold_read_from_rules(db):
    change_rules(db, trim_threshold_pct=9.0)
    p = pf(positions={"MSFT": Position("MSFT", 10, 9_400, 940.0)})
    assert [t.symbol for t in find_trims(db, p)] == ["MSFT"]


# ---------------------------------------------------------------- banned holdings
def test_find_banned_holdings_after_rule_change(db):
    p = pf(positions={"AAPL": Position("AAPL", 10, 1000, 100, sector="Technology"),
                      "XOM": Position("XOM", 10, 1000, 100, sector="Energy"),
                      "JPM": Position("JPM", 10, 1000, 100, sector="Financials")})
    assert find_banned_holdings(db, p) == []
    change_rules(db, banned_symbols=["JPM"], banned_sectors=["Energy"])
    out = {s.symbol: s.qty for s in find_banned_holdings(db, p)}
    assert out == {"JPM": 10, "XOM": 10}


# ---------------------------------------------------------------- rules validation
def test_rules_never_allow_above_10pct_or_short(db):
    change_rules(db, max_position_pct=15)
    with pytest.raises(Exception):
        get_active_rules(db)


def test_seed_v1_has_step2_keys():
    for k in ("min_order_usd", "starting_equity", "allowed_exchanges", "last_day_no_entries_after_et"):
        assert k in RULES_V1



def test_rejects_section_page_as_news_link(db):
    """A listing page (e.g. Business Wire's energy section) cannot back a trade: graders must reach the story."""
    assert_rejected(buy(db, url="https://www.businesswire.com/newsroom/industry/energy/oil-gas"), "section/listing page")
