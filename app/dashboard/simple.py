"""Very simple live dashboard (one page). Read-only: never places orders."""
from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from jinja2 import Environment, select_autoescape
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.analysis.llm import llm_spend_today
from app.config import get_settings
from app.models import EquitySnapshot, RunLog, Source, Trade
from app.rules import get_active_rules

IST, ET = ZoneInfo("Asia/Kolkata"), ZoneInfo("America/New_York")
_env = Environment(autoescape=select_autoescape(default=True))

PAGE = _env.from_string("""<!doctype html><html><head><meta charset="utf-8">
<meta http-equiv="refresh" content="60"><title>Anchorline Pilot</title>
<style>body{font-family:system-ui,Segoe UI,Arial;margin:24px;color:#1b1f24}h1{margin:0 0 4px}
.muted{color:#667}.cards{display:flex;gap:12px;flex-wrap:wrap;margin:16px 0}
.card{border:1px solid #dde;border-radius:8px;padding:12px 16px;min-width:150px}
.card b{display:block;font-size:22px}.pos{color:#11793a}.neg{color:#b42318}
table{border-collapse:collapse;width:100%;font-size:13px;margin-bottom:24px}
th,td{border-bottom:1px solid #eee;padding:6px 8px;text-align:left;vertical-align:top}
th{background:#f6f7f9}.reason{max-width:520px}.err{color:#b42318}.skip{color:#8a6d00}</style></head><body>
<h1>Anchorline Pilot</h1>
<div class="muted">Paper trading only · {{ mode }} · updated {{ now_ist }} IST / {{ now_et }} ET · {{ "public copy, updated every 2 minutes" if public else "refreshes every minute" }}</div>
<div class="cards">
<div class="card">Portfolio value<b>${{ "{:,.2f}".format(equity) }}</b></div>
<div class="card">Cash<b>${{ "{:,.2f}".format(cash) }}</b></div>
<div class="card">Profit / loss<b class="{{ 'pos' if pnl >= 0 else 'neg' }}">{{ "{:+,.2f}".format(pnl) }} ({{ "{:+.2f}".format(pnl_pct) }}%)</b></div>
<div class="card">Completed trades<b>{{ completed }} / {{ target }}</b><span class="muted">{{ open_n }} open</span></div>
<div class="card">AI cost today<b>${{ "{:.2f}".format(ai_cost) }}</b><span class="muted">limit ${{ "{:.2f}".format(ai_budget) }}</span></div>
</div>
{% if acct_error %}<p class="err">Live account unavailable ({{ acct_error }}); showing last snapshot.</p>{% endif %}
<h2>Trades</h2>
<table><tr><th>#</th><th>Stock</th><th>Status</th><th>Qty</th><th>Bought (IST)</th><th>Entry</th><th>Exit</th><th>P/L</th>
<th>Sell by</th><th>Source</th><th>Why we bought</th><th>News</th><th>Why we sold</th></tr>
{% for t in trades %}<tr><td>{{ t.id }}</td><td><b>{{ t.symbol }}</b></td><td>{{ t.status }}</td><td>{{ t.qty|int }}</td>
<td>{{ t.entry_ist }}</td><td>{{ t.entry }}</td><td>{{ t.exit }}</td>
<td class="{{ 'pos' if (t.pnl or 0) >= 0 else 'neg' }}">{{ t.pnl_txt }}</td><td>{{ t.deadline }}</td><td>{{ t.source }}</td>
<td class="reason">{{ t.reason }}</td><td><a href="{{ t.url }}" target="_blank" rel="noopener">news link</a></td>
<td class="reason">{{ t.exit_reason or "" }}</td></tr>
{% else %}<tr><td colspan="13" class="muted">No trades yet.</td></tr>{% endfor %}</table>
<h2>Recent log</h2>
<table><tr><th>Time (IST)</th><th>Job</th><th>Status</th><th>Message</th></tr>
{% for r in logs %}<tr><td>{{ r.ts }}</td><td>{{ r.job }}</td><td class="{{ 'err' if r.status=='error' else ('skip' if r.status in ('skipped','warning') else '') }}">{{ r.status }}</td><td>{{ r.msg }}</td></tr>{% endfor %}
</table></body></html>""")


def _ist(dt):
    return dt.astimezone(IST).strftime("%d %b %H:%M") if dt else ""


def render(session: Session, broker=None, public: bool = False) -> str:
    s = get_settings()
    rules = get_active_rules(session)
    now = datetime.now(timezone.utc)
    equity = cash = None
    acct_error = None
    if broker is not None:
        try:
            a = broker.get_account()
            equity, cash = a.equity, a.cash
        except Exception as e:  # noqa: BLE001
            acct_error = str(e)[:120]
    if equity is None:
        snap = session.scalars(select(EquitySnapshot).order_by(EquitySnapshot.ts.desc()).limit(1)).first()
        equity = float(snap.equity) if snap else rules.starting_equity
        cash = float(snap.cash) if snap else rules.starting_equity
    start = rules.starting_equity
    sources = {x.id: x.name for x in session.scalars(select(Source))}
    trades = []
    for t in session.scalars(select(Trade).order_by(Trade.id.desc())):
        pnl = float(t.realized_pnl) if t.realized_pnl is not None else None
        trades.append(dict(id=t.id, symbol=t.symbol, status=t.status, qty=float(t.qty or 0), entry_ist=_ist(t.entry_time),
                           entry=f"${float(t.entry_price):,.2f}" if t.entry_price else "",
                           exit=f"${float(t.exit_price):,.2f}" if t.exit_price else "", pnl=pnl,
                           pnl_txt=(f"{pnl:+,.2f} ({float(t.realized_pnl_pct):+.2f}%)" if pnl is not None else ""),
                           deadline=t.deadline_date or "", source=sources.get(t.source_id, ""),
                           reason=t.reason_text, url=t.news_url, exit_reason=t.exit_reason))
    logs = [dict(ts=_ist(r.ts), job=r.job, status=r.status, msg=(r.message or "")[:300])
            for r in session.scalars(select(RunLog).order_by(RunLog.id.desc()).limit(40))]
    completed = session.scalar(select(func.count()).select_from(Trade).where(Trade.status == "closed")) or 0
    open_n = session.scalar(select(func.count()).select_from(Trade).where(Trade.status.in_(("open", "pending")))) or 0
    from app.analysis.engine import daily_budget
    mode = ("LIVE paper orders" if (s.TRADING_ENABLED and not s.DRY_RUN) else
            "DRY RUN (no orders sent)" if s.DRY_RUN else "buying switched off")
    return PAGE.render(mode=mode, now_ist=now.astimezone(IST).strftime("%a %d %b %H:%M"),
                       now_et=now.astimezone(ET).strftime("%H:%M"), equity=equity, cash=cash, pnl=equity - start,
                       pnl_pct=(equity / start - 1) * 100 if start else 0, completed=completed,
                       target=rules.min_completed_trades_target, open_n=open_n, ai_cost=llm_spend_today(session, now),
                       ai_budget=daily_budget(s, rules), acct_error=acct_error, trades=trades, logs=logs,
                       public=public)
