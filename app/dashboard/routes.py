"""Dashboard routes: / (home), /karthik, /family, /family/{n}, /anand. Read-only.

Include in app/main.py with:  app.include_router(dashboard_router)
(from app.dashboard.routes import router as dashboard_router)"""
from __future__ import annotations

import logging

from fastapi import APIRouter
from fastapi.responses import HTMLResponse, RedirectResponse

from app.dashboard import views

log = logging.getLogger(__name__)
router = APIRouter()


def _session():
    from app.db import SessionLocal
    return SessionLocal()


def _broker():
    """Live prices if the broker works; the dashboard still renders from the database if it does not."""
    try:
        from app.scheduler.jobs import get_broker
        return get_broker()
    except Exception as e:  # noqa: BLE001
        log.warning("dashboard without live broker: %s", e)
        return None


def _html(body: str, status: int = 200) -> HTMLResponse:
    return HTMLResponse(body, status_code=status, headers={"Cache-Control": "no-store"})


@router.get("/", response_class=HTMLResponse)
def index() -> HTMLResponse:
    with _session() as s:
        return _html(views.render_index(s, _broker()))


@router.get("/karthik", response_class=HTMLResponse)
def karthik() -> HTMLResponse:
    with _session() as s:
        return _html(views.render_karthik(s, _broker()))


@router.get("/anand", response_class=HTMLResponse)
def anand() -> HTMLResponse:
    with _session() as s:
        return _html(views.render_anand(s, _broker()))


@router.get("/family")
def family_default() -> RedirectResponse:
    return RedirectResponse("/family/1", status_code=307)


@router.get("/family/{n}", response_class=HTMLResponse)
def family(n: str) -> HTMLResponse:
    with _session() as s:
        try:
            return _html(views.render_family(s, int(n), _broker()))
        except (ValueError, views.FamilyNotFound):
            return _html(views.render_family_not_found(s, n), status=404)
