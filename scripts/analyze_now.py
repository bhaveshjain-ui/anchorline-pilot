"""Fetch fresh news, run the AI on it (no orders are placed), and print the top 5 ideas."""
from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx  # noqa: E402
from sqlalchemy import func, select  # noqa: E402

from app.analysis.engine import run_analysis  # noqa: E402
from app.analysis.llm import llm_spend_today, make_llm  # noqa: E402
from app.broker.alpaca import AlpacaBroker  # noqa: E402
from app.config import assert_paper_only, get_settings  # noqa: E402
from app.db import SessionLocal  # noqa: E402
from app.models import CostLedger, Signal  # noqa: E402
from app.news.fetchers import FetchContext, SecThrottle  # noqa: E402
from app.news.ingest import ingest_all  # noqa: E402


def main() -> int:
    assert_paper_only()
    s = get_settings()
    now = datetime.now(timezone.utc)
    broker = AlpacaBroker(s)
    with httpx.Client(timeout=15.0, follow_redirects=True) as http, SessionLocal() as session:
        rep = ingest_all(session, FetchContext(http=http, settings=s, now=now, sec_throttle=SecThrottle()),
                         broker.get_tradable_assets())
        print("ingest:", {r.source: (r.new, r.error[:40] if r.error else "ok") for r in rep.results})
        a = run_analysis(session, make_llm(s), broker, now=now)
        print(f"analysis: considered={a.considered} filtered_out={a.filtered_out} decided={a.decided} buy_ideas={a.buys}")
        print(f"LLM cost today: ${llm_spend_today(session, now):.4f} "
              f"({session.scalar(select(func.count()).select_from(CostLedger))} calls logged)")
        top = session.scalars(select(Signal).where(Signal.final_score.is_not(None))
                              .order_by(Signal.final_score.desc()).limit(5)).all()
        print("\n| Stock | Score | Decision | Reason (short) | News link |\n|---|---|---|---|---|")
        for g in top:
            short = (g.thesis or "").replace("|", "/").replace("\n", " ")[:160]
            print(f"| {g.symbol} | {g.final_score:.2f} | {'BUY' if g.direction == 'long' else 'skip'} | {short}… | {g.news_item.url} |")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
