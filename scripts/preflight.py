"""Pre-flight safety check before going live. Places NO orders.
    .venv\\Scripts\\python scripts\\preflight.py [--as-live]
--as-live checks the risk guard as it will behave with TRADING_ENABLED=true / DRY_RUN=false."""
from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.analysis.engine import daily_budget  # noqa: E402
from app.analysis.llm import llm_configured, llm_spend_today  # noqa: E402
from app.broker.alpaca import AlpacaBroker  # noqa: E402
from app.config import assert_paper_only, get_settings  # noqa: E402
from app.db import SessionLocal  # noqa: E402
from app.execution.orders import build_portfolio_state  # noqa: E402
from app.risk.guard import AssetInfo, BuyRequest, check_buy  # noqa: E402
from app.rules import get_active_rules  # noqa: E402
from app.scheduler.runner import build_scheduler  # noqa: E402

IST, ET = ZoneInfo("Asia/Kolkata"), ZoneInfo("America/New_York")
ok = True


def check(name: str, cond: bool, detail: str = "") -> None:
    global ok
    ok &= bool(cond)
    print(f"[{'PASS' if cond else 'FAIL'}] {name}{(' - ' + detail) if detail else ''}")


def main() -> int:
    s = get_settings()
    assert_paper_only(s)
    check("Paper-only guard", "paper-api" in s.ALPACA_BASE_URL, s.ALPACA_BASE_URL)
    live = s.model_copy(update={"TRADING_ENABLED": True, "DRY_RUN": False}) if "--as-live" in sys.argv else s
    b = AlpacaBroker(s)
    a = b.get_account()
    check("Account is active and not blocked", a.status == "ACTIVE" and not getattr(a, "trading_blocked", False),
          f"{a.account_number if hasattr(a, 'account_number') else ''} {a.status}")
    check("Equity about $100,000", 95_000 <= a.equity <= 105_000, f"equity ${a.equity:,.2f}, cash ${a.cash:,.2f}")
    clk = b.get_clock()
    check("Alpaca clock reachable", True, f"market open now: {clk.is_open}; next open "
          f"{clk.next_open.astimezone(IST):%a %d %b %H:%M} IST")
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        r = get_active_rules(db)
        check("Rules loaded from DB", r.max_position_pct <= 10, f"v{r.version}: max {r.max_position_pct}%/stock, "
              f"target {r.target_position_pct}%, stop -{r.stop_loss_pct}%, pilot ends {r.pilot_end_date}")
        pf = build_portfolio_state(db, b)
        q = b.get_asset_quote("AAPL")
        asset = AssetInfo(symbol=q.symbol, price=q.price or 0.0, asset_class=q.asset_class, exchange=q.exchange,
                          tradable=q.tradable, status=q.status, avg_dollar_volume=q.avg_dollar_volume, sector=q.sector)
        test_now = datetime.now(ET).replace(hour=10, minute=0, second=0, microsecond=0)
        bad = check_buy(db, BuyRequest("AAPL", 8000, "", "preflight test without news link", None), asset, pf,
                        now=test_now, settings=live)
        check("Guard REJECTS a buy without a news link", not bad.approved, "; ".join(bad.reasons)[:120])
        big = check_buy(db, BuyRequest("AAPL", 50_000, "https://example.com/preflight",
                                       "Preflight test only: checks that size is capped at the per-stock limit.", None),
                        asset, pf, now=test_now, settings=live)
        check("Guard caps a $50k buy to <= 10% of equity", (not big.approved) or big.notional <= a.equity * 0.10 + 1,
              f"approved={big.approved} qty={big.qty} notional=${(big.notional or 0):,.0f}" +
              ("" if big.approved else " reasons: " + "; ".join(big.reasons)[:120]))
        check("AI key configured", llm_configured(s), f"provider {s.LLM_PROVIDER}: fast {s.LLM_MODEL_FAST}, deep {s.LLM_MODEL_DEEP}")
        print(f"       AI spend today ${llm_spend_today(db, now):.2f} of ${daily_budget(s, r):.2f}")
        db.rollback()
    sched = build_scheduler(startup_jobs=False)
    rows = []
    for j in sched.get_jobs():
        nxt = j.trigger.get_next_fire_time(None, datetime.now(ET))
        rows.append((nxt, j.id))
    rows.sort()
    print("\nScheduled jobs (next run):")
    print(f"  {'job':<16} {'IST':<22} ET")
    for nxt, jid in rows:
        print(f"  {jid:<16} {nxt.astimezone(IST):%a %d %b %H:%M:%S}   {nxt.astimezone(ET):%a %H:%M}")
    entries = next(n for n, j in rows if j == "entries")
    today_ist = datetime.now(IST).date()
    expected = datetime.now(ET).replace(hour=9, minute=45, second=0, microsecond=0)
    check("First buy run today is 9:45 ET (20:15 IST)", entries == expected or entries.astimezone(IST).date() != today_ist,
          f"{entries.astimezone(IST):%H:%M} IST")
    print("\nALL CHECKS PASSED" if ok else "\nSOME CHECKS FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
