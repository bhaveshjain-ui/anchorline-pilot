"""Dashboard with 3 views (read-only, never places orders):

- index   : header + links to the 3 views
- karthik : every trade with reason + news link, value chart, round trips vs target, AI cost per day,
            emails received and actions, rule changes, source trust, recent log
- family  : one family's share of the fund (all 14 available; Family 1 is the example)
- anand   : one simple summary

All database text is HTML-escaped (Jinja autoescape). Chart data is JSON with '</' escaped.
Links are root-relative (/karthik, /family/3 ...) so the same pages work on Render and on Vercel."""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any, Optional
from zoneinfo import ZoneInfo

from jinja2 import Environment, select_autoescape
from markupsafe import Markup
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import (CostLedger, EmailRecord, EquitySnapshot, Family, LearningLog, RuleSet, RunLog, Source,
                        Trade)
from app.rules import get_active_rules

IST, ET, UTC = ZoneInfo("Asia/Kolkata"), ZoneInfo("America/New_York"), timezone.utc
TARGET = 20
_env = Environment(autoescape=select_autoescape(default=True))

LAYOUT = """<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="refresh" content="60"><title>{{ title }} · Anchorline Pilot</title>
<style>
body{font-family:system-ui,Segoe UI,Arial,sans-serif;margin:0;color:#1b1f24;background:#fafbfc}
header{background:#12355b;color:#fff;padding:14px 24px}header a{color:#cfe3ff;margin-right:16px;text-decoration:none}
header a.on{color:#fff;font-weight:600;text-decoration:underline}main{padding:20px 24px;max-width:1200px}
h1{margin:0 0 6px;font-size:24px}h2{margin:28px 0 8px;font-size:18px}.muted{color:#667}
.cards{display:flex;gap:12px;flex-wrap:wrap;margin:14px 0}.card{background:#fff;border:1px solid #dde;border-radius:8px;padding:12px 16px;min-width:160px}
.card b{display:block;font-size:22px;margin-top:2px}.pos{color:#11793a}.neg{color:#b42318}
table{border-collapse:collapse;width:100%;font-size:13px;background:#fff}
th,td{border-bottom:1px solid #eee;padding:6px 8px;text-align:left;vertical-align:top}th{background:#f1f3f6}
.reason{max-width:520px}.err{color:#b42318}.warn{color:#8a6d00}.big{font-size:18px;line-height:1.6}
.links a{display:inline-block;margin:6px 10px 6px 0;padding:14px 18px;background:#fff;border:1px solid #cdd;border-radius:8px;text-decoration:none;color:#12355b;font-weight:600}
.fam a{margin-right:10px}.chart{background:#fff;border:1px solid #dde;border-radius:8px;padding:10px;max-width:900px}
</style></head><body>
<header><a href="/" class="{{ 'on' if nav=='index' }}">Home</a><a href="/karthik" class="{{ 'on' if nav=='karthik' }}">Karthik</a>
<a href="/family/1" class="{{ 'on' if nav=='family' }}">Family</a><a href="/anand" class="{{ 'on' if nav=='anand' }}">Mr Anand</a>
<span style="float:right" class="muted">Anchorline Pilot · paper trading only</span></header>
<main>{{ body }}
<p class="muted" style="margin-top:28px">Updated {{ now_ist }} IST / {{ now_et }} ET · {{ mode }} ·
{{ "public copy, refreshed every 2 minutes" if public else "live page, refreshes every minute" }}</p></main></body></html>"""


def _fmt_money(x: Optional[float]) -> str:
    return "n/a" if x is None else f"${x:,.2f}"


def _fmt_signed(x: Optional[float]) -> str:
    if x is None:
        return "n/a"
    return f"+${x:,.2f}" if x >= 0 else f"-${-x:,.2f}"


def _ist(dt: Optional[datetime], fmt: str = "%d %b %H:%M") -> str:
    if dt is None:
        return ""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(IST).strftime(fmt)


def _js(data: Any) -> Markup:
    """JSON safe to put inside a <script> block."""
    return Markup(json.dumps(data).replace("</", "<\\/"))


_env.filters.update(money=_fmt_money, signed=_fmt_signed)


# ---------------------------------------------------------------- shared data
def portfolio(session: Session, broker=None) -> dict:
    """Current equity / cash / position prices: live from the broker if possible, else the last snapshot."""
    rules = get_active_rules(session)
    start = float(rules.starting_equity)
    equity = cash = None
    where = "start"
    prices: dict[str, float] = {}
    if broker is not None:
        try:
            a = broker.get_account()
            equity, cash, where = float(a.equity), float(a.cash), "live"
        except Exception:  # noqa: BLE001 - dashboard must render without the broker
            pass
        try:
            for p in broker.get_positions():
                if p.current_price:
                    prices[p.symbol.upper()] = float(p.current_price)
        except Exception:  # noqa: BLE001
            pass
    if equity is None:
        snap = session.scalars(select(EquitySnapshot).order_by(EquitySnapshot.ts.desc()).limit(1)).first()
        if snap is not None:
            equity, cash, where = float(snap.equity), float(snap.cash), "snapshot"
        else:
            equity, cash = start, start
    open_trades = list(session.scalars(select(Trade).where(Trade.status == "open").order_by(Trade.id)))
    positions = []
    for t in open_trades:
        entry = float(t.entry_price) if t.entry_price is not None else None
        px = prices.get(t.symbol.upper(), entry)
        qty = float(t.qty or 0)
        upnl = (px - entry) * qty if (px is not None and entry) else None
        upct = (px / entry - 1) * 100 if (px is not None and entry) else None
        positions.append(dict(symbol=t.symbol, qty=qty, entry=entry, price=px, value=(px or 0) * qty,
                              upnl=upnl, upct=upct, deadline=t.deadline_date, priced=t.symbol.upper() in prices))
    completed = session.scalar(select(func.count()).select_from(Trade).where(Trade.status == "closed")) or 0
    return dict(equity=equity, cash=cash, start=start, pnl=equity - start,
                pnl_pct=(equity / start - 1) * 100 if start else 0.0, where=where, positions=positions,
                completed=completed, open_n=len(open_trades), target=rules.min_completed_trades_target or TARGET,
                rules=rules)


def _mode() -> str:
    s = get_settings()
    return ("LIVE paper orders" if (s.TRADING_ENABLED and not s.DRY_RUN) else
            "DRY RUN (no orders sent)" if s.DRY_RUN else "buying switched off")


def _page(title: str, nav: str, body: str, public: bool, now: Optional[datetime]) -> str:
    now = now or datetime.now(UTC)
    return _env.from_string(LAYOUT).render(title=title, nav=nav, body=Markup(body), public=public, mode=_mode(),
                                           now_ist=now.astimezone(IST).strftime("%a %d %b %H:%M"),
                                           now_et=now.astimezone(ET).strftime("%H:%M"))


def families(session: Session) -> list[Family]:
    return list(session.scalars(select(Family).order_by(Family.id)))


def _ai_total(session: Session) -> float:
    return float(session.scalar(select(func.coalesce(func.sum(CostLedger.usd), 0))) or 0)


# ---------------------------------------------------------------- index
INDEX = """<h1>Anchorline Pilot</h1>
<p class="muted">News-driven paper trading pilot for Anchorline Capital · $100,000 pretend money · 14–18 Dec 2026</p>
<div class="cards"><div class="card">Portfolio value<b>{{ p.equity|money }}</b></div>
<div class="card">Change since start<b class="{{ 'pos' if p.pnl >= 0 else 'neg' }}">{{ p.pnl|signed }} ({{ "%+.2f"|format(p.pnl_pct) }}%)</b></div>
<div class="card">Completed trades<b>{{ p.completed }} / {{ p.target }}</b><span class="muted">{{ p.open_n }} open now</span></div></div>
<h2>Choose a view</h2>
<div class="links"><a href="/karthik">Karthik view<br><span class="muted">every trade, reasons, links, costs, emails</span></a>
<a href="/family/1">Family view<br><span class="muted">one family's share (Family 1 example)</span></a>
<a href="/anand">Mr Anand view<br><span class="muted">one-page summary</span></a></div>
<h2>All 14 families</h2><p class="fam">{% for f in fams %}<a href="/family/{{ loop.index }}">{{ f.name }}</a> {% endfor %}</p>"""


def render_index(session: Session, broker=None, public: bool = False, now: Optional[datetime] = None) -> str:
    p = portfolio(session, broker)
    body = _env.from_string(INDEX).render(p=p, fams=families(session))
    return _page("Home", "index", body, public, now)


# ---------------------------------------------------------------- karthik
KARTHIK = """<h1>Karthik view</h1>
<div class="cards"><div class="card">Portfolio value<b>{{ p.equity|money }}</b><span class="muted">{{ "live from Alpaca" if p.where=='live' else "last snapshot" }}</span></div>
<div class="card">Cash<b>{{ p.cash|money }}</b></div>
<div class="card">Profit / loss<b class="{{ 'pos' if p.pnl >= 0 else 'neg' }}">{{ p.pnl|signed }} ({{ "%+.2f"|format(p.pnl_pct) }}%)</b></div>
<div class="card">Completed round trips<b>{{ p.completed }} / {{ p.target }}</b><span class="muted">{{ p.open_n }} open</span></div>
<div class="card">AI cost total<b>{{ ai_total|money }}</b><span class="muted">today {{ ai_today|money }}</span></div></div>

<h2>Portfolio value</h2>
<div class="chart">{% if chart.labels %}<canvas id="eq" height="110"></canvas>{% else %}<p class="muted">No snapshots yet.</p>{% endif %}</div>

<h2>Trades ({{ trades|length }})</h2>
<table><tr><th>#</th><th>Stock</th><th>Status</th><th>Qty</th><th>Bought (IST)</th><th>Entry</th><th>Exit / now</th><th>P/L</th>
<th>Sell by</th><th>Source</th><th>Why we bought</th><th>News</th><th>Why we sold</th></tr>
{% for t in trades %}<tr><td>{{ t.id }}</td><td><b>{{ t.symbol }}</b></td><td>{{ t.status }}</td><td>{{ "%g"|format(t.qty) }}</td>
<td>{{ t.entry_ist }}</td><td>{{ t.entry|money if t.entry is not none else "" }}</td><td>{{ t.exit_txt }}</td>
<td class="{{ 'pos' if (t.pnl or 0) >= 0 else 'neg' }}">{{ t.pnl_txt }}</td><td>{{ t.deadline or "" }}</td><td>{{ t.source }}</td>
<td class="reason">{{ t.reason }}</td><td>{% if t.url %}<a href="{{ t.url }}" target="_blank" rel="noopener noreferrer">news link</a>{% endif %}</td>
<td class="reason">{{ t.exit_reason or "" }}</td></tr>
{% else %}<tr><td colspan="13" class="muted">No trades yet.</td></tr>{% endfor %}</table>

<h2>AI running cost per day</h2>
<table style="max-width:420px"><tr><th>Date (UTC)</th><th>Cost</th></tr>
{% for d, usd in costs %}<tr><td>{{ d }}</td><td>{{ usd|money }}</td></tr>{% else %}<tr><td colspan="2" class="muted">No AI cost yet.</td></tr>{% endfor %}
<tr><th>Total</th><th>{{ ai_total|money }}</th></tr></table>

<h2>Emails received and what we did</h2>
<table><tr><th>Time (IST)</th><th>From</th><th>Subject</th><th>Type</th><th>Sender verified</th><th>Action taken</th></tr>
{% for e in emails %}<tr><td>{{ e.ts }}</td><td>{{ e.frm }}</td><td>{{ e.subject }}</td><td>{{ e.kind }}</td>
<td class="{{ '' if e.auth else 'warn' }}">{{ "yes" if e.auth else "no" }}</td><td class="reason">{{ e.action }}</td></tr>
{% else %}<tr><td colspan="6" class="muted">No emails received yet.</td></tr>{% endfor %}</table>

<h2>Rule changes</h2>
<table><tr><th>Version</th><th>Effective (IST)</th><th>Active</th><th>What changed</th></tr>
{% for r in rule_rows %}<tr><td>v{{ r.version }}</td><td>{{ r.ts }}</td><td>{{ "yes" if r.active else "" }}</td><td class="reason">{{ r.change }}</td></tr>{% endfor %}</table>

<h2>Source trust (learned from closed trades)</h2>
<table style="max-width:700px"><tr><th>Source</th><th>Trust</th><th>Wins / losses / neutral</th><th>Active</th></tr>
{% for s in sources %}<tr><td>{{ s.name }}</td><td>{{ "%.2f"|format(s.trust_score) }}</td><td>{{ s.wins }} / {{ s.losses }} / {{ s.neutrals }}</td><td>{{ "yes" if s.active else "no" }}</td></tr>{% endfor %}</table>
{% if learning %}<ul>{% for l in learning %}<li>{{ l.ts }} · {{ l.source }}: {{ "%.2f"|format(l.old) }} → {{ "%.2f"|format(l.new) }} · {{ l.why }}</li>{% endfor %}</ul>{% endif %}

<h2>Recent system log</h2>
<table><tr><th>Time (IST)</th><th>Job</th><th>Status</th><th>Message</th></tr>
{% for r in logs %}<tr><td>{{ r.ts }}</td><td>{{ r.job }}</td><td class="{{ 'err' if r.status=='error' else ('warn' if r.status in ('skipped','warning') else '') }}">{{ r.status }}</td><td>{{ r.msg }}</td></tr>{% endfor %}</table>
{% if chart.labels %}<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.1/dist/chart.umd.min.js"></script>
<script>(function(){var d={{ chart_js }};if(!window.Chart)return;new Chart(document.getElementById('eq'),{type:'line',
data:{labels:d.labels,datasets:[{label:'Portfolio value ($)',data:d.equity,borderColor:'#12355b',pointRadius:0,tension:.2},
{label:'S&P 500 (SPY), same start',data:d.spy,borderColor:'#9aa5b1',borderDash:[4,4],pointRadius:0,tension:.2}]},
options:{animation:false,plugins:{legend:{position:'bottom'}},scales:{x:{ticks:{maxTicksLimit:8}}}}});})();</script>{% endif %}"""


def _rule_diff(prev: Optional[dict], cur: dict) -> str:
    if prev is None:
        return "Starting rules"
    parts = []
    for k in sorted(set(prev) | set(cur)):
        if prev.get(k) != cur.get(k):
            parts.append(f"{k}: {prev.get(k)!r} → {cur.get(k)!r}")
    return "; ".join(parts) or "no rule values changed"


def _chart(session: Session, start: float) -> dict:
    snaps = list(session.scalars(select(EquitySnapshot).order_by(EquitySnapshot.ts)))
    step = max(1, len(snaps) // 600)  # keep the page light
    snaps = snaps[::step] + ([snaps[-1]] if snaps and (len(snaps) - 1) % step else [])
    spy0 = next((float(s.spy_price) for s in snaps if s.spy_price), None)
    return dict(labels=[_ist(s.ts, "%d %b %H:%M") for s in snaps],
                equity=[round(float(s.equity), 2) for s in snaps],
                spy=[round(float(s.spy_price) / spy0 * start, 2) if (s.spy_price and spy0) else None for s in snaps])


def render_karthik(session: Session, broker=None, public: bool = False, now: Optional[datetime] = None) -> str:
    p = portfolio(session, broker)
    now = now or datetime.now(UTC)
    prices = {x["symbol"].upper(): x for x in p["positions"]}
    srcs = {s.id: s.name for s in session.scalars(select(Source))}
    trades = []
    for t in session.scalars(select(Trade).order_by(Trade.id.desc())):
        entry = float(t.entry_price) if t.entry_price is not None else None
        if t.status == "closed":
            pnl = float(t.realized_pnl) if t.realized_pnl is not None else None
            pct = t.realized_pnl_pct
            exit_txt = _fmt_money(float(t.exit_price)) if t.exit_price is not None else ""
        elif t.status == "open" and t.symbol.upper() in prices:
            pos = prices[t.symbol.upper()]
            pnl, pct = pos["upnl"], pos["upct"]
            exit_txt = f"now {_fmt_money(pos['price'])}" if pos["price"] is not None else ""
        else:
            pnl = pct = None
            exit_txt = ""
        pnl_txt = "" if pnl is None else f"{_fmt_signed(pnl)}" + (f" ({pct:+.2f}%)" if pct is not None else "")
        if t.status == "open" and pnl is not None:
            pnl_txt += " so far"
        trades.append(dict(id=t.id, symbol=t.symbol, status=t.status, qty=float(t.qty or 0), entry=entry,
                           entry_ist=_ist(t.entry_time), exit_txt=exit_txt, pnl=pnl, pnl_txt=pnl_txt,
                           deadline=t.deadline_date, source=srcs.get(t.source_id, ""), reason=t.reason_text,
                           url=t.news_url if (t.news_url or "").startswith(("http://", "https://")) else "",
                           exit_reason=t.exit_reason))
    costs_by_day: dict = defaultdict(float)
    for d, usd in session.execute(select(CostLedger.date, func.sum(CostLedger.usd)).group_by(CostLedger.date)):
        costs_by_day[d] += float(usd or 0)
    costs = sorted(costs_by_day.items(), reverse=True)
    ai_today = costs_by_day.get(now.date(), 0.0)
    emails = [dict(ts=_ist(e.received_or_sent_at or e.created_at), frm=e.from_addr or "", subject=e.subject or "",
                   kind=e.classification or "", auth=bool(e.auth_passed), action=e.action_taken or "")
              for e in session.scalars(select(EmailRecord).where(
                  EmailRecord.direction == "in",
                  func.lower(EmailRecord.from_addr) == (get_settings().AUTHORISED_SENDER or "").lower())
                  .order_by(EmailRecord.id.desc()).limit(50))]
    rule_rows, prev = [], None
    for r in session.scalars(select(RuleSet).order_by(RuleSet.version)):
        change = _rule_diff(prev, r.rules or {})
        if r.change_summary:
            change = f"{r.change_summary} — {change}" if prev is not None else r.change_summary
        rule_rows.append(dict(version=r.version, ts=_ist(r.effective_from), active=r.active, change=change))
        prev = r.rules or {}
    rule_rows.reverse()
    sources = list(session.scalars(select(Source).order_by(Source.trust_score.desc(), Source.name)))
    learning = [dict(ts=_ist(x.ts), source=srcs.get(x.source_id, x.source_id), old=x.old_trust, new=x.new_trust,
                     why=(x.explanation or "")[:200])
                for x in session.scalars(select(LearningLog).order_by(LearningLog.id.desc()).limit(15))]
    logs = [dict(ts=_ist(r.ts), job=r.job, status=r.status, msg=(r.message or "")[:300])
            for r in session.scalars(select(RunLog).order_by(RunLog.id.desc()).limit(30))]
    chart = _chart(session, p["start"])
    body = _env.from_string(KARTHIK).render(p=p, trades=trades, costs=costs, ai_total=_ai_total(session),
                                            ai_today=ai_today, emails=emails, rule_rows=rule_rows, sources=sources,
                                            learning=learning, logs=logs, chart=chart, chart_js=_js(chart))
    return _page("Karthik view", "karthik", body, public, now)


# ---------------------------------------------------------------- family
FAMILY = """<h1>{{ f.name }}</h1>
<p class="big">Your family owns <b>{{ "%.2f"|format(pct) }}%</b> of the fund.
Your share is worth <b>{{ value|money }}</b> today, {{ "up" if pnl >= 0 else "down" }}
<b class="{{ 'pos' if pnl >= 0 else 'neg' }}">{{ (pnl if pnl >= 0 else -pnl)|money }} ({{ "%+.2f"|format(pnl_pct) }}%)</b>
since the pilot started on 14 Dec with {{ start_value|money }}.</p>
<p class="muted">This is paper trading (pretend money) to test the system. Profit or loss is shared in proportion to ownership.</p>
<div class="cards"><div class="card">Your share now<b>{{ value|money }}</b></div>
<div class="card">Your share at start<b>{{ start_value|money }}</b></div>
<div class="card">Your share of cash<b>{{ cash_share|money }}</b></div>
<div class="card">Whole fund<b>{{ p.equity|money }}</b></div></div>
<h2>Your share of the stocks we hold now</h2>
<table style="max-width:720px"><tr><th>Stock</th><th>Your share of its value</th><th>Gain / loss so far</th><th>Will be sold by</th></tr>
{% for x in rows %}<tr><td><b>{{ x.symbol }}</b></td><td>{{ x.value|money }}</td>
<td class="{{ 'pos' if (x.upnl or 0) >= 0 else 'neg' }}">{{ x.upnl|signed if x.upnl is not none else "n/a" }}</td><td>{{ x.deadline or "" }}</td></tr>
{% else %}<tr><td colspan="4" class="muted">No stocks held right now (all in cash).</td></tr>{% endfor %}</table>
<h2>Other families</h2><p class="fam">{% for g in fams %}{% if loop.index != n %}<a href="/family/{{ loop.index }}">{{ g.name }}</a> {% endif %}{% endfor %}</p>"""

NOT_FOUND = """<h1>Family not found</h1><p>There is no family number {{ n }}. Choose one of the 14 families:</p>
<p class="fam">{% for g in fams %}<a href="/family/{{ loop.index }}">{{ g.name }}</a> {% endfor %}</p>"""


class FamilyNotFound(LookupError):
    pass


def family_numbers(session: Session) -> range:
    return range(1, len(families(session)) + 1)


def family_share(session: Session, n: int, broker=None) -> dict:
    fams = families(session)
    if not 1 <= n <= len(fams):
        raise FamilyNotFound(n)
    f = fams[n - 1]
    p = portfolio(session, broker)
    pct = float(f.ownership_pct)
    share = pct / 100.0
    value, start_value = p["equity"] * share, p["start"] * share
    return dict(f=f, n=n, pct=pct, value=value, start_value=start_value, pnl=value - start_value,
                pnl_pct=(value / start_value - 1) * 100 if start_value else 0.0, cash_share=p["cash"] * share,
                rows=[dict(symbol=x["symbol"], value=x["value"] * share,
                           upnl=None if x["upnl"] is None else x["upnl"] * share, deadline=x["deadline"])
                      for x in p["positions"]], p=p, fams=fams)


def render_family(session: Session, n: int, broker=None, public: bool = False,
                  now: Optional[datetime] = None) -> str:
    """Raises FamilyNotFound for an unknown number (the router turns it into a friendly 404)."""
    data = family_share(session, n, broker)
    body = _env.from_string(FAMILY).render(**data)
    return _page(data["f"].name, "family", body, public, now)


def render_family_not_found(session: Session, n: Any, public: bool = False, now: Optional[datetime] = None) -> str:
    body = _env.from_string(NOT_FOUND).render(n=n, fams=families(session))
    return _page("Family not found", "family", body, public, now)


# ---------------------------------------------------------------- anand
ANAND = """<h1>Mr Anand view: summary</h1>
<div class="cards"><div class="card">Total value<b>{{ p.equity|money }}</b><span class="muted">started at {{ p.start|money }}</span></div>
<div class="card">Change<b class="{{ 'pos' if p.pnl >= 0 else 'neg' }}">{{ "%+.2f"|format(p.pnl_pct) }}%</b><span class="muted">{{ p.pnl|signed }}</span></div>
<div class="card">Trades done<b>{{ p.completed }} / {{ p.target }}</b><span class="muted">completed round trips · {{ p.open_n }} open now</span></div>
<div class="card">AI cost so far<b>{{ ai_total|money }}</b></div></div>
<h2>Best and worst trade</h2>
{% if basis == 'none' %}<p class="muted">No trades yet.</p>
{% else %}{% if basis == 'open' %}<p class="muted">No trade has been completed yet, so these are the best and worst positions we hold now (gain or loss so far).</p>{% endif %}
<table style="max-width:640px"><tr><th></th><th>Stock</th><th>Result</th></tr>
<tr><td>Best</td><td><b>{{ best.symbol }}</b></td><td class="{{ 'pos' if best.pct >= 0 else 'neg' }}">{{ "%+.2f"|format(best.pct) }}% ({{ best.money|signed }})</td></tr>
<tr><td>Worst</td><td><b>{{ worst.symbol }}</b></td><td class="{{ 'pos' if worst.pct >= 0 else 'neg' }}">{{ "%+.2f"|format(worst.pct) }}% ({{ worst.money|signed }})</td></tr></table>{% endif %}
<p class="muted">Every trade comes from a specific news event and is sold within 3 trading days. Paper money only.</p>"""


def best_worst(session: Session, p: dict) -> tuple[str, Optional[dict], Optional[dict]]:
    closed = [t for t in session.scalars(select(Trade).where(Trade.status == "closed"))
              if t.realized_pnl_pct is not None]
    if closed:
        rows = [dict(symbol=t.symbol, pct=float(t.realized_pnl_pct), money=float(t.realized_pnl or 0)) for t in closed]
        basis = "closed"
    else:
        rows = [dict(symbol=x["symbol"], pct=x["upct"], money=x["upnl"] or 0.0) for x in p["positions"]
                if x["upct"] is not None]
        basis = "open"
    if not rows:
        return "none", None, None
    rows.sort(key=lambda r: r["pct"])
    return basis, rows[-1], rows[0]


def render_anand(session: Session, broker=None, public: bool = False, now: Optional[datetime] = None) -> str:
    p = portfolio(session, broker)
    basis, best, worst = best_worst(session, p)
    body = _env.from_string(ANAND).render(p=p, basis=basis, best=best, worst=worst, ai_total=_ai_total(session))
    return _page("Mr Anand view", "anand", body, public, now)


# ---------------------------------------------------------------- all pages (for publishing)
def render_all(session: Session, broker=None, public: bool = True, now: Optional[datetime] = None) -> dict[str, str]:
    pages = {"index": render_index(session, broker, public, now),
             "karthik": render_karthik(session, broker, public, now),
             "anand": render_anand(session, broker, public, now)}
    for n in family_numbers(session):
        pages[f"family-{n}"] = render_family(session, n, broker, public, now)
    return pages
