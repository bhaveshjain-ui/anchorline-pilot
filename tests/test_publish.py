"""Public dashboard mirror: local publisher + the Vercel app's publish endpoint (blob replaced by fakes)."""
import importlib.util
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from app.config import Settings
from app.reporting.publish import publish_dashboard
from scripts.init_db import seed


class _HTTP:
    def __init__(self):
        self.calls = []

    def post(self, url, content=None, headers=None):
        self.calls.append((url, content, headers))
        return httpx.Response(200, json={"ok": True}, request=httpx.Request("POST", url))


def test_publish_sends_rendered_page_with_secret(session):
    seed(session)
    http = _HTTP()
    s = Settings(_env_file=None, PUBLISH_URL="https://x.vercel.app/", PUBLISH_SECRET="s3")
    assert publish_dashboard(session, s, http=http, sleep=lambda x: None)
    url, body, headers = http.calls[0]
    assert url == "https://x.vercel.app/api/publish" and headers["x-publish-secret"] == "s3"
    assert b"Anchorline Pilot" in body and b"public copy" in body
    assert not publish_dashboard(session, Settings(_env_file=None), http=http)  # not configured -> no-op


def _vercel_app(monkeypatch):
    spec = importlib.util.spec_from_file_location("vercel_site", Path(__file__).parents[1] / "deploy/vercel/app.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    store = {}

    async def put(body):
        store["page"] = body

    async def get():
        return store.get("page")
    mod._put, mod._get = put, get
    monkeypatch.setenv("PUBLISH_SECRET", "right")
    return TestClient(mod.app), store


def test_vercel_site_requires_secret_and_serves_latest_page(monkeypatch):
    c, store = _vercel_app(monkeypatch)
    assert "Waiting for the first update" in c.get("/").text
    page = b"<!doctype html><html><body>Portfolio value 100</body></html>"
    assert c.post("/api/publish", content=page, headers={"x-publish-secret": "wrong"}).status_code == 401
    assert c.post("/api/publish", content=page).status_code == 401
    assert c.post("/api/publish", content=b"not html", headers={"x-publish-secret": "right"}).status_code == 400
    assert c.post("/api/publish", content=page, headers={"x-publish-secret": "right"}).status_code == 200
    assert "Portfolio value 100" in c.get("/").text
    assert c.get("/health").json()["status"] == "ok"
