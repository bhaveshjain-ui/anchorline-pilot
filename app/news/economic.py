"""Scheduled US economic releases around the pilot. BACKGROUND CONTEXT ONLY - never a trade reason by itself."""
from __future__ import annotations

from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import EconomicEvent

FED = "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm"
BLS = "https://www.bls.gov/schedule/2026/12_sched_list.htm"

# Verified 12 Dec 2026 against the official Fed and BLS calendars (BLS warns dates can shift; re-check).
EVENTS_DEC_2026 = [
    (date(2026, 12, 9), "14:00", "FOMC rate decision (meeting 8-9 Dec, with projections) - concluded BEFORE the pilot",
     "Federal Reserve", "high", FED, "No FOMC meeting during 14-18 Dec. Market may still digest the 9 Dec decision."),
    (date(2026, 12, 10), "08:30", "CPI for November 2026 - released BEFORE the pilot", "BLS", "high", BLS, None),
    (date(2026, 12, 15), "08:30", "Producer Price Index (PPI) for November 2026", "BLS", "medium", BLS, None),
    (date(2026, 12, 16), "10:00", "Employer Costs for Employee Compensation (Sep 2026)", "BLS", "low", BLS, None),
    (date(2026, 12, 17), "08:30", "U.S. Import and Export Price Indexes for November 2026", "BLS", "low", BLS, None),
    (date(2026, 12, 18), "10:00", "State Employment and Unemployment for November 2026", "BLS", "low", BLS, None),
]


def seed_economic_events(session: Session) -> None:
    for d, t, name, agency, imp, url, note in EVENTS_DEC_2026:
        if session.scalar(select(EconomicEvent).where(EconomicEvent.event_date == d, EconomicEvent.name == name)) is None:
            session.add(EconomicEvent(event_date=d, time_et=t, name=name, agency=agency, importance=imp, url=url,
                                      note=(note or "") + " Background only: never a trade reason on its own."))
    session.commit()


def events_between(session: Session, start: date, end: date) -> list[EconomicEvent]:
    return list(session.scalars(select(EconomicEvent).where(EconomicEvent.event_date >= start,
                                                            EconomicEvent.event_date <= end)
                                .order_by(EconomicEvent.event_date, EconomicEvent.time_et)))
