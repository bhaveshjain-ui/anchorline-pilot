"""Push the rendered dashboard page to the public Vercel site (read-only mirror). No secrets in the page."""
from __future__ import annotations

import logging
from typing import Any, Optional

import httpx
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.retry import call_with_retries

log = logging.getLogger(__name__)


def publish_dashboard(session: Session, settings: Optional[Settings] = None, http: Any = None,
                      sleep: Any = None) -> bool:
    s = settings or get_settings()
    if not (s.PUBLISH_URL and s.PUBLISH_SECRET):
        return False
    from app.dashboard.simple import render
    html = render(session, None, public=True).encode("utf-8")
    client = http or httpx.Client(timeout=20.0)

    def go():
        r = client.post(s.PUBLISH_URL.rstrip("/") + "/api/publish", content=html,
                        headers={"x-publish-secret": s.PUBLISH_SECRET, "content-type": "text/html; charset=utf-8"})
        r.raise_for_status()
        return r
    kw = {"sleep": sleep} if sleep else {}
    call_with_retries(go, what="publish dashboard", attempts=3, **kw)
    return True
