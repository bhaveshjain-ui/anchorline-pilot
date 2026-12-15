"""Public dashboard mirror: local publisher + the Vercel app's publish endpoint (blob replaced by fakes)."""
import importlib.util
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from app.config import Settings
import base64
import time

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.reporting.publish import publish_dashboard, sign

_PRIV = Ed25519PrivateKey.generate()
PRIV_B64 = base64.b64encode(_PRIV.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
                                                serialization.NoEncryption())).decode()
PUB_B64 = base64.b64encode(_PRIV.public_key().public_bytes(serialization.Encoding.Raw,
                                                           serialization.PublicFormat.Raw)).decode()
from scripts.init_db import seed


class _HTTP:
    def __init__(self):
        self.calls = []

    def post(self, url, content=None, headers=None):
        self.calls.append((url, content, headers))
        return httpx.Response(200, json={"ok": True}, request=httpx.Request("POST", url))


def test_publish_sends_signed_rendered_page(session):
    seed(session)
    http = _HTTP()
    s = Settings(_env_file=None, PUBLISH_URL="https://x.vercel.app/", PUBLISH_SIGNING_KEY=PRIV_B64)
    assert publish_dashboard(session, s, http=http, sleep=lambda x: None)
    url, body, headers = http.calls[0]
    assert url == "https://x.vercel.app/api/publish" and headers["x-publish-signature"] and headers["x-publish-ts"]
    assert "PRIV" not in str(headers) and PRIV_B64 not in str(headers)  # private key never sent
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
    monkeypatch.setenv("PUBLISH_PUBLIC_KEY", PUB_B64)
    return TestClient(mod.app), store


def test_vercel_site_requires_valid_signature_and_serves_latest_page(monkeypatch):
    c, store = _vercel_app(monkeypatch)
    assert "Waiting for the first update" in c.get("/").text
    page = b"<!doctype html><html><body>Portfolio value 100</body></html>"
    other = base64.b64encode(Ed25519PrivateKey.generate().private_bytes(
        serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())).decode()
    assert c.post("/api/publish", content=page).status_code == 401                              # unsigned
    assert c.post("/api/publish", content=page, headers=sign(page, other)).status_code == 401   # wrong key
    assert c.post("/api/publish", content=page + b"x", headers=sign(page, PRIV_B64)).status_code == 401  # tampered
    old = sign(page, PRIV_B64, ts=int(time.time()) - 3600)
    assert c.post("/api/publish", content=page, headers=old).status_code == 401                 # replayed / old
    assert c.post("/api/publish", content=b"not html", headers=sign(b"not html", PRIV_B64)).status_code == 400
    assert c.post("/api/publish", content=page, headers=sign(page, PRIV_B64)).status_code == 200
    assert "Portfolio value 100" in c.get("/").text
    assert c.get("/health").json()["status"] == "ok"
