"""News ingestion: fetchers for Alpaca/Benzinga news, SEC EDGAR 8-K, press wires (RSS); normalise, dedupe
(url / headline hash), keep only Alpaca-tradable stocks (or mark no_stock), store NewsItem rows.
Sources (URL, feeds, trust, on/off) are DB rows: manage them with scripts/sources.py.
All text is untrusted data: cleaned, injection attempts flagged (NewsItem.suspicious), never obeyed.
"""
