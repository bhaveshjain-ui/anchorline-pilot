"""Learning: after a trade closes, judge it against SPY over the same period and adjust source trust."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import EquitySnapshot, LearningLog, RunLog, Source, Trade
from app.rules import get_active_rules

SPY_WINDOW = timedelta(minutes=45)


def _aware(dt: Optional[datetime]) -> Optional[datetime]:
    return None if dt is None else (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc))


def spy_near(session: Session, ts: Optional[datetime]) -> Optional[float]:
    ts = _aware(ts)
    if ts is None:
        return None
    lo, hi = ts - SPY_WINDOW, ts + SPY_WINDOW
    if session.get_bind().dialect.name == "sqlite":
        lo, hi = lo.replace(tzinfo=None), hi.replace(tzinfo=None)
    rows = session.scalars(select(EquitySnapshot).where(EquitySnapshot.ts >= lo, EquitySnapshot.ts <= hi,
                                                        EquitySnapshot.spy_price.is_not(None))).all()
    if not rows:
        return None
    best = min(rows, key=lambda r: abs((_aware(r.ts) - ts).total_seconds()))
    return float(best.spy_price)


def learn_from_closed_trades(session: Session) -> list[LearningLog]:
    rules = get_active_rules(session)
    learned = set(session.scalars(select(LearningLog.trade_id).where(LearningLog.trade_id.is_not(None))))
    out: list[LearningLog] = []
    for t in session.scalars(select(Trade).where(Trade.status == "closed", Trade.source_id.is_not(None))).all():
        if t.id in learned or t.realized_pnl_pct is None:
            continue
        src = session.get(Source, t.source_id)
        s0, s1 = spy_near(session, t.entry_time), spy_near(session, t.exit_time)
        spy_ret = (s1 / s0 - 1) * 100 if s0 and s1 else 0.0
        spy_note = f"SPY {spy_ret:+.2f}%" if s0 and s1 else "SPY n/a, compared with 0%"
        excess = float(t.realized_pnl_pct) - spy_ret
        old = src.trust_score
        if excess > rules.outcome_band_pct:
            outcome, new = "win", min(rules.trust_max, old + rules.trust_step)
            src.wins += 1
        elif excess < -rules.outcome_band_pct:
            outcome, new = "loss", max(rules.trust_min, old - rules.trust_step)
            src.losses += 1
        else:
            outcome, new = "neutral", old
            src.neutrals += 1
        src.trust_score = round(new, 4)
        note = (f"{src.name} trust {old:.2f} → {new:.2f} after a {outcome} on {t.symbol} "
                f"({float(t.realized_pnl_pct):+.2f}% vs {spy_note}, excess {excess:+.2f}%)")
        entry = LearningLog(source_id=src.id, trade_id=t.id, old_trust=old, new_trust=new, explanation=note)
        session.add(entry)
        out.append(entry)
        session.commit()
    if out:
        session.add(RunLog(job="learning.trust", status="ok", message=" | ".join(e.explanation for e in out)[:4000]))
        session.commit()
    return out
