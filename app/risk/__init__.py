"""Risk guard: approves or rejects every proposed order against the active RuleSet (10% cap, cash floor,
long-only, no margin, holding limits, kill switch). Logs every decision to risk_decisions.

Public API: check_buy, check_sell, check_drawdown, must_sell_by, find_trims, find_banned_holdings.
"""
from app.risk.guard import (  # noqa: F401
    AssetInfo, BuyRequest, Decision, PortfolioState, Position, SellSuggestion,
    check_buy, check_drawdown, check_sell, find_banned_holdings, find_trims, must_sell_by,
)
