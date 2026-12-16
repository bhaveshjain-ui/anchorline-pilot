"""3-view dashboard: home, Karthik, Family (1..14), Mr Anand; escaping; router."""
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.dashboard import views
from app.models import (CostLedger, EmailRecord, EquitySnapshot, Family, LearningLog, RuleSet, RunLog, Source,
                        Trade)
from scripts.init_db import seed

UTC = timezone.utc
NOW = datetime(2026, 12, 16, 14, 0, tzinfo=UTC)
EVIL = "<script>alert('x')</script>"


class Broker:
    def __init__(self, equity=101_000.0, cash=60_000.0, prices=None, fail=False):
        self.equity, self.cash, self.prices, self.fail = equity, cash, prices or {}, fail

    def get_account(self):
        if self.fail:
            raise RuntimeError("alpaca down")
        return SimpleNamespace(equity=self.equity, cash=self.cash)

    def get_positions(self):
        if self.fail:
            raise RuntimeError("alpaca down")
        return [SimpleNamespace(symbol=s, current_price=p) for s, p in self.prices.items()]


def _src(session):
    return session.scalar(select(Source).order_by(Source.id))


def _trade(session, sym, entry, status="open", exit_price=None, pnl=None, pct=None, reason=None):
    t = Trade(symbol=sym, qty=10, entry_price=entry, entry_time=NOW - timedelta(hours=20), status=status,
              reason_text=reason or f"{sym} won a large contract; market has not priced it in.",
              news_url=f"https://example.com/news/{sym.lower()}-wins-contract-123456", source_id=_src(session).id,
              exit_price=exit_price, exit_time=NOW - timedelta(hours=2) if status == "closed" else None,
              realized_pnl=pnl, realized_pnl_pct=pct, deadline_date=date(2026, 12, 17),
              exit_reason="Take-profit target reached" if status == "closed" else None)
    session.add(t)
    session.commit()
    return t


@pytest.fixture
def full(session):
    seed(session)
    _trade(session, "ACME", 50.0)
    _trade(session, "BETA", 20.0)
    _trade(session, "WINR", 10.0, status="closed", exit_price=10.6, pnl=6.0, pct=6.0)
    _trade(session, "LOSR", 30.0, status="closed", exit_price=29.1, pnl=-9.0, pct=-3.0)
    for i in range(5):
        session.add(EquitySnapshot(ts=NOW - timedelta(hours=5 - i), equity=100_000 + i * 100, cash=50_000,
                                   positions_value=50_000 + i * 100, spy_price=690 + i))
    session.add_all([CostLedger(date=date(2026, 12, 15), category="llm", usd=1.25, input_tokens=1, output_tokens=1),
                     CostLedger(date=date(2026, 12, 16), category="llm", usd=0.5, input_tokens=1, output_tokens=1)])
    session.add(EmailRecord(direction="in", message_id="<m1@x>", from_addr="squad_1@pg27.mesaschool.co",
                            subject="Rule change: max 5% per stock", classification="RULE_CHANGE", auth_passed=True,
                            action_taken="Applied as rules v2; trimmed ACME", received_or_sent_at=NOW))
    session.add(EmailRecord(direction="in", message_id="<m2@x>", from_addr="evil@spoof.example",
                            subject=EVIL, classification="SUSPICIOUS", auth_passed=False,
                            action_taken="Ignored (not from Karthik)", received_or_sent_at=NOW))
    v1 = session.scalar(select(RuleSet).where(RuleSet.active.is_(True)))
    v1.active = False
    new_rules = dict(v1.rules, max_position_pct=5, trim_threshold_pct=5, target_position_pct=4)
    session.add(RuleSet(version=v1.version + 1, rules=new_rules, active=True, change_summary="Karthik email: 5% cap",
                        effective_from=NOW))
    session.add(LearningLog(ts=NOW, source_id=_src(session).id, old_trust=0.7, new_trust=0.75, explanation="beat SPY"))
    session.add(RunLog(job="news", status="ok", message="fetched 10"))
    session.commit()
    return session


def test_index_links_to_three_views_and_all_families(full):
    html = views.render_index(full, Broker(), now=NOW)
    for href in ('href="/karthik"', 'href="/family/1"', 'href="/anand"', 'href="/family/14"'):
        assert href in html
    assert "$101,000.00" in html and "+1.00%" in html


def test_karthik_view_has_everything(full):
    html = views.render_karthik(full, Broker(prices={"ACME": 55.0}), public=True, now=NOW)
    assert "ACME" in html and "won a large contract" in html
    assert 'href="https://example.com/news/acme-wins-contract-123456" target="_blank"' in html
    assert "now $55.00" in html and "+$50.00 (+10.00%) so far" in html
    assert "2 / 20" in html                                   # completed round trips vs target
    assert "$1.25" in html and "$0.50" in html and "$1.75" in html   # AI cost per day + total
    assert "Rule change: max 5% per stock" in html and "Applied as rules v2" in html
    assert "max_position_pct: 10" in html and "→ 5" in html  # rule diff
    assert "0.70 → 0.75" in html and "Source trust" in html
    assert "new Chart(" in html and "public copy, refreshed every 2 minutes" in html


def test_untrusted_text_is_escaped(full):
    _trade(full, "EVIL", 5.0, reason=EVIL + " reason")
    html = views.render_karthik(full, now=NOW)
    assert "<script>alert" not in html and "&lt;script&gt;" in html


def test_chart_json_cannot_break_out_of_script():
    assert "</" not in str(views._js({"a": "</script><script>x()"}))


def test_family_1_and_14_maths(full):
    fams = list(full.scalars(select(Family).order_by(Family.id)))
    b = Broker(equity=110_000.0, cash=40_000.0)
    one = views.family_share(full, 1, b)
    pct1 = float(fams[0].ownership_pct)
    assert one["value"] == pytest.approx(110_000 * pct1 / 100)
    assert one["pnl"] == pytest.approx(10_000 * pct1 / 100) and one["pnl_pct"] == pytest.approx(10.0)
    last = views.family_share(full, 14, b)
    assert last["value"] == pytest.approx(110_000 * float(fams[13].ownership_pct) / 100)
    html = views.render_family(full, 1, b, now=NOW)
    assert f"owns <b>{pct1:.2f}%</b>" in html and "up" in html and "since the pilot started on 14 Dec" in html
    assert 'href="/family/14"' in html and 'href="/family/1"' in html  # nav + other families


def test_family_down_wording(full):
    html = views.render_family(full, 2, Broker(equity=95_000.0), now=NOW)
    assert "down" in html and "-5.00%" in html


def test_unknown_family_raises_and_has_friendly_page(full):
    with pytest.raises(views.FamilyNotFound):
        views.render_family(full, 15)
    assert "Family not found" in views.render_family_not_found(full, 15)


def test_anand_best_worst_from_closed_trades(full):
    html = views.render_anand(full, Broker(), now=NOW)
    assert "WINR" in html and "+6.00%" in html and "LOSR" in html and "-3.00%" in html
    assert "2 / 20" in html and "$1.75" in html and "+1.00%" in html


def test_anand_best_worst_without_closed_trades(session):
    seed(session)
    _trade(session, "UPPP", 10.0)
    _trade(session, "DOWN", 10.0)
    html = views.render_anand(session, Broker(prices={"UPPP": 11.0, "DOWN": 9.5}), now=NOW)
    assert "No trade has been completed yet" in html
    assert "UPPP" in html and "+10.00%" in html and "DOWN" in html and "-5.00%" in html


def test_anand_with_no_trades_and_broker_down(session):
    seed(session)
    html = views.render_anand(session, Broker(fail=True), now=NOW)
    assert "No trades yet" in html and "$100,000.00" in html


def test_render_all_pages(full):
    pages = views.render_all(full, Broker(), now=NOW)
    assert set(pages) == {"index", "karthik", "anand", *(f"family-{n}" for n in range(1, 15))}


def test_router_endpoints(monkeypatch):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool

    from app.dashboard import routes
    from app.db import Base
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(eng)
    maker = sessionmaker(bind=eng, expire_on_commit=False)
    with maker() as s:
        seed(s)
        _trade(s, "ACME", 50.0)
    monkeypatch.setattr(routes, "_session", maker)
    monkeypatch.setattr(routes, "_broker", lambda: Broker(fail=True))   # dashboard still renders
    app = FastAPI()
    app.include_router(routes.router)
    c = TestClient(app)
    for path in ("/", "/karthik", "/anand", "/family/1", "/family/14"):
        r = c.get(path)
        assert r.status_code == 200, path
    assert c.get("/family", follow_redirects=False).status_code == 307
    assert c.get("/family/99").status_code == 404 and c.get("/family/x").status_code == 404


def test_dark_mode_toggle_on_every_page():
    """Every page has the light/dark toggle, a dark colour set, and applies the saved theme before painting."""
    from app.dashboard import views
    assert ":root[data-theme=dark]" in views.LAYOUT and 'id="themeBtn"' in views.LAYOUT
    assert "prefers-color-scheme: dark" in views.LAYOUT and "localStorage" in views.LAYOUT
    assert views.LAYOUT.index("al-theme") < views.LAYOUT.index("<style>")   # no light flash on reload


def test_ticker_tape_shows_todays_change_with_green_and_red_arrows(full):
    """Moving tape like an exchange: price and today's change vs the previous close (portfolio, stocks, S&P 500)."""
    class DayBroker(Broker):
        def get_account(self):
            return SimpleNamespace(equity=101_000.0, cash=60_000.0, last_equity=100_000.0)       # +1.00% today

        def get_positions(self):
            return [SimpleNamespace(symbol="ACME", current_price=55.0, lastday_price=50.0),     # +10% today
                    SimpleNamespace(symbol="BETA", current_price=18.0, lastday_price=20.0)]     # -10% today
    full.add_all([EquitySnapshot(ts=NOW - timedelta(days=1), equity=100_000, cash=50_000, positions_value=50_000,
                                 spy_price=700.0)])                                               # yesterday's SPY
    full.commit()
    b = DayBroker()
    items = {t["sym"]: t for t in views.ticker_items(full, views.portfolio(full, b))}
    assert round(items["PORTFOLIO"]["pct"], 2) == 1.0
    assert round(items["ACME"]["pct"], 2) == 10.0 and round(items["BETA"]["pct"], 2) == -10.0
    assert items["S&P 500 (SPY)"]["pct"] == round((694 / 700 - 1) * 100, 2)   # latest 694 vs yesterday 700
    pages = [views.render_index(full, b, now=NOW), views.render_karthik(full, b, now=NOW),
             views.render_anand(full, b, now=NOW), views.render_family(full, 1, b, now=NOW)]
    for html in pages:
        assert 'class="ticker"' in html and "translateX(-50%)" in html and '>Today</span>' in html
        assert '<span class="up">▲ +10.00%' in html and '<span class="down">▼ -10.00%' in html
        assert "since bought" not in html and "since start</i>" not in html


def test_ticker_hidden_without_live_prices(full):
    """No broker (no previous close known): no misleading 0.00% tape for the stocks."""
    html = views.render_index(full, None, now=NOW)
    tape = html.split('class="ticker"')[1].split("</header>")[0] if 'class="ticker"' in html else ""
    assert "ACME" not in tape and "BETA" not in tape


def test_home_explains_purpose_with_limits_from_active_rules(full):
    """Home opens with the purpose (every trade from a news story) and shows limits read from the active rules."""
    html = views.render_index(full, None, now=NOW)
    assert "Every trade starts with a <span class=\"grad\">news story</span>." in html and "no real money at risk" in html
    rules = views.get_active_rules(full)
    assert f'At most {rules.max_position_pct:g}% of the money in one stock' in html      # 5 after Karthik's change
    assert f"within {rules.max_holding_trading_days} trading days" in html


def test_home_shows_stats_sparkline_and_news_feed(full):
    """Home: real counts, a portfolio sparkline, and the latest trades with their reason and news link."""
    html = views.render_index(full, None, now=NOW)
    assert 'class="spark"' in html and 'class="stats' in html and "Latest news we acted on" in html
    assert "https://example.com/news/acme-wins-contract-123456" in html and "Read the story" in html
    assert "Sold +6.00%" in html and "Sold -3.00%" in html and "Holding" in html


def test_home_feed_escapes_untrusted_reason(full):
    _trade(full, "EVIL", 5.0, reason="Big news " + EVIL + " and more facts here")
    html = views.render_index(full, None, now=NOW)
    assert EVIL not in html and "&lt;script&gt;" in html


def test_karthik_modern_sections_and_header_not_overridden(full):
    """Jump links to every section; trade cards keep reason + news link; no style re-uses the header's .bar class."""
    import re
    html = views.render_karthik(full, Broker(prices={"ACME": 55.0}), public=True, now=NOW)
    for anchor in ("holdings", "chart", "trades", "costs", "emails", "rules", "sources", "log"):
        assert f'href="#{anchor}"' in html and f'id="{anchor}"' in html
    assert html.count('class="tcard"') == 4 and "Why we bought" in html and "Read the news story" in html
    css = html.split("<style>")[1].split("</style>")[0]
    bar_rules = re.findall(r"(?<![\w-])\.bar\{([^}]*)\}", css)
    assert bar_rules and all("height:10px" not in r for r in bar_rules)          # header bar keeps its 64px height
