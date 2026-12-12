"""Ingest: run every ACTIVE source, clean + dedupe + filter, store NewsItems. A failing source is
logged and skipped; it never stops the others."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Mapping, Optional, Union

Tradable = Union[Mapping[str, str], set, None]  # {symbol: company name} (or a bare set in tests)

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import NewsItem, RunLog, Source
from app.news.fetchers import FETCHERS, FetchContext, RawStory
from app.news.sanitize import clean_text, headline_hash, looks_like_injection, normalize_url, symbol_is_mentioned
from app.rules import get_active_rules

DUP_HEADLINE_WINDOW = timedelta(days=3)
DEFAULT_STORE_MAX_AGE_H = 72  # per-source override: config["store_max_age_hours"]


@dataclass
class SourceResult:
    source: str
    fetched: int = 0
    new: int = 0
    duplicates: int = 0
    untradable: int = 0
    too_old: int = 0
    invalid: int = 0
    no_stock: int = 0
    error: Optional[str] = None


@dataclass
class IngestReport:
    results: list[SourceResult] = field(default_factory=list)

    def by_source(self) -> dict[str, SourceResult]:
        return {r.source: r for r in self.results}


def _as_utc(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _store(session: Session, src: Source, s: RawStory, res: SourceResult, tradable: Tradable,
           now: datetime) -> None:
    url = normalize_url(s.url)
    headline = clean_text(s.headline, 400)
    if not url or not headline:
        res.invalid += 1
        return
    published = _as_utc(s.published_at) or now
    max_age = float((src.config or {}).get("store_max_age_hours", DEFAULT_STORE_MAX_AGE_H))
    if now - published > timedelta(hours=max_age):
        res.too_old += 1
        return
    if session.scalar(select(NewsItem.id).where(NewsItem.url == url)) is not None:
        res.duplicates += 1
        return
    h = headline_hash(headline)
    lo, hi = published - DUP_HEADLINE_WINDOW, published + DUP_HEADLINE_WINDOW
    if session.get_bind().dialect.name == "sqlite":  # SQLite stores naive UTC
        lo, hi = lo.replace(tzinfo=None), hi.replace(tzinfo=None)
    if session.scalar(select(NewsItem.id).where(NewsItem.content_hash == h, NewsItem.published_at >= lo,
                                                NewsItem.published_at <= hi)) is not None:
        res.duplicates += 1
        return
    symbols = [x.upper() for x in s.symbols if x]
    summary = clean_text(s.summary)
    if symbols and tradable is not None:
        kept = [x for x in symbols if x in tradable]
        # Sources whose tags are unreliable (e.g. foreign filings tagged with look-alike tickers):
        # keep a symbol only if the story names that US company or shows the ticker explicitly.
        if kept and (src.config or {}).get("verify_symbols_by_name") and isinstance(tradable, Mapping):
            kept = [x for x in kept if symbol_is_mentioned(x, tradable[x], headline, summary)]
        if not kept:  # about stocks, but none tradable on Alpaca (OTC, foreign, crypto, look-alike...)
            res.untradable += 1
            return
        symbols = kept
    item = NewsItem(source_id=src.id, url=url, headline=headline, summary=summary, published_at=published,
                    symbols=symbols, raw={**s.raw, "tradable_checked": tradable is not None},
                    content_hash=h, no_stock=not symbols, suspicious=looks_like_injection(headline, summary))
    session.add(item)
    session.flush()
    res.new += 1
    res.no_stock += int(not symbols)


def ingest_all(session: Session, ctx: FetchContext, tradable: Tradable = None,
               only: Optional[list[str]] = None) -> IngestReport:
    now = ctx.now.astimezone(timezone.utc)
    rep = IngestReport()
    sources = session.scalars(select(Source).where(Source.active.is_(True)).order_by(Source.id)).all()
    for src in sources:
        if only and src.name not in only:
            continue
        res = SourceResult(src.name)
        rep.results.append(res)
        fetch = FETCHERS.get(src.fetcher or "")
        try:
            if fetch is None:
                raise ValueError(f"unknown fetcher {src.fetcher!r}")
            stories = fetch(src, ctx)
            res.fetched = len(stories)
            for s in stories:
                _store(session, src, s, res, tradable, now)
            src.last_status, src.last_error = "ok", None
        except Exception as e:  # noqa: BLE001 - one source failing must never stop the rest
            session.rollback()
            src = session.get(Source, src.id)
            res.error = f"{type(e).__name__}: {e}"[:1000]
            src.last_status, src.last_error = "error", res.error
        src.last_fetched_at, src.last_count = now, res.new
        session.add(RunLog(job=f"news.ingest:{src.name}", status="error" if res.error else "ok",
                           message=(res.error or "") + f" fetched={res.fetched} new={res.new} dup={res.duplicates} "
                                   f"untradable={res.untradable} old={res.too_old} no_stock={res.no_stock}"))
        session.commit()
    return rep


def recent_news(session: Session, now: Optional[datetime] = None, *, with_stock_only: bool = True) -> list[NewsItem]:
    """Stories young enough to be used for NEW trade ideas (rule: news_max_age_hours, default 18h)."""
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    hours = get_active_rules(session).news_max_age_hours
    cutoff = now - timedelta(hours=hours)
    if session.get_bind().dialect.name == "sqlite":
        cutoff = cutoff.replace(tzinfo=None)
    q = select(NewsItem).where(NewsItem.published_at >= cutoff).order_by(NewsItem.published_at.desc())
    if with_stock_only:
        q = q.where(NewsItem.no_stock.is_(False))
    return list(session.scalars(q))
