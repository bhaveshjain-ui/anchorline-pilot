"""Analysis: news -> Signals. Cheap model filters, strong model decides BUY/SKIP with a checkable reason,
score = confidence x source trust x freshness. Every LLM call's tokens and USD go to cost_ledger.
"""
