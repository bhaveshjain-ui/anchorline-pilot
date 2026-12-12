"""Validated access to the ACTIVE RuleSet. All code reads rules through get_active_rules()."""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import RuleSet


class Rules(BaseModel):
    model_config = ConfigDict(extra="allow")  # emailed changes may add new keys

    max_position_pct: float = Field(gt=0, le=10)  # brief: never above 10%
    target_position_pct: float = Field(gt=0)
    trim_threshold_pct: float = Field(gt=0)
    cash_floor_pct: float = Field(ge=0, le=100)
    max_holding_trading_days: int = Field(ge=1, le=3)  # brief: sold within 3 trading days
    max_concurrent_positions: int = Field(ge=0)
    max_new_entries_per_day: int = Field(ge=0)
    min_score: float = Field(ge=0, le=1)
    min_score_floor: float = Field(ge=0, le=1)
    stop_loss_pct: float = Field(gt=0)
    take_profit_min_pct: float = Field(gt=0)
    trailing_activate_pct: float = Field(gt=0)
    max_drawdown_kill_pct: float = Field(gt=0)
    min_price: float = Field(ge=0)
    min_avg_dollar_volume: float = Field(ge=0)
    no_entries_after_et: str
    final_close_et: str
    banned_symbols: list[str] = []
    banned_sectors: list[str] = []
    report_time_ist: str
    allow_short: bool = False
    allow_margin: bool = False
    pilot_end_date: str
    min_completed_trades_target: int = Field(ge=0)

    version: int = 0


class NoActiveRuleSet(RuntimeError):
    pass


def get_active_rules(session: Session) -> Rules:
    rs = session.scalars(
        select(RuleSet).where(RuleSet.active.is_(True)).order_by(RuleSet.version.desc())
    ).first()
    if rs is None:
        raise NoActiveRuleSet("No active RuleSet in DB; run scripts/init_db.py")
    rules = Rules.model_validate({**rs.rules, "version": rs.version})
    if rules.allow_short or rules.allow_margin:
        raise ValueError("RuleSet may never allow shorting or margin")
    return rules
