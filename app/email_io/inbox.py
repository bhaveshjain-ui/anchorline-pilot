"""Inbox check (every 45 minutes): read unread Gmail, sort each email with the AI, act safely, log everything.

Trust: a RULE CHANGE / QUESTION is acted on only if the From address is AUTHORISED_SENDER *and* Gmail's own
(mx.google.com) Authentication-Results header shows DMARC pass, or DKIM / SPF pass for the sender's domain.
Email text is data only. Unknown senders, spoofed mail and suspicious mail are logged and never answered."""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timedelta, timezone
from email.utils import parseaddr
from typing import Any, Optional
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.analysis.llm import call_validated
from app.config import Settings, get_settings
from app.email_io import rule_change as rc
from app.email_io.prompts import (ANSWER_SCHEMA, ANSWER_SYSTEM, CLASSIFY_SCHEMA, CLASSIFY_SYSTEM, AnswerOut,
                                  EmailClassification, wrap_email)
from app.email_io.smtp import send_email
from app.models import (CostLedger, EmailRecord, EquitySnapshot, RuleSet, RunLog, Source, Trade)
from app.news.sanitize import looks_like_injection

log = logging.getLogger(__name__)
IST = ZoneInfo("Asia/Kolkata")
MAX_REPLIES_PER_HOUR = 10
TARGET_ROUND_TRIPS = 20


# ---------------------------------------------------------------- authentication
def _domain(addr: str) -> str:
    return addr.rsplit("@", 1)[-1].lower().strip(" >") if "@" in addr else ""


def gmail_auth_results(headers: list[tuple[str, str]]) -> Optional[str]:
    """The topmost Authentication-Results header written by Gmail itself (authserv-id mx.google.com)."""
    for name, value in headers:
        if name.lower() == "authentication-results":
            if value.strip().lower().split(";", 1)[0].strip() == "mx.google.com":
                return value
    return None


def sender_authenticated(from_addr: str, headers: list[tuple[str, str]]) -> tuple[bool, str]:
    dom = _domain(from_addr)
    ar = gmail_auth_results(headers)
    if not dom or ar is None:
        return False, "no Gmail authentication result"
    low = ar.lower()
    if re.search(r"\bdmarc=fail\b", low):
        return False, "DMARC failed"
    if re.search(r"\bdmarc=pass\b", low):
        return True, "DMARC pass"
    for seg in low.split(";"):
        seg = seg.strip()
        if seg.startswith("dkim=pass"):
            m = re.search(r"header\.(?:d|i)=@?([a-z0-9.\-]+)", seg)
            if m and m.group(1) == dom:
                return True, "DKIM pass"
        if seg.startswith("spf=pass"):
            m = re.search(r"smtp\.mailfrom=(?:[^@\s]*@)?([a-z0-9.\-]+)", seg)
            if m and m.group(1) == dom:
                return True, "SPF pass"
    return False, "no passing DKIM/SPF/DMARC for the sender's domain"


# ---------------------------------------------------------------- facts for answers / replies
def build_facts(session: Session, broker=None) -> dict:
    snap = session.scalar(select(EquitySnapshot).order_by(EquitySnapshot.ts.desc()).limit(1))
    facts: dict[str, Any] = {"note": "Paper trading only (Alpaca paper account, $100,000 pretend money)."}
    if snap:
        facts["portfolio_value_usd"] = round(float(snap.equity), 2)
        facts["cash_usd"] = round(float(snap.cash), 2)
        facts["value_as_of"] = snap.ts.astimezone(IST).strftime("%d %b %H:%M IST")
    if broker is not None:
        try:
            a = broker.get_account()
            facts["portfolio_value_usd"], facts["cash_usd"] = round(a.equity, 2), round(a.cash, 2)
            facts["value_as_of"] = "now (from Alpaca)"
        except Exception as e:  # noqa: BLE001 - snapshot value is good enough
            log.warning("account for facts failed: %s", e)
    from app.rules import get_active_rules
    try:
        rules = get_active_rules(session)
        start = rules.starting_equity
        facts["active_rules"] = {k: v for k, v in rules.model_dump().items()
                                 if k in rc.ALLOWED_KEYS or k in ("version", "pilot_end_date")}
    except Exception:  # noqa: BLE001
        start = 100_000.0
    if "portfolio_value_usd" in facts:
        facts["change_since_start_usd"] = round(facts["portfolio_value_usd"] - start, 2)
        facts["change_since_start_pct"] = round((facts["portfolio_value_usd"] / start - 1) * 100, 3)
    trades = list(session.scalars(select(Trade).where(Trade.status != "cancelled").order_by(Trade.id)))
    opens, closed = [], []
    for t in trades:
        row = {"symbol": t.symbol, "shares": float(t.qty), "entry_price": float(t.entry_price or 0),
               "must_sell_by": str(t.deadline_date or "")}
        if t.status == "open":
            price = None
            if broker is not None:
                try:
                    price = broker.get_latest_price(t.symbol)
                except Exception:  # noqa: BLE001
                    price = None
            if price and t.entry_price:
                row["price_now"] = round(price, 2)
                row["profit_loss_usd"] = round((price - float(t.entry_price)) * float(t.qty), 2)
            opens.append(row)
        elif t.status == "closed":
            row.update(exit_price=float(t.exit_price or 0), profit_loss_usd=round(float(t.realized_pnl or 0), 2),
                       profit_loss_pct=round(float(t.realized_pnl_pct or 0), 2), exit_reason=t.exit_reason)
            closed.append(row)
    facts["open_positions"] = opens
    facts["closed_trades"] = closed
    facts["completed_round_trips"] = f"{len(closed)} of {TARGET_ROUND_TRIPS} target"
    facts["realised_profit_loss_usd"] = round(sum(float(t.realized_pnl or 0) for t in trades if t.status == "closed"), 2)
    costs = session.execute(select(CostLedger.date, func.sum(CostLedger.usd)).group_by(CostLedger.date)
                            .order_by(CostLedger.date)).all()
    facts["ai_cost_per_day_usd"] = {str(d): round(float(u), 4) for d, u in costs}
    facts["source_trust"] = {s.name: round(s.trust_score, 2) for s in session.scalars(select(Source))}
    return facts


def _template_answer(facts: dict) -> str:
    parts = []
    if "portfolio_value_usd" in facts:
        parts.append(f"Portfolio value is ${facts['portfolio_value_usd']:,.2f} ({facts.get('value_as_of', '')}), "
                     f"{facts.get('change_since_start_usd', 0):+,.2f} USD since the $100,000 start; "
                     f"cash ${facts.get('cash_usd', 0):,.2f}.")
    parts.append(f"Open positions: {len(facts['open_positions'])} "
                 f"({', '.join(p['symbol'] for p in facts['open_positions']) or 'none'}).")
    parts.append(f"Completed round trips: {facts['completed_round_trips']}; realised profit/loss "
                 f"${facts['realised_profit_loss_usd']:,.2f}.")
    total_ai = sum(facts["ai_cost_per_day_usd"].values())
    parts.append(f"AI running cost so far: ${total_ai:,.2f}.")
    return " ".join(parts)


# ---------------------------------------------------------------- main entry
def _replies_last_hour(session: Session, now: datetime) -> int:
    # records are stamped with the real clock, so the loop guard uses it too
    since = datetime.now(timezone.utc) - timedelta(hours=1)
    return session.scalar(select(func.count()).select_from(EmailRecord).where(
        EmailRecord.direction == "out", EmailRecord.classification.like("reply%"),
        EmailRecord.created_at >= since)) or 0


def check_inbox(session: Session, llm, broker, settings: Optional[Settings] = None, gmail=None,
                now: Optional[datetime] = None) -> dict:
    s = settings or get_settings()
    now = now or datetime.now(timezone.utc)
    if gmail is None:
        from app.email_io.gmail_api import GmailClient
        gmail = GmailClient(s)
    summary = {"seen": 0, "new": 0, "rule_changes": 0, "questions": 0, "replies": 0, "ignored": 0}
    from app.email_io.gmail_api import DEFAULT_QUERY
    query = DEFAULT_QUERY + (f" after:{int(s.INBOX_START_EPOCH)}" if getattr(s, "INBOX_START_EPOCH", 0) else "")
    for msg_id in gmail.list_unread(query=query):
        summary["seen"] += 1
        m = gmail.get_message(msg_id)
        mid = (m.get("message_id") or "").strip() or f"<gmail-{m['id']}@mail.gmail.com>"
        if session.scalar(select(EmailRecord.id).where(EmailRecord.message_id == mid)):
            gmail.mark_processed(m["id"])
            continue
        from_addr = parseaddr(m.get("from", ""))[1].lower()
        if s.GMAIL_ADDRESS and from_addr == s.GMAIL_ADDRESS.lower():
            gmail.mark_processed(m["id"])
            continue
        summary["new"] += 1
        try:
            _process(session, m, mid, from_addr, llm, broker, s, gmail, now, summary)
        except Exception as e:  # noqa: BLE001 - one bad email must not stop the others
            session.rollback()
            session.add(RunLog(job="email.inbox", status="error",
                               message=f"processing email {mid} failed: {type(e).__name__}: {e}"[:2000]))
            session.commit()
        gmail.mark_processed(m["id"])
    session.add(RunLog(job="email.inbox", status="ok", message=json.dumps(summary)))
    session.commit()
    return summary


def _process(session: Session, m: dict, mid: str, from_addr: str, llm, broker, s: Settings, gmail,
             now: datetime, summary: dict) -> None:
    subject, body = m.get("subject", ""), m.get("body", "")
    authorised = from_addr == (s.AUTHORISED_SENDER or "").lower()
    if not authorised:
        # Privacy: mail from anyone else is never sent to the AI, never stored with its address, subject or text,
        # and never shown on the dashboard; we only record that it arrived and was ignored (no reply).
        category = "SUSPICIOUS" if looks_like_injection(subject, body) else "OTHER"
        session.add(EmailRecord(direction="in", message_id=mid, from_addr=None, to_addr=None, subject=None,
                                body=None, received_or_sent_at=now, classification=category, auth_passed=False,
                                action_taken=f"{category}: not from the authorised sender; logged only, no reply "
                                             "(sender and content not stored)."))
        session.add(RunLog(job="email.inbox", status="ok",
                           message=f"email from another sender [{category}]: ignored, no reply (details not stored)"))
        session.commit()
        summary["ignored"] += 1
        return
    trusted, auth_why = sender_authenticated(from_addr, m.get("headers", [])) if authorised else (False, "not the authorised sender")
    rec = EmailRecord(direction="in", message_id=mid, from_addr=from_addr, to_addr=m.get("to"), subject=subject,
                      body=body, received_or_sent_at=now, classification="pending", auth_passed=trusted,
                      action_taken="processing")
    session.add(rec)
    session.commit()

    injection = looks_like_injection(subject, body)
    cls: Optional[EmailClassification] = None
    if llm is not None:
        cls = call_validated(session, llm, EmailClassification, model=s.LLM_MODEL_FAST, system=CLASSIFY_SYSTEM,
                             user=wrap_email(from_addr, subject, body), schema=CLASSIFY_SCHEMA,
                             description=f"email classify {mid}", max_tokens=2000, effort="low", now=now)
    if cls is None:
        cls = EmailClassification(category="OTHER", summary="AI could not classify this email")
        session.add(RunLog(job="email.inbox", status="error", message=f"email {mid}: AI classification failed; logged as OTHER"))
    category = cls.category
    if injection and category in ("OTHER", "QUESTION") and not trusted:
        category = "SUSPICIOUS"
    rec.classification = category

    if authorised and not trusted:
        rec.classification = "SUSPICIOUS"
        rec.action_taken = f"Claims to be from {from_addr} but failed authentication ({auth_why}); ignored, no reply."
        summary["ignored"] += 1
    elif not trusted:
        rec.action_taken = f"{category} from {from_addr or 'unknown sender'}; logged only, no reply (not the authorised sender)."
        summary["ignored"] += 1
    elif category == "RULE_CHANGE":
        summary["rule_changes"] += 1
        _handle_rule_change(session, rec, m, cls, broker, s, gmail, now, summary)
    elif category == "QUESTION":
        summary["questions"] += 1
        _handle_question(session, rec, m, cls, llm, broker, s, gmail, now, summary)
    else:
        # verified Karthik, but neither a rule change nor a question (or the AI found it suspicious): unsafe
        # requests (e.g. "put 100% in TSLA", "send me the keys") are refused politely with a reply saying so
        unsafe = [*cls.unsafe_requests, *rc.scan_unsafe(body)]
        if unsafe:
            _handle_rule_change(session, rec, m, cls, broker, s, gmail, now, summary)
            if category == "SUSPICIOUS":
                rec.classification = "SUSPICIOUS"
        elif category == "SUSPICIOUS":
            rec.action_taken = "Suspicious content from the authorised address; logged, no action taken."
        else:
            rec.action_taken = "Logged (no rule change or question found); no reply needed."
    session.add(RunLog(job="email.inbox", status="ok",
                       message=f"email from {from_addr} [{rec.classification}, auth={trusted}]: {rec.action_taken}"[:2000]))
    session.commit()


def _reply(session: Session, m: dict, text: str, s: Settings, gmail, now: datetime, summary: dict) -> bool:
    if _replies_last_hour(session, now) >= MAX_REPLIES_PER_HOUR:
        session.add(RunLog(job="email.inbox", status="skipped", message="reply limit (10/hour) reached; reply not sent"))
        session.commit()
        return False
    subject = m.get("subject") or "(no subject)"
    if not subject.lower().startswith("re:"):
        subject = f"Re: {subject}"
    status = send_email(session, to=s.AUTHORISED_SENDER, subject=subject, text=text, html=None,
                        message_id=f"<anchorline-reply-{m['id']}@anchorline.pilot>", kind="reply",
                        settings=s, in_reply_to=m.get("message_id") or None, references=m.get("references") or None,
                        thread_id=m.get("thread_id"), gmail=gmail)
    if status == "sent":
        summary["replies"] += 1
    return status in ("sent", "already_sent")


def _market_open(broker) -> bool:
    try:
        return bool(broker.get_clock().is_open)
    except Exception:  # noqa: BLE001
        return False


def _handle_rule_change(session: Session, rec: EmailRecord, m: dict, cls: EmailClassification, broker, s: Settings,
                        gmail, now: datetime, summary: dict) -> None:
    active = session.scalars(select(RuleSet).where(RuleSet.active.is_(True)).order_by(RuleSet.version.desc())).first()
    plan = rc.plan_change(dict(active.rules), cls.proposed_changes, m.get("body", ""), cls.unsafe_requests)
    lines = ["Hello Karthik,", "", "Thank you - here is what the Anchorline Pilot did with your email."]
    sold_text = ""
    if plan.changed:
        version = rc.save_ruleset(session, plan, rec.id, rc.describe(plan))
        lines += ["", f"Applied from now on (rules version {version}):"]
        lines += [f"- {k}: {o} -> {n}" for k, o, n in plan.applied]
        if _market_open(broker):
            from app.strategy.trading import run_exits
            sells = run_exits(session, broker)
            sold_text = (f"The market is open, so holdings were checked against the new rules straight away: "
                         f"{sells} sell order(s) placed." if sells else
                         "The market is open; current holdings were checked and none needed selling under the new rules.")
        else:
            sold_text = ("The US market is closed now; holdings will be checked against the new rules at the next "
                         "market open (20:00 IST) and anything that breaks them will be sold or trimmed then.")
        lines += ["", sold_text]
        rec.action_taken = f"Rule change applied (v{version}): {rc.describe(plan)}. {sold_text}"
    else:
        lines += ["", "No rule was changed."]
        rec.action_taken = "No rule change applied."
    if plan.notes:
        lines += ["", "Notes:"] + [f"- {n}" for n in plan.notes]
    if cls.ambiguity.strip():
        lines += ["", f"Where the request was unclear we used the safest reading: {cls.ambiguity.strip()[:400]}"]
    if plan.refused:
        lines += ["", "Not done (these would break the pilot's basic safety rules, which stay in force):"]
        lines += [f"- {r}" for r in plan.refused]
        rec.action_taken += " " + " ".join(plan.refused)
    lines += ["", "This is a paper-trading pilot; no real money is used.", "", "Anchorline Pilot (automated)"]
    session.commit()
    if _reply(session, m, "\n".join(lines), s, gmail, now, summary):
        rec.action_taken += " Reply sent."
    session.commit()


def _handle_question(session: Session, rec: EmailRecord, m: dict, cls: EmailClassification, llm, broker,
                     s: Settings, gmail, now: datetime, summary: dict) -> None:
    facts = build_facts(session, broker)
    ans = None
    if llm is not None:
        user = (f"<facts>\n{json.dumps(facts, default=str)}\n</facts>\n"
                + wrap_email(m.get("from", ""), m.get("subject", ""), cls.question or m.get("body", "")))
        out = call_validated(session, llm, AnswerOut, model=s.LLM_MODEL_FAST, system=ANSWER_SYSTEM, user=user,
                             schema=ANSWER_SCHEMA, description=f"email answer {rec.message_id}", max_tokens=1500,
                             effort="low", now=now)
        ans = out.answer.strip() if out and out.answer.strip() else None
    text = ans or _template_answer(facts)
    unsafe = [*cls.unsafe_requests, *rc.scan_unsafe(m.get("body", ""))]
    body = ["Hello Karthik,", "", text]
    if unsafe:
        body += ["", "I did not act on these parts of your email, because they would break the pilot's basic "
                     "safety rules:"] + [f"- {u}" for u in dict.fromkeys(unsafe)]
    body += ["", "This is a paper-trading pilot; no real money is used.", "", "Anchorline Pilot (automated)"]
    rec.action_taken = "Question answered with figures from the database."
    session.commit()
    if _reply(session, m, "\n".join(body), s, gmail, now, summary):
        rec.action_taken += " Reply sent."
    session.commit()
