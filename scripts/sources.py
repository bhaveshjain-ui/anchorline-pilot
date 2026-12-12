"""Manage news sources without code changes.

  python scripts/sources.py list
  python scripts/sources.py trust "PR Newswire" 0.5
  python scripts/sources.py disable GlobeNewswire        |  enable GlobeNewswire
  python scripts/sources.py add-rss "Accesswire" https://www.accesswire.com/rss/latest.rss 0.5
  python scripts/sources.py set-feeds "Business Wire" URL1 URL2 ...
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select  # noqa: E402

from app.db import SessionLocal  # noqa: E402
from app.models import RunLog, Source  # noqa: E402
from app.news.fetchers import FETCHERS  # noqa: E402


def _get(s, name: str) -> Source:
    src = s.scalar(select(Source).where(Source.name == name))
    if src is None:
        sys.exit(f"No source named {name!r}. Use 'list'.")
    return src


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    t = sub.add_parser("trust"); t.add_argument("name"); t.add_argument("value", type=float)
    for c in ("enable", "disable"):
        sub.add_parser(c).add_argument("name")
    a = sub.add_parser("add-rss"); a.add_argument("name"); a.add_argument("url"); a.add_argument("trust", type=float)
    f = sub.add_parser("set-feeds"); f.add_argument("name"); f.add_argument("feeds", nargs="+")
    args = ap.parse_args(argv)

    with SessionLocal() as s:
        if args.cmd == "list":
            for src in s.scalars(select(Source).order_by(Source.id)):
                print(f"{src.id:>2} {'ON ' if src.active else 'off'} trust={src.trust_score:.2f} "
                      f"(start {src.initial_trust:.2f}) W/L/N={src.wins}/{src.losses}/{src.neutrals} "
                      f"fetcher={src.fetcher} last={src.last_status} n={src.last_count}  {src.name}")
            return 0
        if args.cmd == "add-rss":
            if not 0 <= args.trust <= 1:
                sys.exit("trust must be between 0 and 1")
            s.add(Source(name=args.name, type="press_wire", url=args.url, initial_trust=args.trust,
                         trust_score=args.trust, active=True, fetcher="rss", config={"feeds": [args.url]}))
            msg = f"added RSS source {args.name} trust={args.trust}"
        else:
            src = _get(s, args.name)
            if args.cmd == "trust":
                if not 0 <= args.value <= 1:
                    sys.exit("trust must be between 0 and 1")
                msg = f"{src.name}: trust {src.trust_score:.2f} -> {args.value:.2f} (manual)"
                src.trust_score = args.value
            elif args.cmd in ("enable", "disable"):
                if args.cmd == "enable" and src.fetcher not in FETCHERS:
                    sys.exit(f"{src.name} has no valid fetcher ({src.fetcher!r})")
                src.active = args.cmd == "enable"
                msg = f"{src.name}: {'enabled' if src.active else 'disabled'}"
            else:
                src.config = {**(src.config or {}), "feeds": args.feeds}
                msg = f"{src.name}: feeds set to {args.feeds}"
        s.add(RunLog(job="news.sources_admin", status="ok", message=msg))
        s.commit()
        print(msg)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
