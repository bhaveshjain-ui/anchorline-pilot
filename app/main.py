"""FastAPI entrypoint: dashboard (/), /health, and (RUN_SCHEDULER=true) the trading scheduler."""
from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timezone

import logging
import socket

from fastapi import FastAPI
from fastapi.responses import HTMLResponse, JSONResponse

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
        from app.scheduler.jobs import release_lease
        release_lease()   # hand trading to the new copy at once (Render starts it before stopping this one)
    if lock_sock is not None:
        lock_sock.close()


app = FastAPI(title="Anchorline Pilot", lifespan=lifespan)


@app.get("/health")
def health():
    s = get_settings()
    body = {
        "status": "ok",
        "time_utc": datetime.now(timezone.utc).isoformat(),
        "paper_only": True,
        "trading_enabled": s.TRADING_ENABLED,
        "dry_run": s.DRY_RUN,
        "scheduler": s.RUN_SCHEDULER,
        "heartbeat_age_s": _heartbeat_age(),
    }
    if s.RUN_SCHEDULER:
        from app.scheduler import jobs
        body["instance"] = jobs.INSTANCE_ID
        body["trading_copy"] = jobs._is_owner()
        if not jobs.scheduler_alive():
            # the host (Render health check / cron-job.org) sees 503 and restarts or alerts
            body["status"] = "scheduler stuck"
            return JSONResponse(body, status_code=503)
    return body


def _heartbeat_age():
    try:
        from app.db import SessionLocal
        from app.watchdog import heartbeat_age_s
        with SessionLocal() as session:
            age = heartbeat_age_s(session)
        return None if age is None else round(age)
    except Exception:  # noqa: BLE001 - health must always answer
        return None


from app.dashboard.routes import router as dashboard_router  # noqa: E402  (/, /karthik, /family/{n}, /anand)

app.include_router(dashboard_router)
