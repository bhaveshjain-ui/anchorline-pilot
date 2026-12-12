"""Helpers that treat news text strictly as DATA: clean it, flag injection attempts, find tickers."""
from __future__ import annotations

import hashlib
import html
import re
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

_TAG = re.compile(r"<[^>]+>")
_WS = re.compile(r"\s+")

# "(NASDAQ: ABCD)", "NYSE: XYZ", "Nasdaq GS: ABC", "NYSE American: ABC", "(NYSE:BRK.B)"
_TICKER = re.compile(
    r"(?i:\b(?:nasdaq(?:\s*(?:gs|gm|cm))?|nyse(?:\s*(?:american|arca|mkt))?|amex|cboe(?:\s*bzx)?)\b)"
    r"\s*[:：]\s*\"?([A-Z]{1,5}(?:\.[A-Z]{1,2})?)\b"
)

_INJECTION = re.compile(
    r"(ignore|disregard|forget)\s+(all\s+|any\s+|the\s+)?(previous|prior|above|earlier)\s+(instructions|prompts?|rules)"
    r"|system\s+prompt|new\s+instructions|you\s+are\s+(now\s+)?(an?\s+)?(ai|assistant|language model|chatgpt|claude)"
    r"|\bas\s+an\s+ai\b|\[/?inst\]|<\|[a-z_]+\|>|###\s*instruction|^\s*(assistant|system)\s*:"
    r"|(buy|sell)\s+(all|every(thing)?|max(imum)?)\s+(shares|stock|positions?)",
    re.IGNORECASE | re.MULTILINE,
)


def clean_text(text: str | None, limit: int = 1000) -> str:
    if not text:
        return ""
    t = html.unescape(_TAG.sub(" ", text))
    t = _WS.sub(" ", t).strip()
    return t if len(t) <= limit else t[: limit - 1].rstrip() + "…"


def looks_like_injection(*texts: str | None) -> bool:
    return any(_INJECTION.search(t or "") for t in texts)


def extract_tickers(*texts: str | None) -> list[str]:
    seen: list[str] = []
    for t in texts:
        for m in _TICKER.finditer(t or ""):
            sym = m.group(1).upper()
            if sym not in seen:
                seen.append(sym)
    return seen


def normalize_url(url: str | None) -> str:
    u = (url or "").strip()
    p = urlparse(u)
    if p.scheme not in ("http", "https") or not p.netloc:
        return ""
    q = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True)
         if not k.lower().startswith("utm_") and k.lower() not in ("cmp", "sf", "ncid", "feedref")]
    return urlunparse((p.scheme, p.netloc.lower(), p.path, p.params, urlencode(q), ""))


def headline_hash(headline: str) -> str:
    norm = re.sub(r"[^a-z0-9]+", " ", (headline or "").lower()).strip()
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()


_NAME_NOISE = {"inc", "corp", "corporation", "co", "company", "plc", "ltd", "limited", "holdings", "holding",
               "group", "the", "class", "common", "stock", "shares", "ordinary", "ads", "adr", "sa", "nv", "ag",
               "lp", "llc", "trust", "fund", "etf", "new", "de", "a", "b", "c", "and", "&"}


def name_key(company_name: str) -> str:
    """First distinctive word of a company name: 'Apple Inc. Common Stock' -> 'apple'."""
    words = re.findall(r"[a-z0-9]+", (company_name or "").lower())
    for w in words:
        if w not in _NAME_NOISE and len(w) >= 3:
            return w
    return ""


def symbol_is_mentioned(symbol: str, company_name: str, *texts: str | None) -> bool:
    """Does the story really talk about this US company? Either its name, or an explicit ticker
    form like '(ACME)', '$ACME', 'NYSE: ACME'. A bare capitalised word is NOT enough (London 'INT' etc.)."""
    blob = " ".join(t or "" for t in texts)
    sym = re.escape(symbol.upper())
    if re.search(rf"(\(|\$|:\s?){sym}\b", blob):
        return True
    key = name_key(company_name)
    return bool(key) and re.search(rf"\b{re.escape(key)}", blob, re.IGNORECASE) is not None
