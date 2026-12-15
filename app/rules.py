"""Validated access to the ACTIVE RuleSet. All code reads rules through get_active_rules()."""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, model_validator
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

    # Added in step 2 (risk guard). Defaults apply when an older RuleSet lacks them.
    min_order_usd: float = Field(default=500, ge=0)
    min_reason_chars: int = Field(default=40, ge=1)
    starting_equity: float = Field(default=100000, gt=0)
    last_day_no_entries_after_et: str = "12:00"  # on pilot_end_date, buys allowed only before this ET time
    allowed_exchanges: list[str] = ["NYSE", "NASDAQ", "ARCA", "AMEX", "BATS"]
    allowed_asset_classes: list[str] = ["us_equity"]
    news_max_age_hours: float = Field(default=18, gt=0)  # older stories are never used for new trade ideas
    # Added in step 5 (strategy / learning / cost control)
    first_entry_et: str = "09:45"
    trailing_stop_pct: float = Field(default=1.5, gt=0)
    late_move_pct: float = Field(default=8, gt=0)       # already moved more than this since the news -> too late
    trust_step: float = Field(default=0.05, gt=0, le=0.5)
    trust_min: float = Field(default=0.2, ge=0, le=1)
    trust_max: float = Field(default=0.95, ge=0, le=1)
    outcome_band_pct: float = Field(default=0.5, ge=0)  # win/loss threshold vs SPY
    max_llm_usd_per_day: float = Field(default=5.0, ge=0)
    max_deep_calls_per_run: int = Field(default=12, ge=0)

    version: int = 0

    @model_validator(mode="after")
    def _consistent(self) -> "Rules":
        if not (self.target_position_pct <= self.trim_threshold_pct <= self.max_position_pct):
            raise ValueError("need target_position_pct <= trim_threshold_pct <= max_position_pct")
        return self

    @property
    def banned_symbols_set(self) -> set[str]:
        return {s.strip().upper() for s in self.banned_symbols if s and s.strip()}

    @property
    def banned_sectors_set(self) -> set[str]:
        return {s.strip().lower() for s in self.banned_sectors if s and s.strip()}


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
