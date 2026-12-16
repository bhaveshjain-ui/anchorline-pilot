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
from app.models import (CostLedger, EmailRecord, EquitySnapshot, Family, LearningLog, NewsItem, RuleSet, RunLog,
                        Signal, Source, Trade)
from app.rules import get_active_rules

IST, ET, UTC = ZoneInfo("Asia/Kolkata"), ZoneInfo("America/New_York"), timezone.utc
TARGET = 20
_env = Environment(autoescape=select_autoescape(default=True))

LAYOUT = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="refresh" content="60"><title>{{ title }} · Anchorline Pilot</title>
<script>(function(){try{var t=localStorage.getItem('al-theme')||(matchMedia('(prefers-color-scheme: dark)').matches?'dark':'light');document.documentElement.setAttribute('data-theme',t)}catch(e){}})();</script>
<style>
:root{--g:#00b386;--gd:#00916d;--r:#eb5b3c;--ink:#44475b;--ink2:#7c7e8c;--line:#e9e9eb;--bg:#f8f8f8;--card:#fff;--head:#1b1d2a;--hover:#fafafa;--avbg:#f0f1f6;--chipg:#e6f7f2;--chipr:#fdeeea;--shadow:rgba(0,0,0,.06);--glow1:rgba(0,179,134,.13);--glow2:rgba(83,103,255,.10);color-scheme:light}
:root[data-theme=dark]{--g:#1fd09d;--gd:#3ddcac;--r:#ff7a5c;--ink:#c9cbd6;--ink2:#8d90a0;--line:#2b2e3b;--bg:#121318;--card:#1b1d26;--head:#f1f2f6;--hover:#222532;--avbg:#262a3a;--chipg:rgba(31,208,157,.14);--chipr:rgba(255,122,92,.14);--shadow:rgba(0,0,0,.4);--glow1:rgba(31,208,157,.12);--glow2:rgba(83,103,255,.14);color-scheme:dark}
.theme{margin-left:12px;border:1px solid var(--line);background:var(--card);color:var(--ink);border-radius:999px;width:36px;height:36px;cursor:pointer;font-size:16px;flex:none}.theme:hover{border-color:var(--g)}
*{box-sizing:border-box}body{font-family:Inter,"Segoe UI",system-ui,-apple-system,Arial,sans-serif;margin:0;color:var(--ink);background:var(--bg);font-size:14px}
a{color:var(--gd)}header{background:var(--card);border-bottom:1px solid var(--line);position:sticky;top:0;z-index:5}
.bar{max-width:1200px;margin:0 auto;padding:0 24px;display:flex;align-items:center;gap:28px;height:64px}
.brand{display:flex;align-items:center;gap:10px;font-weight:700;font-size:18px;color:var(--head);text-decoration:none}
.logo{width:30px;height:30px;border-radius:50%;background:linear-gradient(135deg,var(--g),#5367ff);display:inline-block}
nav{display:flex;gap:6px;height:100%}nav a{display:flex;align-items:center;padding:0 12px;color:var(--ink2);text-decoration:none;font-weight:500;border-bottom:3px solid transparent}
nav a.on{color:var(--head);border-bottom-color:var(--g)}nav a:hover{color:var(--head)}
.tag{margin-left:auto;font-size:12px;color:var(--gd);background:var(--chipg);padding:5px 10px;border-radius:999px;white-space:nowrap}
main{max-width:1200px;margin:0 auto;padding:24px}
h1{margin:0 0 4px;font-size:24px;color:var(--head);font-weight:600}h2{margin:32px 0 12px;font-size:18px;color:var(--head);font-weight:600}
.muted{color:var(--ink2)}.small{font-size:12px}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:14px;margin:16px 0}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:16px 18px;color:var(--ink2);font-size:13px}
.card b{display:block;font-size:22px;margin:6px 0 2px;color:var(--head);font-weight:600}
.pos{color:var(--g)!important}.neg{color:var(--r)!important}
.tiles{display:grid;grid-template-columns:repeat(auto-fill,minmax(200px,1fr));gap:14px}
.tile{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:16px;transition:box-shadow .15s}
.tile:hover{box-shadow:0 4px 16px var(--shadow)}
.av{width:38px;height:38px;border-radius:10px;background:var(--avbg);color:#5367ff;font-weight:700;display:flex;align-items:center;justify-content:center;font-size:13px;margin-bottom:12px}
.tile .sym{font-weight:600;color:var(--head)}.tile .px{font-size:16px;font-weight:600;color:var(--head);margin-top:10px}
.chip{display:inline-block;font-size:12px;font-weight:600;padding:2px 8px;border-radius:6px;background:var(--chipg);color:var(--gd)}
.chip.neg{background:var(--chipr)}
.panel{background:var(--card);border:1px solid var(--line);border-radius:12px;overflow:hidden}
.scroll{overflow-x:auto}
table{border-collapse:collapse;width:100%;font-size:13px;background:var(--card)}
th,td{border-bottom:1px solid var(--line);padding:10px 12px;text-align:left;vertical-align:top}
th{color:var(--ink2);font-weight:500;font-size:12px;background:var(--card);white-space:nowrap}tr:last-child td{border-bottom:0}
tbody tr:hover td{background:var(--hover)}
.reason{max-width:480px;min-width:260px;line-height:1.45}table.wide{min-width:1100px}details summary{cursor:pointer;list-style:none}details summary::-webkit-details-marker{display:none}.more{color:var(--gd);font-weight:600;white-space:nowrap}details[open] summary{display:none}.err{color:var(--r)}.warn{color:#b7791f}.big{font-size:17px;line-height:1.7;color:var(--head)}
.links{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:14px}
.links a{display:block;padding:18px 20px;background:var(--card);border:1px solid var(--line);border-radius:12px;text-decoration:none;color:var(--head);font-weight:600}
.links a:hover{border-color:var(--g)}.links a span{display:block;font-weight:400;margin-top:4px}
.fam{display:flex;flex-wrap:wrap;gap:8px}.fam a{padding:7px 12px;background:var(--card);border:1px solid var(--line);border-radius:999px;text-decoration:none;color:var(--ink);font-size:13px}
.fam a:hover{border-color:var(--g);color:var(--gd)}
.chart{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:16px}
.hero{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:22px 24px}
.hero .v{font-size:34px;font-weight:600;color:var(--head);margin:6px 0}
progress{width:100%;height:8px;accent-color:var(--g)}
footer{max-width:1200px;margin:0 auto;padding:8px 24px 32px;font-size:12px;color:var(--ink2)}
@media(max-width:640px){.bar{gap:6px;padding:0 10px}.brand{font-size:0;gap:0}.logo{width:26px;height:26px}nav{gap:0;overflow-x:auto;min-width:0;flex:1}nav a{padding:0 7px;font-size:13px;white-space:nowrap}.tag{display:none}.theme{margin-left:4px;width:32px;height:32px}.cards{grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}.card{padding:12px;min-width:0}.card b{font-size:17px;overflow-wrap:anywhere}main{padding:16px 12px}.hero .v{font-size:28px}.tiles{grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}}
.ticker{position:relative;overflow:hidden;border-top:1px solid var(--line);background:var(--card);white-space:nowrap;font-size:13px}
.ticker .track{display:inline-flex;animation:tick var(--tick-s,40s) linear infinite}.ticker:hover .track{animation-play-state:paused}
.ticker .run{display:inline-flex}.tk{display:inline-flex;align-items:center;gap:6px;padding:8px 22px;border-right:1px solid var(--line);color:var(--ink)}
.tlabel{position:absolute;left:0;top:0;bottom:0;z-index:1;display:flex;align-items:center;padding:0 12px;background:var(--card);border-right:1px solid var(--line);font-weight:600;font-size:12px;color:var(--ink2)}
.tk b{color:var(--head);font-weight:600}.tk i{font-style:normal;font-size:11px;color:var(--ink2)}
.tk .up{color:var(--g);font-weight:600}.tk .down{color:var(--r);font-weight:600}
@keyframes tick{from{transform:translateX(0)}to{transform:translateX(-50%)}}
@media(prefers-reduced-motion:reduce){.ticker{overflow-x:auto}.ticker .track{animation:none}}
.eyebrow{display:inline-flex;align-items:center;gap:8px;font-size:12px;font-weight:600;color:var(--gd);background:var(--chipg);padding:6px 12px;border-radius:999px;margin-bottom:18px}.pulse{width:8px;height:8px;border-radius:50%;background:var(--g);box-shadow:0 0 0 0 rgba(0,179,134,.6);animation:pulse 2s infinite}@keyframes pulse{70%{box-shadow:0 0 0 8px rgba(0,179,134,0)}100%{box-shadow:0 0 0 0 rgba(0,179,134,0)}}.hero2{position:relative;display:grid;grid-template-columns:1.25fr .9fr;gap:40px;align-items:center;padding:36px 0 18px}.hero2:before{content:'';position:absolute;inset:-40px -200px auto -200px;height:460px;z-index:-1;pointer-events:none;background:radial-gradient(600px 260px at 20% 20%,var(--glow1),transparent 70%),radial-gradient(500px 260px at 85% 40%,var(--glow2),transparent 70%)}h1.big{font-size:48px;line-height:1.08;letter-spacing:-1px;margin:0 0 18px;font-weight:700}.grad{background:linear-gradient(90deg,#00b386,#5367ff);-webkit-background-clip:text;background-clip:text;color:transparent}.lead{font-size:17px;line-height:1.65;color:var(--ink);margin:0 0 22px;max-width:640px}.cta{display:flex;gap:12px;flex-wrap:wrap;margin-bottom:16px}.btn{display:inline-flex;align-items:center;padding:12px 20px;border-radius:10px;font-weight:600;font-size:14px;text-decoration:none;transition:transform .15s,box-shadow .15s}.btn.primary{background:var(--g);color:#fff;box-shadow:0 6px 18px rgba(0,179,134,.28)}.btn.primary:hover{transform:translateY(-1px);box-shadow:0 10px 24px rgba(0,179,134,.35)}.btn.ghost{border:1px solid var(--line);color:var(--head);background:var(--card)}.btn.ghost:hover{border-color:var(--g)}.live-card{background:var(--card);border:1px solid var(--line);border-radius:18px;padding:22px;box-shadow:0 20px 50px var(--shadow);color:var(--g)}.lc-top{display:flex;justify-content:space-between;align-items:center}.live-dot{font-size:11px;font-weight:700;color:var(--g);letter-spacing:.5px}.live-dot:before{content:'● ';animation:blink 1.6s infinite}@keyframes blink{50%{opacity:.3}}.lc-value{font-size:36px;font-weight:700;color:var(--head);margin:6px 0 10px;letter-spacing:-.5px}.lc-chips{display:flex;gap:8px;flex-wrap:wrap}.spark{width:100%;height:96px;margin:14px 0 6px;display:block}.lc-rows{display:grid;grid-template-columns:repeat(3,1fr);gap:10px;border-top:1px solid var(--line);padding-top:14px}.lc-rows span{display:block;font-size:12px;color:var(--ink2)}.lc-rows b{color:var(--head);font-size:15px}.chip.hold{background:var(--avbg);color:#5367ff}.stats{display:grid;grid-template-columns:repeat(4,1fr);gap:1px;background:var(--line);border:1px solid var(--line);border-radius:16px;overflow:hidden;margin:26px 0 8px}.stats>div{background:var(--card);padding:20px 22px}.stats b{display:block;font-size:30px;font-weight:700;color:var(--head);letter-spacing:-.5px}.stats span{font-size:13px;color:var(--ink2)}.stats progress{margin-top:10px}h2.sec{font-size:22px;margin:44px 0 16px;letter-spacing:-.3px}.how{display:grid;grid-template-columns:repeat(4,1fr);gap:14px}.step{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:20px;color:var(--ink2);font-size:13px;line-height:1.55;transition:transform .15s,box-shadow .15s}.step:hover,.story:hover,.links a:hover{transform:translateY(-3px);box-shadow:0 12px 28px var(--shadow)}.step b{display:block;color:var(--head);font-size:16px;margin:12px 0 6px}.step .n{display:inline-flex;width:40px;height:40px;border-radius:12px;align-items:center;justify-content:center;background:var(--chipg);font-size:20px}.feed{display:grid;grid-template-columns:repeat(3,1fr);gap:14px}.story{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:18px;display:flex;flex-direction:column;gap:10px;transition:transform .15s,box-shadow .15s}.story-top{display:flex;align-items:center;gap:10px}.story-top .chip{margin-left:auto}.story-top b{color:var(--head)}.story h3{margin:0;font-size:15px;line-height:1.4;color:var(--head);font-weight:600}.story p{margin:0;font-size:13px;line-height:1.55;color:var(--ink2);flex:1}.read{font-size:13px;font-weight:600;text-decoration:none;color:var(--gd)}.read:hover{text-decoration:underline}.links a{transition:transform .15s,box-shadow .15s}html,body{overflow-x:clip}main{overflow-x:clip}.fade{animation:fadeUp .6s ease both}.stats.fade{animation-delay:.1s}.how.fade{animation-delay:.2s}@keyframes fadeUp{from{transform:translateY(10px)}to{transform:none}}.phead{position:relative;padding:30px 0 6px}.phead:before{content:'';position:absolute;inset:-40px -200px auto -200px;height:360px;z-index:-1;pointer-events:none;background:radial-gradient(520px 220px at 15% 20%,var(--glow1),transparent 70%),radial-gradient(460px 220px at 80% 30%,var(--glow2),transparent 70%)}h1.big2{font-size:40px;line-height:1.1;letter-spacing:-1px;margin:0 0 12px;font-weight:700}.jump{display:flex;flex-wrap:wrap;gap:8px;margin-top:6px}.jump a{padding:7px 14px;border-radius:999px;border:1px solid var(--line);background:var(--card);color:var(--ink);text-decoration:none;font-size:13px;font-weight:500;transition:border-color .15s,color .15s}.jump a:hover{border-color:var(--g);color:var(--gd)}html{scroll-behavior:smooth}[id]{scroll-margin-top:110px}.kpis{display:grid;grid-template-columns:repeat(5,1fr);gap:14px;margin:24px 0 4px}.kpi{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:18px;display:flex;flex-direction:column;gap:4px;transition:transform .15s,box-shadow .15s}.kpi:hover,.tcard:hover,.ecard:hover{transform:translateY(-3px);box-shadow:0 12px 28px var(--shadow)}.kpi .ico{width:36px;height:36px;border-radius:10px;background:var(--chipg);display:inline-flex;align-items:center;justify-content:center;font-size:18px;margin-bottom:6px}.kpi .lbl{font-size:12px;color:var(--ink2)}.kpi b{font-size:24px;color:var(--head);font-weight:700;letter-spacing:-.4px}.kpi .sub{font-size:12px;color:var(--ink2)}.count{display:inline-flex;min-width:26px;height:26px;padding:0 8px;border-radius:999px;background:var(--avbg);color:#5367ff;font-size:13px;align-items:center;justify-content:center;vertical-align:middle;margin-left:6px}.card2{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:18px}.tcards{display:grid;grid-template-columns:repeat(2,1fr);gap:14px}.tcard{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:18px;display:flex;flex-direction:column;gap:14px;transition:transform .15s,box-shadow .15s}.tc-top{display:flex;align-items:center;gap:12px}.tsym{font-size:17px;color:var(--head)}.tc-top .pill{margin-left:auto}.pill{display:inline-block;font-size:11px;font-weight:700;padding:4px 10px;border-radius:999px;text-transform:uppercase;letter-spacing:.3px;background:var(--avbg);color:var(--ink)}.pill.st-open{background:var(--avbg);color:#5367ff}.pill.st-closed{background:var(--chipg);color:var(--gd)}.pill.st-cancelled,.pill.bad{background:var(--chipr);color:var(--r)}.pill.ok{background:var(--chipg);color:var(--gd)}.pill.k-rule_change{background:var(--avbg);color:#5367ff}.pill.k-question{background:var(--chipg);color:var(--gd)}.pill.k-suspicious{background:var(--chipr);color:var(--r)}.tc-nums{display:grid;grid-template-columns:repeat(3,1fr);gap:10px 14px;padding:12px 14px;background:var(--bg);border-radius:12px}.tc-nums span{display:block;font-size:11px;color:var(--ink2)}.tc-nums b{font-size:14px;color:var(--head);font-weight:600}.why{font-size:13px;line-height:1.6;color:var(--ink)}.why p{margin:4px 0 0}.why details{margin-top:4px}.tag2{display:inline-block;font-size:11px;font-weight:700;text-transform:uppercase;letter-spacing:.4px;color:var(--ink2)}.why.sold{border-left:3px solid var(--g);padding-left:10px}.two{display:grid;grid-template-columns:1fr 1fr;gap:20px}.bar-row{display:grid;grid-template-columns:96px 1fr 70px;align-items:center;gap:12px;padding:7px 0;font-size:13px}.bar-row b{text-align:right;color:var(--head)}.cbar{height:10px;border-radius:6px;background:var(--bg);overflow:hidden}.cbar i{display:block;height:100%;border-radius:6px;background:linear-gradient(90deg,#00b386,#5367ff)}.bar-total{display:flex;justify-content:space-between;border-top:1px solid var(--line);margin-top:8px;padding-top:10px;font-size:14px}.bar-total b{color:var(--head)}.src{padding:8px 0}.src-top{display:flex;align-items:baseline;gap:10px;flex-wrap:wrap;font-size:13px}.src-top b{color:var(--head)}.tv{margin-left:auto;font-weight:700;color:var(--head)}.meter{display:block;height:8px;border-radius:6px;background:var(--bg);margin-top:6px;overflow:hidden}.meter i{display:block;height:100%;background:var(--g);border-radius:6px}.learn{border-top:1px solid var(--line);margin-top:10px;padding-top:10px;font-size:12px;color:var(--ink2);display:grid;gap:4px}.ecards{display:grid;grid-template-columns:repeat(2,1fr);gap:14px}.ecard{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:16px;transition:transform .15s,box-shadow .15s}.ec-top{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-bottom:10px}.ec-top .muted{margin-left:auto}.esub{color:var(--head);font-size:15px}.ecard p{font-size:13px;line-height:1.55;color:var(--ink);margin:8px 0 0}.timeline{border-left:2px solid var(--line);margin-left:8px;padding-left:22px;display:grid;gap:18px}.tl{position:relative}.tl .dot{position:absolute;left:-30px;top:3px;width:14px;height:14px;border-radius:50%;background:var(--card);border:2px solid var(--ink2)}.tl.on .dot{border-color:var(--g);background:var(--g)}.tl b{color:var(--head)}.tl p{margin:4px 0 0;font-size:13px;color:var(--ink);line-height:1.55}.sdot{display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:6px;background:var(--g)}.sdot.err{background:var(--r)}.sdot.warn{background:#e9a23b}td.nowrap{white-space:nowrap}table.log td{font-size:12px}@media(max-width:980px){.kpis{grid-template-columns:repeat(2,1fr)}.tcards,.ecards,.two{grid-template-columns:1fr}}@media(max-width:640px){h1.big2{font-size:30px}.tc-nums{grid-template-columns:repeat(2,1fr)}.kpi b{font-size:20px}}@media(max-width:980px){.hero2{grid-template-columns:1fr}.how,.feed{grid-template-columns:repeat(2,1fr)}.stats{grid-template-columns:repeat(2,1fr)}}@media(max-width:640px){h1.big{font-size:32px}.lead{font-size:15px}.how,.feed{grid-template-columns:1fr}.lc-value{font-size:30px}.stats b{font-size:24px}}@media(prefers-reduced-motion:reduce){.fade,.pulse,.live-dot:before{animation:none}.step,.story,.btn{transition:none}}
</style></head><body>
<header><div class="bar"><a class="brand" href="/"><span class="logo"></span>Anchorline</a>
<nav><a href="/" class="{{ 'on' if nav=='index' }}">Home</a><a href="/karthik" class="{{ 'on' if nav=='karthik' }}">Karthik</a>
<a href="/family/1" class="{{ 'on' if nav=='family' }}">Family</a><a href="/anand" class="{{ 'on' if nav=='anand' }}">Mr Anand</a></nav>
<span class="tag">Paper trading only · pretend money</span><button class="theme" id="themeBtn" type="button" aria-label="Switch light or dark mode" title="Light / dark mode">◐</button></div>
{% if ticker %}<div class="ticker" role="marquee" aria-label="Today's change: our stocks, the portfolio and the S&amp;P 500"><span class="tlabel">Today</span><div class="track">
{% for copy in [1, 2] %}<div class="run"{% if copy == 2 %} aria-hidden="true"{% endif %}>{% for t in ticker %}<span class="tk"><b>{{ t.sym }}</b> {{ t.price|money }}
<span class="{{ 'up' if t.pct >= 0 else 'down' }}">{{ '▲' if t.pct >= 0 else '▼' }} {{ '%+.2f'|format(t.pct) }}%</span></span>{% endfor %}</div>{% endfor %}
</div></div>{% endif %}</header>
<main>{{ body }}</main>
<footer>Updated {{ now_ist }} IST / {{ now_et }} ET · {{ mode }} ·
{{ "public copy, refreshed every 2 minutes" if public else "live page, refreshes every minute" }}</footer>
<script>(function(){var b=document.getElementById('themeBtn');if(!b)return;b.onclick=function(){var r=document.documentElement,t=r.getAttribute('data-theme')==='dark'?'light':'dark';r.setAttribute('data-theme',t);try{localStorage.setItem('al-theme',t)}catch(e){}if(window.Chart){for(var k in Chart.instances){Chart.instances[k].update()}}};})();</script></body></html>"""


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
    prev_close: dict[str, float] = {}
    last_equity = None
    if broker is not None:
        try:
            a = broker.get_account()
            equity, cash, where = float(a.equity), float(a.cash), "live"
            last_equity = getattr(a, "last_equity", None)
        except Exception:  # noqa: BLE001 - dashboard must render without the broker
            pass
        try:
            for p in broker.get_positions():
                if p.current_price:
                    prices[p.symbol.upper()] = float(p.current_price)
                if getattr(p, "lastday_price", None):
                    prev_close[p.symbol.upper()] = float(p.lastday_price)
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
        prev = prev_close.get(t.symbol.upper())
        day_pct = round((px / prev - 1) * 100, 2) + 0.0 if (px is not None and prev) else None
        positions.append(dict(symbol=t.symbol, qty=qty, entry=entry, price=px, value=(px or 0) * qty, day_pct=day_pct,
                              upnl=upnl, upct=upct, deadline=t.deadline_date, priced=t.symbol.upper() in prices))
    completed = session.scalar(select(func.count()).select_from(Trade).where(Trade.status == "closed")) or 0
    return dict(equity=equity, cash=cash, start=start, pnl=equity - start,
                pnl_pct=round((equity / start - 1) * 100, 2) + 0.0 if start else 0.0, where=where, positions=positions,
                day_pct=round((equity / float(last_equity) - 1) * 100, 2) + 0.0 if last_equity else None,
                completed=completed, open_n=len(open_trades), target=rules.min_completed_trades_target or TARGET,
                rules=rules)


def _mode() -> str:
    s = get_settings()
    return ("LIVE paper orders" if (s.TRADING_ENABLED and not s.DRY_RUN) else
            "DRY RUN (no orders sent)" if s.DRY_RUN else "buying switched off")


def ticker_items(session: Session, p: dict) -> list[dict]:
    """Moving ticker tape, like an exchange: price and today's change (vs the previous market close)."""
    items = []
    if p.get("day_pct") is not None:
        items.append(dict(sym="PORTFOLIO", price=p["equity"], pct=p["day_pct"]))
    for x in p["positions"]:
        if x["price"] is not None and x.get("day_pct") is not None:
            items.append(dict(sym=x["symbol"], price=x["price"], pct=x["day_pct"]))
    spy = _spy_day(session)
    if spy:
        items.append(dict(sym="S&P 500 (SPY)", price=spy[0], pct=spy[1]))
    return items


def _spy_day(session: Session) -> Optional[tuple]:
    """Latest SPY price and its change vs the last snapshot of the previous US trading day."""
    last = session.scalars(select(EquitySnapshot).where(EquitySnapshot.spy_price.is_not(None))
                           .order_by(EquitySnapshot.ts.desc()).limit(1)).first()
    if last is None:
        return None
    day = last.ts.astimezone(ET).date()
    start_of_day = datetime(day.year, day.month, day.day, tzinfo=ET).astimezone(UTC)
    prev = session.scalars(select(EquitySnapshot).where(EquitySnapshot.spy_price.is_not(None),
                                                        EquitySnapshot.ts < start_of_day)
                           .order_by(EquitySnapshot.ts.desc()).limit(1)).first()
    if prev is None or not float(prev.spy_price):
        return None
    return float(last.spy_price), round((float(last.spy_price) / float(prev.spy_price) - 1) * 100, 2) + 0.0


def _page(title: str, nav: str, body: str, public: bool, now: Optional[datetime],
          ticker: Optional[list] = None) -> str:
    now = now or datetime.now(UTC)
    return _env.from_string(LAYOUT).render(title=title, nav=nav, body=Markup(body), public=public, mode=_mode(),
                                           ticker=ticker or [],
                                           now_ist=now.astimezone(IST).strftime("%a %d %b %H:%M"),
                                           now_et=now.astimezone(ET).strftime("%H:%M"))


def families(session: Session) -> list[Family]:
    return list(session.scalars(select(Family).order_by(Family.id)))


def _ai_total(session: Session) -> float:
    return float(session.scalar(select(func.coalesce(func.sum(CostLedger.usd), 0))) or 0)


# ---------------------------------------------------------------- index
INDEX = """{% macro tiles(positions) %}<div class="tiles">{% for x in positions %}<div class="tile">
<div class="av">{{ x.symbol[:2] }}</div><div class="sym">{{ x.symbol }}</div>
<div class="muted small">{{ "%g"|format(x.qty) }} shares · sell by {{ x.deadline or "n/a" }}</div>
<div class="px">{{ x.price|money if x.price is not none else "n/a" }}</div>
{% if x.upct is not none %}<span class="chip {{ '' if x.upct >= 0 else 'neg' }}">{{ "%+.2f"|format(x.upct) }}%</span>
<span class="small {{ 'pos' if (x.upnl or 0) >= 0 else 'neg' }}">{{ x.upnl|signed }}</span>{% endif %}
</div>{% else %}<p class="muted">No stocks held right now (all in cash).</p>{% endfor %}</div>{% endmacro %}
<section class="hero2 fade">
<div class="hero-copy">
<span class="eyebrow"><span class="pulse"></span>Live paper-trading pilot · Anchorline Capital</span>
<h1 class="big">Every trade starts with a <span class="grad">news story</span>.</h1>
<p class="lead">Our system reads company news and official filings as they come out, buys only when a specific
event gives a clear, checkable reason, and sells within days. No hunches, no tips, no hype: each position links to
the story behind it and explains why we bought it, in plain words.</p>
<div class="cta"><a class="btn primary" href="/karthik">See every trade and why →</a>
<a class="btn ghost" href="/family/1">View a family's share</a></div>
<p class="muted small">$100,000 pretend money in an Alpaca paper account · 14–18 Dec 2026 · no real money at risk</p>
</div>
<div class="live-card">
<div class="lc-top"><span class="muted small">Portfolio value</span><span class="live-dot">LIVE</span></div>
<div class="lc-value">{{ p.equity|money }}</div>
<div class="lc-chips"><span class="chip {{ '' if p.pnl >= 0 else 'neg' }}">{{ '▲' if p.pnl >= 0 else '▼' }} {{ "%+.2f"|format(p.pnl_pct) }}% since start</span>
{% if p.day_pct is not none %}<span class="chip {{ '' if p.day_pct >= 0 else 'neg' }}">{{ "%+.2f"|format(p.day_pct) }}% today</span>{% endif %}</div>
{% if spark %}<svg class="spark" viewBox="0 0 300 90" preserveAspectRatio="none" aria-label="Portfolio value over the pilot">
<defs><linearGradient id="sg" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="currentColor" stop-opacity=".28"/><stop offset="1" stop-color="currentColor" stop-opacity="0"/></linearGradient></defs>
<path d="{{ spark.area }}" fill="url(#sg)"/><path d="{{ spark.line }}" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linejoin="round" stroke-linecap="round"/></svg>{% endif %}
<div class="lc-rows"><div><span>Cash</span><b>{{ p.cash|money }}</b></div>
<div><span>Invested</span><b>{{ (p.equity - p.cash)|money }}</b></div>
<div><span>Stocks held</span><b>{{ p.open_n }}</b></div></div>
</div></section>
<section class="stats fade">
<div><b>{{ "{:,}".format(stats.news) }}</b><span>news stories and filings read</span></div>
<div><b>{{ "{:,}".format(stats.ideas) }}</b><span>ideas checked by the AI</span></div>
<div><b>{{ stats.trades }}</b><span>trades placed, each with a reason</span></div>
<div><b>{{ p.completed }} / {{ p.target }}</b><span>round trips completed</span><progress value="{{ p.completed }}" max="{{ p.target }}"></progress></div>
</section>
<h2 class="sec">How it works</h2>
<div class="how fade">
<div class="step"><span class="n">📰</span><b>News first</b>Every buy comes from one real news event or filing, with the link and a written reason you can check.</div>
<div class="step"><span class="n">⏱</span><b>In and out in {{ p.rules.max_holding_trading_days }} days</b>We trade the reaction to the news, so every stock is sold within {{ p.rules.max_holding_trading_days }} trading days.</div>
<div class="step"><span class="n">🛡</span><b>Safety before profit</b>At most {{ "%g"|format(p.rules.max_position_pct) }}% of the money in one stock, cash only: no borrowing, no short selling, no options.</div>
<div class="step"><span class="n">🧠</span><b>Learns who to trust</b>After each sale we check how the news source did and trust good sources more, weak ones less.</div></div>
<h2 class="sec">Latest news we acted on</h2>
<div class="feed">{% for t in feed %}<article class="story">
<div class="story-top"><div class="av">{{ t.symbol[:2] }}</div><div><b>{{ t.symbol }}</b><div class="muted small">{{ t.when }} · {{ t.source }}</div></div>
<span class="chip {{ t.chip_cls }}">{{ t.chip }}</span></div>
{% if t.headline %}<h3>{{ t.headline }}</h3>{% endif %}
<p>{{ t.reason }}</p>
<a class="read" href="{{ t.url }}" target="_blank" rel="noopener">Read the story ↗</a></article>
{% else %}<p class="muted">No trades yet: the system is waiting for news worth acting on.</p>{% endfor %}</div>
<h2 class="sec">Stocks we hold now</h2>{{ tiles(p.positions) }}
<h2 class="sec">Choose a view</h2>
<div class="links"><a href="/karthik">Karthik view<span class="muted">every trade, reasons, links, costs, emails</span></a>
<a href="/family/1">Family view<span class="muted">one family's share (Family 1 example)</span></a>
<a href="/anand">Mr Anand view<span class="muted">one-page summary</span></a></div>
<h2 class="sec">All 14 families</h2><p class="fam">{% for f in fams %}<a href="/family/{{ loop.index }}">{{ f.name }}</a> {% endfor %}</p>"""


def _spark(session: Session) -> Optional[dict]:
    """Small inline SVG line of portfolio value over the pilot (no chart library needed)."""
    vals = [float(v) for v in session.scalars(select(EquitySnapshot.equity).order_by(EquitySnapshot.ts))]
    if len(vals) < 2:
        return None
    step = max(1, len(vals) // 80)
    vals = vals[::step] + ([vals[-1]] if (len(vals) - 1) % step else [])
    lo, hi = min(vals), max(vals)
    span = (hi - lo) or 1.0
    pts = [(i * 300 / (len(vals) - 1), 82 - (v - lo) / span * 72) for i, v in enumerate(vals)]
    line = "M" + " L".join(f"{x:.1f},{y:.1f}" for x, y in pts)
    return dict(line=line, area=f"{line} L300,90 L0,90 Z")


def _feed(session: Session, limit: int = 6) -> list[dict]:
    """The most recent trades with the news headline, our reason, source and outcome."""
    rows = []
    trades = session.scalars(select(Trade).where(Trade.status.in_(("open", "closed")))
                             .order_by(Trade.entry_time.desc(), Trade.id.desc()).limit(limit))
    for t in trades:
        sig = session.get(Signal, t.signal_id) if t.signal_id else None
        headline = sig.news_item.headline if (sig is not None and sig.news_item is not None) else None
        src = session.get(Source, t.source_id) if t.source_id else None
        if t.status == "closed" and t.realized_pnl_pct is not None:
            chip, cls = f"Sold {t.realized_pnl_pct:+.2f}%", "" if t.realized_pnl_pct >= 0 else "neg"
        else:
            chip, cls = "Holding", "hold"
        reason = (t.reason_text or "").strip()
        rows.append(dict(symbol=t.symbol, headline=(headline or "")[:140] or None,
                         reason=reason if len(reason) <= 220 else reason[:217].rsplit(" ", 1)[0] + "…",
                         url=t.news_url, source=src.name if src else "news", chip=chip, chip_cls=cls,
                         when=_ist(t.entry_time, "%a %d %b, %H:%M IST") if t.entry_time else ""))
    return rows


def render_index(session: Session, broker=None, public: bool = False, now: Optional[datetime] = None) -> str:
    p = portfolio(session, broker)
    stats = dict(news=session.scalar(select(func.count()).select_from(NewsItem)) or 0,
                 ideas=session.scalar(select(func.count()).select_from(Signal)) or 0,
                 trades=session.scalar(select(func.count()).select_from(Trade)
                                       .where(Trade.status.in_(("open", "closed")))) or 0)
    body = _env.from_string(INDEX).render(p=p, fams=families(session), stats=stats, spark=_spark(session),
                                          feed=_feed(session))
    return _page("Home", "index", body, public, now, ticker_items(session, p))


# ---------------------------------------------------------------- karthik
KARTHIK = """{% macro tiles(positions) %}<div class="tiles">{% for x in positions %}<div class="tile">
<div class="av">{{ x.symbol[:2] }}</div><div class="sym">{{ x.symbol }}</div>
<div class="muted small">{{ "%g"|format(x.qty) }} shares · sell by {{ x.deadline or "n/a" }}</div>
<div class="px">{{ x.price|money if x.price is not none else "n/a" }}</div>
{% if x.upct is not none %}<span class="chip {{ '' if x.upct >= 0 else 'neg' }}">{{ "%+.2f"|format(x.upct) }}%</span>
<span class="small {{ 'pos' if (x.upnl or 0) >= 0 else 'neg' }}">{{ x.upnl|signed }}</span>{% endif %}
</div>{% else %}<p class="muted">No stocks held right now (all in cash).</p>{% endfor %}</div>{% endmacro %}
<section class="phead fade"><span class="eyebrow"><span class="pulse"></span>Investment head's desk</span>
<h1 class="big2">Karthik view</h1>
<p class="lead">Every trade with the news behind it, why we bought, why we sold, what the AI cost, which emails
came in and what we did about them.</p>
<nav class="jump"><a href="#holdings">Holdings</a><a href="#chart">Performance</a><a href="#trades">Trades</a><a href="#costs">AI cost</a>
<a href="#emails">Emails</a><a href="#rules">Rules</a><a href="#sources">Source trust</a><a href="#log">System log</a></nav></section>
<div class="kpis fade">
<div class="kpi"><span class="ico">💼</span><span class="lbl">Portfolio value</span><b>{{ p.equity|money }}</b>
<span class="sub">{{ "live from Alpaca" if p.where=='live' else "last snapshot" }}{% if p.day_pct is not none %} · <span class="{{ 'pos' if p.day_pct >= 0 else 'neg' }}">{{ "%+.2f"|format(p.day_pct) }}% today</span>{% endif %}</span></div>
<div class="kpi"><span class="ico">💵</span><span class="lbl">Cash</span><b>{{ p.cash|money }}</b><span class="sub">invested {{ (p.equity - p.cash)|money }}</span></div>
<div class="kpi"><span class="ico">📈</span><span class="lbl">Profit / loss</span><b class="{{ 'pos' if p.pnl >= 0 else 'neg' }}">{{ p.pnl|signed }}</b>
<span class="sub {{ 'pos' if p.pnl >= 0 else 'neg' }}">{{ "%+.2f"|format(p.pnl_pct) }}% since start</span></div>
<div class="kpi"><span class="ico">🔁</span><span class="lbl">Completed round trips</span><b>{{ p.completed }} / {{ p.target }}</b>
<progress value="{{ p.completed }}" max="{{ p.target }}"></progress><span class="sub">{{ p.open_n }} open now</span></div>
<div class="kpi"><span class="ico">🤖</span><span class="lbl">AI cost total</span><b>{{ ai_total|money }}</b><span class="sub">today {{ ai_today|money }}</span></div></div>

<h2 class="sec" id="holdings">Holdings <span class="count">{{ p.open_n }}</span></h2>{{ tiles(p.positions) }}

<h2 class="sec" id="chart">Portfolio value vs the S&amp;P 500</h2>
<div class="chart card2">{% if chart.labels %}<canvas id="eq" height="110"></canvas>{% else %}<p class="muted">No snapshots yet.</p>{% endif %}</div>

<h2 class="sec" id="trades">Trades <span class="count">{{ trades|length }}</span></h2>
<div class="tcards">{% for t in trades %}<article class="tcard">
<div class="tc-top"><div class="av">{{ t.symbol[:2] }}</div><div><b class="tsym">{{ t.symbol }}</b><div class="muted small">Trade #{{ t.id }} · bought {{ t.entry_ist }} IST</div></div>
<span class="pill st-{{ t.status }}">{{ t.status }}</span></div>
<div class="tc-nums"><div><span>Shares</span><b>{{ "%g"|format(t.qty) }}</b></div>
<div><span>Entry</span><b>{{ t.entry|money if t.entry is not none else "–" }}</b></div>
<div><span>Exit / now</span><b>{{ t.exit_txt or "–" }}</b></div>
<div><span>Profit / loss</span><b class="{{ 'pos' if (t.pnl or 0) >= 0 else 'neg' }}">{{ t.pnl_txt or "–" }}</b></div>
<div><span>Sell by</span><b>{{ t.deadline or "–" }}</b></div>
<div><span>Source</span><b>{{ t.source or "–" }}</b></div></div>
<div class="why"><span class="tag2">Why we bought</span>
{% if t.reason and t.reason|length > 220 %}<details><summary>{{ t.reason[:210] }}… <span class="more">Read more</span></summary>{{ t.reason }}</details>{% else %}<p>{{ t.reason }}</p>{% endif %}</div>
{% if t.exit_reason %}<div class="why sold"><span class="tag2">Why we sold</span><p>{{ t.exit_reason }}</p></div>{% endif %}
{% if t.url %}<a class="read" href="{{ t.url }}" target="_blank" rel="noopener noreferrer">Read the news story ↗</a>{% endif %}
</article>{% else %}<p class="muted">No trades yet.</p>{% endfor %}</div>

<div class="two">
<section><h2 class="sec" id="costs">AI running cost per day</h2>
<div class="card2">{% for d, usd in costs %}<div class="bar-row"><span class="d">{{ d }}</span>
<span class="cbar"><i style="width:{{ (100 * usd / cost_max) if cost_max else 0 }}%"></i></span><b>{{ usd|money }}</b></div>
{% else %}<p class="muted">No AI cost yet.</p>{% endfor %}
<div class="bar-total"><span>Total</span><b>{{ ai_total|money }}</b></div></div></section>
<section><h2 class="sec" id="sources">Source trust <span class="muted small">learned from closed trades</span></h2>
<div class="card2">{% for s in sources %}<div class="src"><div class="src-top"><b>{{ s.name }}</b>
<span class="muted small">{{ s.wins }} wins · {{ s.losses }} losses · {{ s.neutrals }} neutral{% if not s.active %} · off{% endif %}</span>
<span class="tv">{{ "%.2f"|format(s.trust_score) }}</span></div>
<span class="meter"><i style="width:{{ (s.trust_score * 100)|round(0) }}%"></i></span></div>{% endfor %}
{% if learning %}<div class="learn">{% for l in learning %}<div>{{ l.ts }} · <b>{{ l.source }}</b>: {{ "%.2f"|format(l.old) }} → {{ "%.2f"|format(l.new) }} · {{ l.why }}</div>{% endfor %}</div>{% endif %}
</div></section></div>

<h2 class="sec" id="emails">Emails received and what we did</h2>
<div class="ecards">{% for e in emails %}<article class="ecard">
<div class="ec-top"><span class="pill k-{{ e.kind|lower }}">{{ e.kind or "EMAIL" }}</span>
<span class="pill {{ 'ok' if e.auth else 'bad' }}">{{ "✓ sender verified" if e.auth else "✗ not verified" }}</span><span class="muted small">{{ e.ts }} IST</span></div>
<b class="esub">{{ e.subject }}</b><div class="muted small">from {{ e.frm }}</div>
<p>{{ e.action }}</p></article>
{% else %}<p class="muted">No emails received yet.</p>{% endfor %}</div>

<h2 class="sec" id="rules">Rule changes</h2>
<div class="timeline">{% for r in rule_rows %}<div class="tl {{ 'on' if r.active }}"><span class="dot"></span>
<div><b>v{{ r.version }}</b>{% if r.active %} <span class="pill ok">active</span>{% endif %} <span class="muted small">{{ r.ts }} IST</span>
<p>{{ r.change }}</p></div></div>{% endfor %}</div>

<h2 class="sec" id="log">Recent system log</h2>
<div class="panel scroll"><table class="log"><tr><th>Time (IST)</th><th>Job</th><th>Status</th><th>Message</th></tr>
{% for r in logs %}<tr><td class="nowrap">{{ r.ts }}</td><td>{{ r.job }}</td><td><span class="sdot {{ 'err' if r.status=='error' else ('warn' if r.status in ('skipped','warning') else 'ok') }}"></span>{{ r.status }}</td><td>{{ r.msg }}</td></tr>{% endfor %}</table></div>
{% if chart.labels %}<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.1/dist/chart.umd.min.js"></script>
<script>(function(){var d={{ chart_js }};if(!window.Chart)return;function cv(n){return getComputedStyle(document.documentElement).getPropertyValue(n).trim()}new Chart(document.getElementById('eq'),{type:'line',
data:{labels:d.labels,datasets:[{label:'Portfolio value ($)',data:d.equity,borderColor:'#00b386',backgroundColor:'rgba(0,179,134,.08)',fill:true,pointRadius:0,tension:.2},
{label:'S&P 500 (SPY), same start',data:d.spy,borderColor:'#9a9cab',borderDash:[4,4],pointRadius:0,tension:.2}]},
options:{animation:false,plugins:{legend:{position:'bottom',labels:{color:cv('--ink')}}},scales:{x:{ticks:{maxTicksLimit:8,color:cv('--ink2')},grid:{color:cv('--line')}},y:{ticks:{color:cv('--ink2')},grid:{color:cv('--line')}}}}});document.getElementById('themeBtn').addEventListener('click',function(){var c=Chart.getChart('eq');if(!c)return;c.options.plugins.legend.labels.color=cv('--ink');['x','y'].forEach(function(a){c.options.scales[a].ticks.color=cv('--ink2');c.options.scales[a].grid.color=cv('--line')});c.update()});})();</script>{% endif %}"""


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
                                            learning=learning, logs=logs, chart=chart, chart_js=_js(chart),
                                            cost_max=max([u for _, u in costs], default=0.0))
    return _page("Karthik view", "karthik", body, public, now, ticker_items(session, p))


# ---------------------------------------------------------------- family
FAMILY = """<h1>{{ f.name }}</h1>
<div class="hero" style="margin-top:14px"><span class="muted">Your family's share</span><div class="v">{{ value|money }}</div>
<span class="chip {{ '' if pnl >= 0 else 'neg' }}">{{ "%+.2f"|format(pnl_pct) }}%</span></div>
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
<div class="panel scroll" style="max-width:720px"><table><tr><th>Stock</th><th>Your share of its value</th><th>Gain / loss so far</th><th>Will be sold by</th></tr>
{% for x in rows %}<tr><td><b>{{ x.symbol }}</b></td><td>{{ x.value|money }}</td>
<td class="{{ 'pos' if (x.upnl or 0) >= 0 else 'neg' }}">{{ x.upnl|signed if x.upnl is not none else "n/a" }}</td><td>{{ x.deadline or "" }}</td></tr>
{% else %}<tr><td colspan="4" class="muted">No stocks held right now (all in cash).</td></tr>{% endfor %}</table></div>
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
    return _page(data["f"].name, "family", body, public, now, ticker_items(session, data["p"]))


def render_family_not_found(session: Session, n: Any, public: bool = False, now: Optional[datetime] = None) -> str:
    body = _env.from_string(NOT_FOUND).render(n=n, fams=families(session))
    return _page("Family not found", "family", body, public, now)


# ---------------------------------------------------------------- anand
ANAND = """<h1>Mr Anand view: summary</h1>
<div class="hero" style="margin-top:14px"><span class="muted">Total value</span><div class="v">{{ p.equity|money }}</div>
<span class="chip {{ '' if p.pnl >= 0 else 'neg' }}">{{ "%+.2f"|format(p.pnl_pct) }}%</span>
<span class="{{ 'pos' if p.pnl >= 0 else 'neg' }}">{{ p.pnl|signed }}</span> <span class="muted">since the start ({{ p.start|money }})</span></div>
<div class="cards"><div class="card">Total value<b>{{ p.equity|money }}</b><span class="muted">started at {{ p.start|money }}</span></div>
<div class="card">Change<b class="{{ 'pos' if p.pnl >= 0 else 'neg' }}">{{ "%+.2f"|format(p.pnl_pct) }}%</b><span class="muted">{{ p.pnl|signed }}</span></div>
<div class="card">Trades done<b>{{ p.completed }} / {{ p.target }}</b><span class="muted">completed round trips · {{ p.open_n }} open now</span></div>
<div class="card">AI cost so far<b>{{ ai_total|money }}</b></div></div>
<h2>Best and worst trade</h2>
{% if basis == 'none' %}<p class="muted">No trades yet.</p>
{% else %}{% if basis == 'open' %}<p class="muted">No trade has been completed yet, so these are the best and worst positions we hold now (gain or loss so far).</p>{% endif %}
<div class="panel scroll" style="max-width:640px"><table><tr><th></th><th>Stock</th><th>Result</th></tr>
<tr><td>Best</td><td><b>{{ best.symbol }}</b></td><td class="{{ 'pos' if best.pct >= 0 else 'neg' }}">{{ "%+.2f"|format(best.pct) }}% ({{ best.money|signed }})</td></tr>
<tr><td>Worst</td><td><b>{{ worst.symbol }}</b></td><td class="{{ 'pos' if worst.pct >= 0 else 'neg' }}">{{ "%+.2f"|format(worst.pct) }}% ({{ worst.money|signed }})</td></tr></table></div>{% endif %}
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
    return _page("Mr Anand view", "anand", body, public, now, ticker_items(session, p))


# ---------------------------------------------------------------- all pages (for publishing)
def render_all(session: Session, broker=None, public: bool = True, now: Optional[datetime] = None) -> dict[str, str]:
    pages = {"index": render_index(session, broker, public, now),
             "karthik": render_karthik(session, broker, public, now),
             "anand": render_anand(session, broker, public, now)}
    for n in family_numbers(session):
        pages[f"family-{n}"] = render_family(session, n, broker, public, now)
    return pages
