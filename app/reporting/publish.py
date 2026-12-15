"""Push the rendered dashboard page to the public Vercel site (read-only mirror).

Each upload is signed with an Ed25519 private key that never leaves this computer (PUBLISH_SIGNING_KEY);
the Vercel site only holds the public key, checks the signature and rejects uploads older than 5 minutes."""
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


def sign(body: bytes, private_key_b64: str, ts: Optional[int] = None) -> dict[str, str]:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    key = Ed25519PrivateKey.from_private_bytes(base64.b64decode(private_key_b64))
    ts = int(time.time()) if ts is None else ts
    msg = f"{ts}.{hashlib.sha256(body).hexdigest()}".encode()
    return {"x-publish-ts": str(ts), "x-publish-signature": base64.b64encode(key.sign(msg)).decode()}


def publish_dashboard(session: Session, settings: Optional[Settings] = None, http: Any = None,
                      sleep: Any = None) -> bool:
    s = settings or get_settings()
    if not (s.PUBLISH_URL and s.PUBLISH_SIGNING_KEY):
        return False
    from app.dashboard.simple import render
    html = render(session, None, public=True).encode("utf-8")
    client = http or httpx.Client(timeout=20.0)

    def go():
        headers = {"content-type": "text/html; charset=utf-8", **sign(html, s.PUBLISH_SIGNING_KEY)}
        r = client.post(s.PUBLISH_URL.rstrip("/") + "/api/publish", content=html, headers=headers)
        r.raise_for_status()
        return r
    kw = {"sleep": sleep} if sleep else {}
    call_with_retries(go, what="publish dashboard", attempts=3, **kw)
    return True
