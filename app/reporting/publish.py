"""Push the rendered dashboard pages to the public Vercel site (read-only mirror).

Pages: index, karthik, anand, family-1 .. family-14. Each upload is signed with an Ed25519 private key that
never leaves the trading server (PUBLISH_SIGNING_KEY); the signature covers the timestamp, the page name and
the body, so a page cannot be replayed under another name. The Vercel site only holds the public key and
rejects uploads older than 5 minutes."""
from __future__ import annotations

import base64
import hashlib
import logging
import time
from typing import Any, Optional

import httpx
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.retry import call_with_retries

log = logging.getLogger(__name__)


def signed_message(body: bytes, ts: int, page: Optional[str] = None) -> bytes:
    digest = hashlib.sha256(body).hexdigest()
    return (f"{ts}.{digest}" if page is None else f"{ts}.{page}.{digest}").encode()


def sign(body: bytes, private_key_b64: str, ts: Optional[int] = None, page: Optional[str] = None) -> dict[str, str]:
    """Headers for one upload. page=None is the legacy single-page format (index only)."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    key = Ed25519PrivateKey.from_private_bytes(base64.b64decode(private_key_b64))
    ts = int(time.time()) if ts is None else ts
    return {"x-publish-ts": str(ts),
            "x-publish-signature": base64.b64encode(key.sign(signed_message(body, ts, page))).decode()}


def publish_dashboard(session: Session, settings: Optional[Settings] = None, http: Any = None,
                      sleep: Any = None, broker: Any = None) -> bool:
    """Render all pages and upload them. One failing page does not stop the others.
    Returns False if not configured; True only if every page was stored."""
    s = settings or get_settings()
    if not (s.PUBLISH_URL and s.PUBLISH_SIGNING_KEY):
        return False
    from app.dashboard.views import render_all
    pages = render_all(session, broker, public=True)
    client = http or httpx.Client(timeout=20.0)
    base = s.PUBLISH_URL.rstrip("/") + "/api/publish"
    kw = {"sleep": sleep} if sleep else {}
    failed: list[str] = []
    for name, page in pages.items():
        body = page.encode("utf-8")

        def go(body=body, name=name):
            headers = {"content-type": "text/html; charset=utf-8", **sign(body, s.PUBLISH_SIGNING_KEY, page=name)}
            r = client.post(base, params={"page": name}, content=body, headers=headers)
            r.raise_for_status()
            return r
        try:
            call_with_retries(go, what=f"publish dashboard page {name}", attempts=3, **kw)
        except Exception as e:  # noqa: BLE001 - keep going with the other pages
            failed.append(f"{name}: {type(e).__name__}: {e}"[:300])
            log.warning("publishing page %s failed: %s", name, e)
    if failed:
        from app.models import RunLog
        session.add(RunLog(job="publish", status="error",
                           message=f"{len(failed)} of {len(pages)} dashboard pages not published: " + " | ".join(failed)[:3000]))
        session.commit()
        return False
    return True
