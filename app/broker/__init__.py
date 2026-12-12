"""Broker adapter: the ONLY wrapper around alpaca-py (paper endpoint only). Account, positions, quotes,
clock/calendar, order submit (approval-gated) / cancel / status. Sizes from actual cash, never buying_power.
Only app/execution may call AlpacaBroker.submit_order.
"""
