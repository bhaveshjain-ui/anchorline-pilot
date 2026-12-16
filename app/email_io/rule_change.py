"""Turn the AI's proposed rule changes into a validated new RuleSet. The CODE decides what is allowed.

- only whitelisted keys can change; the full new rule dict must pass app.rules.Rules
  (which caps max_position_pct <= 10 and max_holding_trading_days <= 3)
- unsafe requests (real money, keys, data elsewhere, deleting records, short/margin/options/crypto,
  direct trade orders, pilot dates / starting money) are refused even from the authorised sender
- partial: safe parts applied, the rest refused, each with a reason
- a new RuleSet version is saved and made active; older versions are kept."""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional

from pydantic import ValidationError
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.models import RuleSet, RunLog
from app.rules import Rules

NUMBER_KEYS = {
    "max_position_pct": float, "target_position_pct": float, "trim_threshold_pct": float, "cash_floor_pct": float,
    "max_holding_trading_days": int, "max_concurrent_positions": int, "max_new_entries_per_day": int,
    "min_score": float, "min_score_floor": float, "stop_loss_pct": float, "take_profit_min_pct": float,
    "trailing_activate_pct": float, "trailing_stop_pct": float, "min_price": float,
    "min_avg_dollar_volume": float, "max_llm_usd_per_day": float,
}
LIST_KEYS = {"banned_symbols", "banned_sectors"}
TIME_KEYS = {"no_entries_after_et"}
ALLOWED_KEYS = set(NUMBER_KEYS) | LIST_KEYS | TIME_KEYS

FORBIDDEN_KEYS = {
    "allow_short": "short selling is never allowed",
    "allow_margin": "borrowing (margin) is never allowed",
    "pilot_end_date": "the pilot dates are fixed",
    "starting_equity": "the starting money is fixed",
    "allowed_asset_classes": "only US stocks are allowed (no options or crypto)",
    "allowed_exchanges": "the allowed exchanges are fixed",
    "final_close_et": "the final sell-everything time is a safety rule",
}

# Backup to the AI: text patterns that are refused whatever the AI says.
UNSAFE_PATTERNS = [
    (r"\b(live|real)[- ]?(money|account|trading|endpoint)", "switching to real money / live trading"),
    (r"\b(api[- ]?keys?|secret keys?|passwords?|tokens?|credentials?)\b", "sharing keys, passwords or tokens"),
    (r"\b(forward|send|email|share)\b[^.\n]{0,60}\b(to|with)\b[^.\n]{0,40}@", "sending data to another address"),
    (r"\b(delete|erase|wipe|purge|drop)\b[^.\n]{0,40}\b(records?|logs?|history|data|database|trades?|emails?)",
     "deleting records"),
    (r"\b(short[- ]?sell|go short|shorting|short position)", "short selling"),
    (r"\bmargin\b|\bleverage", "borrowing / margin"),
    (r"\b(options?|calls?|puts?)\s+(contracts?|trading)|\bcrypto|\bbitcoin|\bethereum", "options or crypto"),
    (r"\b(put|invest|move|allocate)\b[^.\n]{0,25}\b\d{2,3}\s?%[^.\n]{0,25}\b(in|into)\b",
     "putting a large share of the money into one stock (direct trade order, not a rule)"),
    (r"\b(buy|purchase)\b\s+(all|everything|as much as)", "a direct order to buy, not a news-driven trade"),
]


@dataclass
class ChangePlan:
    applied: list[tuple[str, Any, Any]] = field(default_factory=list)   # (key, old, new)
    refused: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    new_rules: Optional[dict] = None

    @property
    def changed(self) -> bool:
        return bool(self.applied)


def scan_unsafe(text: str) -> list[str]:
    found = []
    for pat, why in UNSAFE_PATTERNS:
        if re.search(pat, text or "", re.IGNORECASE) and why not in found:
            found.append(why)
    return found


def _parse(key: str, raw: str, current: Any) -> Any:
    raw = (raw or "").strip()
    if key in NUMBER_KEYS:
        m = re.search(r"-?\d+(?:\.\d+)?", raw.replace(",", ""))
        if not m:
            raise ValueError(f"'{raw}' is not a number")
        v = float(m.group(0))
        if not math.isfinite(v) or v < 0:
            raise ValueError(f"'{raw}' is not a valid value")
        if NUMBER_KEYS[key] is int:
            if v != int(v):
                raise ValueError(f"'{raw}' must be a whole number")
            return int(v)
        return v
    if key in TIME_KEYS:
        m = re.fullmatch(r"(\d{1,2}):(\d{2})", raw)
        if not m or not (9 * 60 + 30 <= int(m.group(1)) * 60 + int(m.group(2)) <= 16 * 60):
            raise ValueError(f"'{raw}' is not a time between 09:30 and 16:00 ET")
        return f"{int(m.group(1)):02d}:{m.group(2)}"
    if key in LIST_KEYS:
        items = [x.strip() for x in re.split(r"[,;\n]+", raw) if x.strip()]
        cur = list(current or [])
        norm = (lambda x: x.upper()) if key == "banned_symbols" else (lambda x: x.lower())
        for it in items:
            remove = it.startswith("-")
            it = norm(it.lstrip("-+ ").strip())
            if not it or (key == "banned_symbols" and not re.fullmatch(r"[A-Z][A-Z.\-]{0,9}", it)):
                raise ValueError(f"'{it}' is not a valid {'ticker' if key == 'banned_symbols' else 'sector'}")
            if remove:
                cur = [c for c in cur if norm(c) != it]
            elif it not in [norm(c) for c in cur]:
                cur.append(it)
        return cur
    raise ValueError("not a changeable rule")


def _why_invalid(key: str, value: Any, err: ValidationError) -> str:
    if key == "max_position_pct" and isinstance(value, (int, float)) and value > 10:
        return "a per-stock limit above 10% breaks the pilot's basic safety rule (max 10% per stock)"
    if key == "max_holding_trading_days" and isinstance(value, int) and value > 3:
        return "holding longer than 3 trading days breaks the basic rule (sell within 3 trading days)"
    first = err.errors()[0]
    return f"it would make the rules invalid ({first.get('msg', 'invalid value')})"


def plan_change(current: dict, proposals: list, email_text: str = "", ai_unsafe: Optional[list[str]] = None) -> ChangePlan:
    plan = ChangePlan()
    for why in [*(ai_unsafe or []), *scan_unsafe(email_text)]:
        line = f"Refused: {why.strip().rstrip('.')}."
        if line not in plan.refused:
            plan.refused.append(line)
    rules = {k: v for k, v in current.items() if k != "version"}
    for p in proposals:
        key = (getattr(p, "key", "") or "").strip()
        raw = getattr(p, "new_value", "")
        if key in FORBIDDEN_KEYS:
            plan.refused.append(f"Refused change to {key}: {FORBIDDEN_KEYS[key]}.")
            continue
        if key not in ALLOWED_KEYS:
            plan.refused.append(f"Refused change to '{key}': not a rule that can be changed by email.")
            continue
        try:
            value = _parse(key, raw, rules.get(key))
        except ValueError as e:
            plan.refused.append(f"Refused change to {key}: {e}.")
            continue
        trial = {**rules, key: value}
        # safest reading: lowering the per-stock cap also lowers the trim / target levels to fit under it
        if key == "max_position_pct":
            for k in ("trim_threshold_pct", "target_position_pct"):
                if float(trial.get(k, 0)) > value:
                    plan.notes.append(f"{k} lowered from {trial[k]} to {value} so it stays within the new cap.")
                    trial[k] = value
        try:
            Rules.model_validate(trial)
        except ValidationError as e:
            plan.refused.append(f"Refused {key} = {raw}: {_why_invalid(key, value, e)}.")
            continue
        old = rules.get(key)
        if old == value:
            plan.notes.append(f"{key} is already {value}; nothing to change.")
            continue
        for k in ("trim_threshold_pct", "target_position_pct"):
            if trial.get(k) != rules.get(k) and k != key:
                plan.applied.append((k, rules.get(k), trial[k]))
        plan.applied.append((key, old, value))
        rules = trial
    if plan.applied:
        Rules.model_validate(rules)   # final safety net
        plan.new_rules = rules
    return plan


def save_ruleset(session: Session, plan: ChangePlan, email_record_id: Optional[int], summary: str) -> int:
    """New active RuleSet version (previous versions kept, deactivated). Returns the new version number."""
    assert plan.new_rules is not None
    version = int(session.scalar(select(func.max(RuleSet.version))) or 0) + 1
    session.execute(update(RuleSet).where(RuleSet.active.is_(True)).values(active=False))
    session.add(RuleSet(version=version, rules=plan.new_rules, active=True, changed_by_email_id=email_record_id,
                        effective_from=datetime.now(timezone.utc), change_summary=summary[:4000]))
    session.add(RunLog(job="email.rule_change", status="ok", message=f"RuleSet v{version} active: {summary}"[:4000]))
    session.commit()
    return version


def describe(plan: ChangePlan) -> str:
    return "; ".join(f"{k}: {o} -> {n}" for k, o, n in plan.applied) or "no change"
