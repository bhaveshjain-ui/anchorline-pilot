"""Order approvals: the ONLY thing the broker accepts as permission to submit an order.

An approval is bound in the DB to one approved RiskDecision and one client_order_id. The broker
re-checks the DB row before every submission, so an order cannot be sent without a matching,
approved risk decision, and one decision can never authorise two different orders.
"""
from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.orm import Session

from app.models import RiskDecision
from app.risk.guard import Decision

BUY_KINDS = {"buy"}
SELL_KINDS = {"sell", "trim", "banned_exit", "deadline_exit", "stop_exit", "target_exit"}


class UnapprovedOrder(PermissionError):
    pass


@dataclass(frozen=True)
class OrderApproval:
    decision_id: int
    side: str  # buy|sell
    symbol: str
    qty: float
    client_order_id: str


def bind_approval(session: Session, decision: Decision, client_order_id: str) -> OrderApproval:
    if not decision.approved or decision.decision_id is None:
        raise UnapprovedOrder("Decision was not approved by the risk guard")
    row = session.get(RiskDecision, decision.decision_id)
    if row is None or not row.approved:
        raise UnapprovedOrder(f"RiskDecision {decision.decision_id} missing or not approved")
    if row.client_order_id not in (None, client_order_id):
        raise UnapprovedOrder(f"RiskDecision {row.id} already bound to order {row.client_order_id}")
    row.client_order_id = client_order_id
    session.commit()
    side = "buy" if row.kind in BUY_KINDS else "sell"
    return OrderApproval(row.id, side, row.symbol, float(row.approved_qty), client_order_id)


def verify_approval(session: Session, a: OrderApproval) -> None:
    if not isinstance(a, OrderApproval):
        raise UnapprovedOrder("Orders need an OrderApproval from app.risk")
    row = session.get(RiskDecision, a.decision_id)
    if row is None or not row.approved:
        raise UnapprovedOrder(f"No approved RiskDecision {a.decision_id}")
    if row.client_order_id != a.client_order_id:
        raise UnapprovedOrder("client_order_id does not match the approved decision")
    if (row.symbol or "").upper() != a.symbol.upper():
        raise UnapprovedOrder("Symbol does not match the approved decision")
    expected_side = "buy" if row.kind in BUY_KINDS else "sell" if row.kind in SELL_KINDS else None
    if expected_side != a.side:
        raise UnapprovedOrder(f"Side {a.side} does not match decision kind {row.kind}")
    if a.qty <= 0 or a.qty > float(row.approved_qty or 0) + 1e-9:
        raise UnapprovedOrder(f"Quantity {a.qty} exceeds approved {row.approved_qty}")
