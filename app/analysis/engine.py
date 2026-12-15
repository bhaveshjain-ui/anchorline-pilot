"""News -> trade ideas (Signals): cheap filter, careful decision, deterministic score.

final_score = confidence x source trust x freshness   (freshness 1.0 for brand-new news -> 0.5 at max age)
Every story analysed gets Signal rows (traded later, or rejected with the reason), so nothing is silent.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.analysis.llm import call_validated, llm_spend_today
from app.analysis.prompts import (DECIDE_SCHEMA, DECIDE_SYSTEM, FILTER_SCHEMA, FILTER_SYSTEM, DecideOut,
                                  FilterOut)
from app.config import Settings, get_settings
from app.models import NewsItem, RunLog, Signal, Source
from app.news.economic import events_between
from app.news.ingest import recent_news
from app.news.sanitize import looks_like_article_url
from app.rules import Rules, get_active_rules

log = logging.getLogger(__name__)
FILTER_BATCH = 20
MAX_SYMBOLS_PER_STORY = 2


@dataclass
class AnalysisReport:
    considered: int = 0
    filtered_out: int = 0
    decided: int = 0
    buys: int = 0
    skipped_budget: bool = False
    cheap_mode: bool = False
    signals: list[Signal] = field(default_factory=list)


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def freshness(age_hours: float, max_age_hours: float) -> float:
    return max(0.5, 1.0 - 0.5 * max(age_hours, 0.0) / max_age_hours)


def compute_score(confidence: float, trust: float, age_hours: float, rules: Rules,
                  move_since_news_pct: Optional[float] = None) -> float:
    conf = confidence
    if move_since_news_pct is not None and move_since_news_pct > rules.late_move_pct:
        conf *= 0.5  # deterministic backstop on top of the model's own judgement: we are probably late
    return round(conf * trust * freshness(age_hours, rules.news_max_age_hours), 4)


def daily_budget(settings: Settings, rules: Rules) -> float:
    return min(settings.AI_DAILY_BUDGET_USD, rules.max_llm_usd_per_day)


def _story_block(n: NewsItem, src: Source) -> str:
    return json.dumps({"id": n.id, "source": src.name, "symbols": n.symbols[:MAX_SYMBOLS_PER_STORY],
                       "published_utc": _aware(n.published_at).isoformat(), "headline": n.headline,
                       "summary": (n.summary or "")[:700]}, ensure_ascii=False)


def run_analysis(session: Session, llm: Any, broker: Any, now: Optional[datetime] = None,
                 settings: Optional[Settings] = None) -> AnalysisReport:
    s = settings or get_settings()
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    rules = get_active_rules(session)
    rep = AnalysisReport()
    budget = daily_budget(s, rules)
    if llm_spend_today(session, now) >= budget:
        rep.skipped_budget = True
        session.add(RunLog(job="analysis.run", status="skipped",
                           message=f"daily AI budget ${budget:.2f} reached; no new analysis until tomorrow (UTC)"))
        session.commit()
        return rep

    done = set(session.scalars(select(Signal.news_item_id)))
    items = [n for n in recent_news(session, now) if n.id not in done]
    rep.considered = len(items)
    if not items:
        session.add(RunLog(job="analysis.run", status="ok", message="no new stories"))
        session.commit()
        return rep
    sources = {x.id: x for x in session.scalars(select(Source))}

    # suspicious text never reaches the model
    clean: list[NewsItem] = []
    for n in items:
        if n.suspicious:
            for sym in n.symbols[:MAX_SYMBOLS_PER_STORY]:
                session.add(Signal(news_item_id=n.id, symbol=sym, direction="skip", status="rejected",
                                   rejection_reason="Story text looks like an injection attempt; ignored"))
            rep.filtered_out += 1
        else:
            clean.append(n)

    # 1. quick filter (cheap model), batched
    keep: dict[int, str] = {}
    for i in range(0, len(clean), FILTER_BATCH):
        batch = clean[i:i + FILTER_BATCH]
        user = "<news>\n" + "\n".join(_story_block(n, sources[n.source_id]) for n in batch) + "\n</news>"
        out = call_validated(session, llm, FilterOut, model=s.LLM_MODEL_FAST, system=FILTER_SYSTEM, user=user,
                             schema=FILTER_SCHEMA, description=f"filter {len(batch)} stories", effort="low",
                             max_tokens=6000, now=now)
        verdict = {it.id: it for it in out.items} if out else {}
        for n in batch:
            v = verdict.get(n.id)
            if v and v.keep:
                keep[n.id] = v.event_type
                continue
            why = f"Filter: {v.event_type} - {v.why}" if v else "Filter: no valid answer from model (skipped safely)"
            for sym in n.symbols[:MAX_SYMBOLS_PER_STORY]:
                session.add(Signal(news_item_id=n.id, symbol=sym, direction="skip", status="rejected",
                                   event_type=v.event_type if v else None, rejection_reason=why[:1000]))
            rep.filtered_out += 1
        session.commit()

    # 2. careful decision (strong model), highest-trust sources first, capped per run
    kept = sorted((n for n in clean if n.id in keep), key=lambda n: -sources[n.source_id].trust_score)
    econ = "; ".join(f"{e.event_date} {e.time_et} ET {e.name}" for e in
                     events_between(session, now.date(), now.date())) or "none today"
    calls = 0
    for n in kept:
        src = sources[n.source_id]
        published = _aware(n.published_at)
        age_h = (now - published).total_seconds() / 3600
        for sym in n.symbols[:MAX_SYMBOLS_PER_STORY]:
            spent = llm_spend_today(session, now)
            if calls >= rules.max_deep_calls_per_run or spent >= budget:
                session.add(RunLog(job="analysis.run", status="skipped",
                                   message=f"deep-call cap/budget reached; story {n.id} {sym} left for next run"))
                session.commit()
                return rep
            price_now = price_then = move = None
            if not looks_like_article_url(n.url):
                session.add(Signal(news_item_id=n.id, symbol=sym, direction="skip", status="rejected",
                                   event_type=keep[n.id], rejection_reason=(
                                       "Pre-check: news link is a section/listing page, not the story; not sent to AI")))
                session.commit()
                continue
            # cheap liquidity pre-check: never spend a deep call on a stock the risk guard would refuse anyway
            try:
                q = broker.get_asset_quote(sym)
                bad = None
                if q.price is not None and q.price < rules.min_price:
                    bad = f"Price ${q.price:.2f} below minimum ${rules.min_price} (penny stock)"
                elif q.avg_dollar_volume < rules.min_avg_dollar_volume:
                    bad = (f"Average daily dollar volume ${q.avg_dollar_volume:,.0f} below "
                           f"${rules.min_avg_dollar_volume:,.0f} (too illiquid)")
                if bad:
                    session.add(Signal(news_item_id=n.id, symbol=sym, direction="skip", status="rejected",
                                       event_type=keep[n.id], rejection_reason=f"Pre-check: {bad}; not sent to AI"))
                    session.commit()
                    continue
            except Exception as e:  # noqa: BLE001 - if the check fails, let the AI decide; the guard re-checks
                log.warning("pre-check for %s failed: %s", sym, e)
            try:
                price_now = broker.get_latest_price(sym)
                price_then = broker.get_price_at(sym, published)
                if price_now and price_then:
                    move = round((price_now / price_then - 1) * 100, 2)
            except Exception as e:  # noqa: BLE001 - price context is helpful, not required
                log.warning("price context for %s failed: %s", sym, e)
            user = (f"Stock to decide on: {sym}\nSource: {src.name} (our trust in this source: {src.trust_score:.2f})\n"
                    f"News published: {published:%Y-%m-%d %H:%M} UTC ({age_h:.1f} hours ago)\n"
                    f"Price just before the news: {price_then if price_then else 'unknown'}\n"
                    f"Price now: {price_now if price_now else 'unknown'}\n"
                    f"Move since the news: {f'{move:+.2f}%' if move is not None else 'unknown'}\n"
                    f"Scheduled macro events today (background only, never a reason by itself): {econ}\n"
                    f"Quick-filter event type: {keep[n.id]}\n"
                    f"News link: {n.url}\n<news>\n{_story_block(n, src)}\n</news>")
            # never send the same story+stock to the decision model twice
            if session.scalar(select(Signal.id).where(Signal.news_item_id == n.id, Signal.symbol == sym)):
                continue
            cheap = spent >= budget * s.AI_CHEAP_MODE_AT_PCT / 100
            deep_model = s.LLM_MODEL_FAST if cheap else s.LLM_MODEL_DEEP
            if cheap and not rep.cheap_mode:
                rep.cheap_mode = True
                session.add(RunLog(job="analysis.run", status="warning",
                                   message=f"AI spend ${spent:.2f} >= {s.AI_CHEAP_MODE_AT_PCT:.0f}% of ${budget:.2f}: cheap model only for the rest of the day"))
            calls += 1
            d = call_validated(session, llm, DecideOut, model=deep_model, system=DECIDE_SYSTEM, user=user,
                               schema=DECIDE_SCHEMA, description=f"decide {sym} news#{n.id}", effort="medium",
                               max_tokens=8000, now=now)
            rep.decided += 1
            if d is None:
                session.add(Signal(news_item_id=n.id, symbol=sym, direction="skip", status="rejected",
                                   event_type=keep[n.id], rejection_reason="Decision model gave no valid answer"))
                session.commit()
                continue
            score = compute_score(d.confidence, src.trust_score, age_h, rules, move)
            facts = {"facts": d.key_facts, "price_at_news": price_then, "price_at_decision": price_now,
                     "move_since_news_pct": move, "source_trust": src.trust_score, "age_hours": round(age_h, 2)}
            sig = Signal(news_item_id=n.id, symbol=sym, direction="long" if d.decision == "buy" else "skip",
                         event_type=d.event_type, confidence=d.confidence, expected_move_pct=d.expected_move_pct,
                         holding_days=d.holding_days, thesis=d.reason, key_facts=facts, risks=d.risks,
                         final_score=score, status="new" if d.decision == "buy" else "rejected",
                         rejection_reason=None if d.decision == "buy" else f"AI decided SKIP: {d.reason}"[:1000])
            session.add(sig)
            session.commit()
            rep.signals.append(sig)
            rep.buys += int(d.decision == "buy")
    session.add(RunLog(job="analysis.run", status="ok",
                       message=f"considered={rep.considered} filtered_out={rep.filtered_out} decided={rep.decided} buy_ideas={rep.buys}"))
    session.commit()
    return rep
