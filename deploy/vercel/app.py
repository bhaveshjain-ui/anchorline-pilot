"""Anchorline public dashboard on Vercel (read-only mirror).

The trading system runs on the operator's computer. Every 2 minutes it renders the dashboard page and POSTs it
to /api/publish (shared secret). This app stores it in Vercel Blob and serves it at /. No Alpaca keys, no
database and no trading code live here, so nothing on Vercel can place an order.
"""
from __future__ import annotations

import hmac
import os
from datetime import datetime, timezone

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse

app = FastAPI(title="Anchorline Pilot dashboard")
PATH = "dashboard.html"
MAX_BYTES = 3_000_000

WAITING = """<!doctype html><html><head><meta charset="utf-8"><meta http-equiv="refresh" content="60">
<title>Anchorline Pilot</title></head><body style="font-family:system-ui;margin:40px">
<h1>Anchorline Pilot</h1><p>Waiting for the first update from the trading system. This page refreshes every minute.</p>
</body></html>"""


async def _get() -> bytes | None:  # replaced in tests
    from vercel import blob
    try:
        res = await blob.get_blob(PATH, access="public")
        return res.body
    except Exception:  # noqa: BLE001 - not uploaded yet / transient
        return None


async def _put(body: bytes) -> None:  # replaced in tests
    from vercel import blob
    await blob.put_blob(PATH, body, access="public", allow_overwrite=True,
                        content_type="text/html; charset=utf-8", cache_control_max_age=60)


@app.get("/", response_class=HTMLResponse)
async def dashboard() -> HTMLResponse:
    body = await _get()
    return HTMLResponse(body.decode("utf-8") if body else WAITING, headers={"Cache-Control": "no-store"})


@app.post("/api/publish")
async def publish(request: Request) -> dict:
    secret = os.environ.get("PUBLISH_SECRET", "")
    given = request.headers.get("x-publish-secret", "")
    if not secret or not hmac.compare_digest(secret.encode(), given.encode()):
        raise HTTPException(status_code=401, detail="unauthorized")
    body = await request.body()
    if not body or len(body) > MAX_BYTES or b"<html" not in body[:500].lower():
        raise HTTPException(status_code=400, detail="bad page")
    await _put(body)
    return {"ok": True, "bytes": len(body), "stored_at": datetime.now(timezone.utc).isoformat()}


@app.get("/health")
async def health() -> dict:
    return {"status": "ok", "role": "read-only public dashboard"}
