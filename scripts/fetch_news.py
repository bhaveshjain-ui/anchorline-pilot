"""Run one real news fetch from all active sources and print a summary + the 10 newest stories."""
from __future__ import annotations

import sys
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx  # noqa: E402
from sqlalchemy import select  # noqa: E402

from app.broker.alpaca import AlpacaBroker, BrokerError  # noqa: E402
from app.config import assert_paper_only, get_settings  # noqa: E402
from app.db import SessionLocal  # noqa: E402
from app.models import NewsItem, Source  # noqa: E402
from app.news.economic import events_between  # noqa: E402
from app.news.fetchers import FetchContext, SecThrottle  # noqa: E402
from app.news.ingest import ingest_all, recent_news  # noqa: E402

IST = ZoneInfo("Asia/Kolkata")


def main() -> int:
    assert_paper_only()
    s = get_settings()
    now = datetime.now(timezone.utc)
    try:
        tradable = AlpacaBroker(s).get_tradable_assets()
        print(f"Alpaca tradable US stocks: {len(tradable):,}")
    except BrokerError as e:
        print(f"WARNING: tradable list unavailable ({e}); symbols not filtered")
        tradable = None
    with httpx.Client(timeout=15.0, follow_redirects=True) as http, SessionLocal() as session:
        ctx = FetchContext(http=http, settings=s, now=now, sec_throttle=SecThrottle())
        rep = ingest_all(session, ctx, tradable)
        print("\nSource                    fetched  new  dup  untradable  old  no_stock  status")
        for r in rep.results:
            print(f"{r.source:<25} {r.fetched:>7} {r.new:>4} {r.duplicates:>4} {r.untradable:>11} {r.too_old:>4}"
                  f" {r.no_stock:>9}  {'ERROR: ' + r.error[:90] if r.error else 'ok'}")
        fresh = recent_news(session, now)
        print(f"\nStories with a tradable stock, published in the last 18h: {len(fresh)}")
        names = {x.id: x.name for x in session.scalars(select(Source))}
        # 10 newest, at most 3 per source so every working source shows up
        picked, per = [], {}
        for n in fresh:
            if per.get(n.source_id, 0) < 3:
                picked.append(n); per[n.source_id] = per.get(n.source_id, 0) + 1
            if len(picked) == 10:
                break
        print("\n| Source | Stock | Headline | Time (IST) | Link |\n|---|---|---|---|---|")
        for n in picked:
            pub = n.published_at.replace(tzinfo=timezone.utc) if n.published_at.tzinfo is None else n.published_at
            print(f"| {names[n.source_id]} | {', '.join(n.symbols[:3])} | {n.headline[:90].replace('|', '/')} | "
                  f"{pub.astimezone(IST):%d %b %H:%M} | {n.url} |")
        print(f"\nTotal stored stories: {session.query(NewsItem).count()}"
              f"  (suspicious flagged: {session.query(NewsItem).filter(NewsItem.suspicious.is_(True)).count()})")
        print("\nBackground economic calendar 14-18 Dec 2026 (never a trade reason on its own):")
        for e in events_between(session, date(2026, 12, 8), date(2026, 12, 18)):
            print(f"  {e.event_date:%a %d %b} {e.time_et} ET  [{e.importance}] {e.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
