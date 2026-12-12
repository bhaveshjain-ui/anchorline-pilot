"""Industry lookup from SEC EDGAR (ticker -> CIK -> SIC description). Best effort; None if unavailable."""
from __future__ import annotations

import logging
from typing import Optional

import httpx

from app.config import get_settings
from app.retry import call_with_retries

log = logging.getLogger(__name__)

TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik:010d}.json"


class SecSectorLookup:
    def __init__(self, client: Optional[httpx.Client] = None, sleep=None):
        ua = get_settings().SEC_USER_AGENT
        self._client = client or httpx.Client(timeout=10.0, headers={"User-Agent": ua, "Accept-Encoding": "gzip"})
        self._sleep = sleep
        self._ciks: Optional[dict[str, int]] = None
        self._cache: dict[str, Optional[str]] = {}

    def _get_json(self, url: str) -> dict:
        kw = {"sleep": self._sleep} if self._sleep else {}
        def go():
            r = self._client.get(url)
            r.raise_for_status()
            return r.json()
        return call_with_retries(go, what=f"SEC GET {url}", attempts=3, **kw)

    def __call__(self, symbol: str) -> Optional[str]:
        sym = symbol.upper()
        if sym in self._cache:
            return self._cache[sym]
        sector: Optional[str] = None
        try:
            if self._ciks is None:
                data = self._get_json(TICKERS_URL)
                self._ciks = {v["ticker"].upper(): int(v["cik_str"]) for v in data.values()}
            cik = self._ciks.get(sym) or self._ciks.get(sym.replace(".", "-"))
            if cik:
                sector = self._get_json(SUBMISSIONS_URL.format(cik=cik)).get("sicDescription") or None
        except Exception as e:  # noqa: BLE001 - sector is optional
            log.warning("sector lookup for %s failed: %s", sym, e)
            return None  # don't cache failures
        self._cache[sym] = sector
        return sector
