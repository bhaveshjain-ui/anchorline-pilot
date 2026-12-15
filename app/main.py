"""FastAPI entrypoint. For now only /health; the dashboard comes later."""
from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timezone

from fastapi import FastAPI

from app.config import assert_paper_only, get_settings


@asynccontextmanager
async def lifespan(_: FastAPI):
    assert_paper_only()  # NEVER REMOVE: refuses to start against a live endpoint
    sched = None
    if get_settings().RUN_SCHEDULER:
        from app.scheduler.runner import build_scheduler
        sched = build_scheduler()
        sched.start()
    yield
    if sched is not None:
        sched.shutdown(wait=False)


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
    }
