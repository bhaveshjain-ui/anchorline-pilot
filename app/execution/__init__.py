"""Execution: the ONLY place orders are submitted, and only after risk-guard approval (bound OrderApproval).
Idempotent client_order_ids (AL-T<trade>-<B|S>-D<decision>), fill tracking, reconciliation with Alpaca.
"""
