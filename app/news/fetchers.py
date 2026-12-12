"""Fetchers, one per source *type*. Which sources exist, their URLs/feeds and trust live in the DB
(sources.fetcher + sources.config), so adding/switching off a source needs no code change.

Every fetcher returns RawStory objects. Text is untrusted data; it is never interpreted.
"""
from __future__ import annotations

import calendar
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional

import feedparser
import httpx

from app.config import Settings
from app.models import Source
from app.news.sanitize import clean_text, extract_tickers
from app.retry import call_with_retries

BROWSER_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36"
SEC_TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"


@dataclass
class RawStory:
    url: str
    headline: str
    summary: str
    published_at: Optional[datetime]
    symbols: list[str]
    raw: dict[str, Any] = field(default_factory=dict)


class SecThrottle:
    """SEC fair-access limit is 10 requests/second; we stay at <= 4/s."""

    def __init__(self, min_interval: float = 0.25, sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.monotonic):
        self.min_interval, self._sleep, self._clock, self._last = min_interval, sleep, clock, float("-inf")

    def wait(self) -> None:
        gap = self._clock() - self._last
        if gap < self.min_interval:
            self._sleep(self.min_interval - gap)
        self._last = self._clock()


@dataclass
class FetchContext:
    http: httpx.Client
    settings: Settings
    now: datetime
    sleep: Callable[[float], None] = time.sleep
    sec_throttle: Optional[SecThrottle] = None
    _cik_map: Optional[dict[int, list[str]]] = None

    def get(self, url: str, *, headers: dict | None = None, params: dict | None = None, what: str = "") -> httpx.Response:
        def go():
            r = self.http.get(url, headers=headers, params=params)
            r.raise_for_status()
            return r
        return call_with_retries(go, what=what or f"GET {url}", attempts=2, base_delay=1.0, sleep=self.sleep)

    def sec_get(self, url: str) -> httpx.Response:
        if self.sec_throttle:
            self.sec_throttle.wait()
        return self.get(url, headers={"User-Agent": self.settings.SEC_USER_AGENT, "Accept-Encoding": "gzip"},
                        what=f"SEC {url}")

    def cik_to_tickers(self, cik: int) -> list[str]:
        if self._cik_map is None:
            data = self.sec_get(SEC_TICKERS_URL).json()
            m: dict[int, list[str]] = {}
            for v in data.values():
                m.setdefault(int(v["cik_str"]), []).append(str(v["ticker"]).upper().replace("-", "."))
            self._cik_map = m
        return self._cik_map.get(int(cik), [])


def _ts(struct) -> Optional[datetime]:
    return datetime.fromtimestamp(calendar.timegm(struct), tz=timezone.utc) if struct else None


def _iso(s: Optional[str]) -> Optional[datetime]:
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(timezone.utc)
    except ValueError:
        return None


# ---------------------------------------------------------------- Alpaca (Benzinga) news
def fetch_alpaca_news(source: Source, ctx: FetchContext) -> list[RawStory]:
    cfg = source.config or {}
    url = source.url or "https://data.alpaca.markets/v1beta1/news"
    headers = {"APCA-API-KEY-ID": ctx.settings.ALPACA_API_KEY, "APCA-API-SECRET-KEY": ctx.settings.ALPACA_SECRET_KEY}
    start = ctx.now - timedelta(hours=float(cfg.get("lookback_hours", 24)))
    params = {"limit": int(cfg.get("limit", 50)), "sort": "desc", "include_content": "false",
              "start": start.strftime("%Y-%m-%dT%H:%M:%SZ")}
    out: list[RawStory] = []
    for _ in range(int(cfg.get("max_pages", 2))):
        data = ctx.get(url, headers=headers, params=params, what="alpaca news").json()
        for n in data.get("news", []):
            out.append(RawStory(
                url=n.get("url") or "", headline=clean_text(n.get("headline"), 400),
                summary=clean_text(n.get("summary")), published_at=_iso(n.get("created_at")),
                symbols=[str(s).upper() for s in n.get("symbols") or []],
                raw={"id": n.get("id"), "author": n.get("author"), "origin": n.get("source"),
                     "updated_at": n.get("updated_at")}))
        token = data.get("next_page_token")
        if not token:
            break
        params["page_token"] = token
    return out


# ---------------------------------------------------------------- SEC EDGAR 8-K
_SEC_TITLE = re.compile(r"^(?P<form>[\w\-/]+)\s+-\s+(?P<company>.+?)\s+\((?P<cik>\d{10})\)\s+\((?P<role>[^)]+)\)")
_SEC_ITEM = re.compile(r"Item\s+(\d+\.\d+):\s*([^<\n]+)")


def fetch_sec_8k(source: Source, ctx: FetchContext) -> list[RawStory]:
    cfg = source.config or {}
    forms = set(cfg.get("forms", ["8-K", "8-K/A"]))
    url = source.url or ("https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&type=8-K&company=&dateb="
                         "&owner=include&start=0&count=100&output=atom")
    feed = feedparser.parse(ctx.sec_get(url).content)
    out: list[RawStory] = []
    seen: set[str] = set()
    for e in feed.entries:
        m = _SEC_TITLE.match(e.get("title", ""))
        link = e.get("link", "")
        if not m or m["form"] not in forms or link in seen:
            continue
        seen.add(link)
        summary_html = e.get("summary", "")
        items = [f"Item {n}: {clean_text(t, 120)}" for n, t in _SEC_ITEM.findall(summary_html)]
        company = clean_text(m["company"], 200)
        headline = f"{company} filed {m['form']}" + (f": {'; '.join(items)}" if items else "")
        tickers = ctx.cik_to_tickers(int(m["cik"]))
        out.append(RawStory(url=link, headline=clean_text(headline, 400), summary=clean_text(summary_html),
                            published_at=_ts(e.get("updated_parsed") or e.get("published_parsed")),
                            symbols=tickers, raw={"cik": m["cik"], "form": m["form"], "company": company,
                                                  "items": items, "role": m["role"]}))
    return out


# ---------------------------------------------------------------- press-release RSS (GlobeNewswire, PRN, BW...)
def fetch_rss(source: Source, ctx: FetchContext) -> list[RawStory]:
    cfg = source.config or {}
    feeds = cfg.get("feeds") or ([source.url] if source.url else [])
    ua = BROWSER_UA if cfg.get("user_agent", "browser") == "browser" else ctx.settings.SEC_USER_AGENT
    out: list[RawStory] = []
    errors: list[str] = []
    for f in feeds:
        try:
            resp = ctx.get(f, headers={"User-Agent": ua, "Accept": "application/rss+xml,application/xml,text/xml"},
                           what=f"{source.name} RSS")
        except Exception as e:  # noqa: BLE001 - one bad feed must not hide the others
            errors.append(f"{f}: {e}")
            continue
        feed = feedparser.parse(resp.content)
        for e in feed.entries:
            title = clean_text(e.get("title"), 400)
            summary = clean_text(e.get("summary") or e.get("description"))
            tags = " ".join(t.get("term", "") for t in e.get("tags", []) or [])
            out.append(RawStory(url=e.get("link", ""), headline=title, summary=summary,
                                published_at=_ts(e.get("published_parsed") or e.get("updated_parsed")),
                                symbols=extract_tickers(title, e.get("summary") or "", tags),
                                raw={"feed": f, "tags": tags[:500]}))
    if errors and not out:
        raise RuntimeError("; ".join(errors))
    return out


FETCHERS: dict[str, Callable[[Source, FetchContext], list[RawStory]]] = {
    "alpaca_news": fetch_alpaca_news,
    "sec_8k": fetch_sec_8k,
    "rss": fetch_rss,
}
