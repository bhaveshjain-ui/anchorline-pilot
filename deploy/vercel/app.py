"""Anchorline public dashboard on Vercel (read-only mirror).

The trading system (Render server, or the laptop before the move) renders the dashboard pages every 2 minutes
and POSTs each to /api/publish?page=<name>, signed with an Ed25519 key that stays on the trading server; this
site holds only the public key. Pages are stored in Vercel Blob and served at /, /karthik, /anand,
/family/<n>. No Alpaca keys, no database and no trading code live here, so nothing on Vercel can place an order.
"""
from __future__ import annotations

import base64
import hashlib
import os
import re
import time
from datetime import datetime, timezone
from typing import Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

app = FastAPI(title="Anchorline Pilot dashboard")
MAX_BYTES = 3_000_000
MAX_AGE_S = 300
FAMILIES = 14
PAGE_NAMES = {"index", "karthik", "anand", *(f"family-{n}" for n in range(1, FAMILIES + 1))}

WAITING = """<!doctype html><html><head><meta charset="utf-8"><meta http-equiv="refresh" content="60">
<title>Anchorline Pilot</title></head><body style="font-family:system-ui;margin:40px">
<h1>Anchorline Pilot</h1><p>Waiting for the first update from the trading system. This page refreshes every minute.</p>
<p><a href="/">Home</a> · <a href="/karthik">Karthik</a> · <a href="/family/1">Family</a> · <a href="/anand">Mr Anand</a></p>
</body></html>"""


def _blob_path(page: str) -> str:
    return "dashboard.html" if page == "index" else f"pages/{page}.html"


async def _get(page: str = "index") -> Optional[bytes]:  # replaced in tests
    from vercel import blob
    try:
        res = await blob.get_blob(_blob_path(page), access="public")
        return res.body
    except Exception:  # noqa: BLE001 - not uploaded yet / transient
        return None


async def _put(body: bytes, page: str = "index") -> None:  # replaced in tests
    from vercel import blob
    await blob.put_blob(_blob_path(page), body, access="public", allow_overwrite=True,
                        content_type="text/html; charset=utf-8", cache_control_max_age=60)


def _signature_ok(body: bytes, ts: str, sig: str, page: Optional[str]) -> bool:
    """page=None: legacy single-page signature over f"{ts}.{sha256}" (accepted for the home page only)."""
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    pub = os.environ.get("PUBLISH_PUBLIC_KEY", "")
    try:
        if not pub or abs(time.time() - int(ts)) > MAX_AGE_S:
            return False
        digest = hashlib.sha256(body).hexdigest()
        msg = f"{int(ts)}.{digest}" if page is None else f"{int(ts)}.{page}.{digest}"
        Ed25519PublicKey.from_public_bytes(base64.b64decode(pub)).verify(base64.b64decode(sig), msg.encode())
        return True
    except (ValueError, InvalidSignature, TypeError):
        return False


async def _serve(page: str) -> HTMLResponse:
    body = await _get(page)
    return HTMLResponse(body.decode("utf-8") if body else WAITING, headers={"Cache-Control": "no-store"})


@app.get("/", response_class=HTMLResponse)
async def dashboard() -> HTMLResponse:
    return await _serve("index")


@app.get("/karthik", response_class=HTMLResponse)
async def karthik() -> HTMLResponse:
    return await _serve("karthik")


@app.get("/anand", response_class=HTMLResponse)
async def anand() -> HTMLResponse:
    return await _serve("anand")


@app.get("/family")
async def family_default() -> RedirectResponse:
    return RedirectResponse("/family/1", status_code=307)


@app.get("/family/{n}", response_class=HTMLResponse)
async def family(n: str) -> HTMLResponse:
    if not re.fullmatch(r"\d{1,2}", n) or f"family-{int(n)}" not in PAGE_NAMES:
        return HTMLResponse("<!doctype html><html><body style='font-family:system-ui;margin:40px'>"
                            "<h1>Family not found</h1><p>Choose a family from 1 to 14, e.g. "
                            "<a href='/family/1'>Family 1</a>.</p></body></html>", status_code=404)
    return await _serve(f"family-{int(n)}")


@app.post("/api/publish")
async def publish(request: Request) -> dict:
    page_param = request.query_params.get("page")
    page = page_param or "index"
    if page not in PAGE_NAMES:
        raise HTTPException(status_code=400, detail="unknown page")
    body = await request.body()
    ts, sig = request.headers.get("x-publish-ts", ""), request.headers.get("x-publish-signature", "")
    ok = _signature_ok(body, ts, sig, page)
    if not ok and page == "index" and page_param is None:   # old single-page publisher
        ok = _signature_ok(body, ts, sig, None)
    if not ok:
        raise HTTPException(status_code=401, detail="unauthorized")
    if not body or len(body) > MAX_BYTES or b"<html" not in body[:500].lower():
        raise HTTPException(status_code=400, detail="bad page")
    await _put(body, page)
    return {"ok": True, "page": page, "bytes": len(body), "stored_at": datetime.now(timezone.utc).isoformat()}


@app.get("/health")
async def health() -> dict:
    return {"status": "ok", "role": "read-only public dashboard"}
