"""Copy ALL data from the local SQLite database into Postgres (Neon), then verify nothing was lost.

    .venv\\Scripts\\python scripts\\migrate_to_postgres.py            # copy (target must be empty)
    .venv\\Scripts\\python scripts\\migrate_to_postgres.py --replace  # empty the target tables first, then copy
    .venv\\Scripts\\python scripts\\migrate_to_postgres.py --verify   # only compare the two databases

Source: sqlite:///./anchorline.db (or --source URL). Target: NEON_DATABASE_URL from .env (or --target URL).
The target schema must exist (alembic upgrade head). Never prints connection strings."""
from __future__ import annotations

import argparse
import re
import sys
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sqlalchemy import create_engine, func, select, text  # noqa: E402
from sqlalchemy.engine import Engine  # noqa: E402

from app import models  # noqa: E402,F401  (registers all tables)
from app.db import Base, normalise_url  # noqa: E402

BATCH = 500
# totals that must match exactly, per table (besides row counts and max id)
CHECK_SUMS = {"trades": ["qty", "realized_pnl"], "orders": ["filled_qty"], "cost_ledger": ["usd"],
              "equity_snapshots": ["equity"], "families": ["ownership_pct"], "sources": ["trust_score"]}


def env_value(key: str) -> str:
    m = re.search(rf"(?m)^{key}=(.+)$", (ROOT / ".env").read_text(encoding="utf-8"))
    return m.group(1).strip() if m else ""


def engine(url: str) -> Engine:
    url = normalise_url(url)
    kw = {"connect_args": {"connect_timeout": 30}} if url.startswith("postgresql") else {}
    return create_engine(url, future=True, **kw)


def tables():
    return [t for t in Base.metadata.sorted_tables]   # parents before children (foreign keys)


def summary(eng: Engine) -> dict:
    out = {}
    with eng.connect() as c:
        for t in tables():
            row = {"rows": c.execute(select(func.count()).select_from(t)).scalar() or 0}
            if "id" in t.c:
                row["max_id"] = c.execute(select(func.max(t.c.id))).scalar()
            for col in CHECK_SUMS.get(t.name, []):
                if col in t.c:
                    v = c.execute(select(func.coalesce(func.sum(t.c[col]), 0))).scalar()
                    row[f"sum_{col}"] = round(float(Decimal(str(v))), 4)
            out[t.name] = row
    return out


def copy(src: Engine, dst: Engine, replace: bool) -> None:
    with dst.begin() as d:
        if replace:
            names = ", ".join(f'"{t.name}"' for t in reversed(tables()))
            d.execute(text(f"TRUNCATE {names} RESTART IDENTITY CASCADE"))
        else:
            busy = [t.name for t in tables() if d.execute(select(func.count()).select_from(t)).scalar()]
            if busy:
                raise SystemExit(f"Target is not empty ({', '.join(busy)}); use --replace to overwrite it.")
        with src.connect() as s:
            for t in tables():
                rows = [dict(r._mapping) for r in s.execute(select(t))]
                for i in range(0, len(rows), BATCH):
                    d.execute(t.insert(), rows[i:i + BATCH])
                print(f"  copied {t.name:<20} {len(rows):>6} rows", flush=True)
        # move each id counter past the copied ids, so new rows never collide
        for t in tables():
            if "id" in t.c:
                d.execute(text(f"SELECT setval(pg_get_serial_sequence('\"{t.name}\"', 'id'), "
                               f"COALESCE((SELECT MAX(id) FROM \"{t.name}\"), 0) + 1, false)"))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", default="sqlite:///./anchorline.db")
    ap.add_argument("--target", default="")
    ap.add_argument("--replace", action="store_true")
    ap.add_argument("--verify", action="store_true")
    a = ap.parse_args()
    target = a.target or env_value("NEON_DATABASE_URL")
    if not target.startswith(("postgres://", "postgresql")):
        print("NEON_DATABASE_URL is missing in .env"); return 2
    src, dst = engine(a.source), engine(target)
    if not a.verify:
        print("Copying local database -> Neon ...")
        copy(src, dst, a.replace)
    s1, s2 = summary(src), summary(dst)
    bad = [n for n in s1 if s1[n] != s2.get(n)]
    print("\nVerification (local vs Neon):")
    for n in s1:
        mark = "OK " if s1[n] == s2.get(n) else "DIFF"
        print(f"  [{mark}] {n:<20} {s1[n]}" + ("" if mark == "OK " else f"  vs  {s2.get(n)}"))
    print("\nALL DATA MATCHES" if not bad else f"\nMISMATCH in: {', '.join(bad)}")
    return 0 if not bad else 1


if __name__ == "__main__":
    raise SystemExit(main())
