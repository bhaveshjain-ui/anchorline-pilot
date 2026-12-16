"""FastAPI entrypoint: dashboard (/), /health, and (RUN_SCHEDULER=true) the trading scheduler."""
from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timezone

import logging
import socket

from fastapi import FastAPI
from fastapi.responses import HTMLResponse

from app.config import assert_paper_only, get_settings


@asynccontextmanager
async def lifespan(_: FastAPI):
    assert_paper_only()  # NEVER REMOVE: refuses to start against a live endpoint
    if not logging.getLogger().handlers:
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    sched = None
    lock_sock = None
    if get_settings().RUN_SCHEDULER:
        # single-instance guard: a second copy must never run the trading jobs at the same time
        lock_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            lock_sock.bind(("127.0.0.1", 47653))
        except OSError as e:
            lock_sock.close()
            raise RuntimeError("Another Anchorline scheduler is already running on this computer") from e
        from app.scheduler.runner import build_scheduler
        sched = build_scheduler()
        sched.start()
        logging.getLogger(__name__).info("scheduler started with %d jobs", len(sched.get_jobs()))
    yield
    if sched is not None:
        sched.shutdown(wait=False)
    if lock_sock is not None:
        lock_sock.close()


app = FastAPI(title="Anchorline Pilot", lifespan=lifespan)


@app.get("/health")
def health() -> dict:
    s = get_settings()
    return {
        "status": "ok",
        "time_utc": datetime.now(timezone.utc).isoformat(),
        "paper_only": True,
        "trading_enabled": s.TRADING_ENABLED,
        "dry_run": s.DRY_RUN,
        "scheduler": s.RUN_SCHEDULER,
        "heartbeat_age_s": _heartbeat_age(),
    }


def _heartbeat_age():
    try:
        from app.db import SessionLocal
        from app.watchdog import heartbeat_age_s
        with SessionLocal() as session:
            age = heartbeat_age_s(session)
        return None if age is None else round(age)
    except Exception:  # noqa: BLE001 - health must always answer
        return None


@app.get("/", response_class=HTMLResponse)
def dashboard() -> str:
    from app.dashboard.simple import render
    from app.db import SessionLocal
    from app.scheduler.jobs import get_broker
    with SessionLocal() as session:
        try:
            broker = get_broker()
        except Exception:  # noqa: BLE001
            broker = None
        return render(session, broker)
