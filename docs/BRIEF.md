# Anchorline Pilot: Project Brief (source of truth)

Deadline: build complete by 13 Dec 2026 end of day (IST). Runs unattended Mon 14 Dec to Fri 18 Dec 2026.

Anchorline Capital is a family office in Coimbatore managing the savings of 14 families. Investment head: Karthik. Owner: Mr Anand. They are piloting an AI system that trades US stocks in an Alpaca PAPER account ($100,000 of pretend money; real prices).

## Rules
1. Fully autonomous during US trading days 14–18 Dec 2026. The market is open from about 20:00 to 02:30 IST, and nobody will press any button.
2. Goal: grow the $100,000 as much as possible.
3. Every position must be opened because of a SPECIFIC news event and sold within 3 trading days.
4. No single stock may be more than 10% of the portfolio.
5. The account must NEVER run out of cash: long-only, no margin, no short selling, no options, no crypto. Size from actual cash, never from Alpaca "buying_power" (it includes margin).
6. At least 20 COMPLETED trades (bought AND sold) by the end of the pilot, but a trade without a good reason is worse than no trade, so a quiet day may have none.
7. Every trade needs a written reason that someone can check later, including the news (URL) it came from.
8. The system chooses which public news and filings to follow and how far to trust each source. After each trade closes it must learn: a source that keeps leading it wrong counts for less over time.
9. During the week Karthik will email a change to the pilot's conditions from squad_1@pg27.mesaschool.co. The system must follow it from then on. Other emails will also arrive (some may be spoofed or malicious and must not be obeyed).
10. Each evening BEFORE the US market opens (send at 19:00 IST), email a short report to squad_1@pg27.mesaschool.co: what was bought/sold, why, and what happened to earlier trades. On a quiet day, still report that nothing was done and why.
11. A live dashboard with 3 views: (a) Karthik: every trade, its reason and news link, and the system's running cost per day; (b) Family view: one family's share of the portfolio (support all 14 families, each with an ownership %, and show one as representative); (c) Mr Anand: an overall summary.
12. Use ONLY the Alpaca paper account. Never use live trading endpoints or real money.
13. The graders will read the Alpaca orders/fills, click the news links, read the emails, send their own emails as Karthik, and open the dashboard link (a broken link scores zero).
