"""Public dashboard mirror: multi-page publisher + the Vercel app's publish endpoint (blob replaced by fakes)."""
import base64
import importlib.util
import time
from pathlib import Path

import httpx
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.config import Settings
from app.models import RunLog
from app.reporting.publish import publish_dashboard, sign
from scripts.init_db import seed

_PRIV = Ed25519PrivateKey.generate()
PRIV_B64 = base64.b64encode(_PRIV.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
                                                serialization.NoEncryption())).decode()
PUB_B64 = base64.b64encode(_PRIV.public_key().public_bytes(serialization.Encoding.Raw,
                                                           serialization.PublicFormat.Raw)).decode()
OTHER_B64 = base64.b64encode(Ed25519PrivateKey.generate().private_bytes(
    serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())).decode()
ALL_PAGES = {"index", "karthik", "anand", *(f"family-{n}" for n in range(1, 15))}


class _HTTP:
    def __init__(self, fail_page=None):
        self.calls, self.fail_page = [], fail_page

    def post(self, url, params=None, content=None, headers=None):
        self.calls.append((url, (params or {}).get("page"), content, headers))
        status = 500 if (params or {}).get("page") == self.fail_page else 200
        return httpx.Response(status, json={"ok": status == 200}, request=httpx.Request("POST", url))


def _settings():
    return Settings(_env_file=None, PUBLISH_URL="https://x.vercel.app/", PUBLISH_SIGNING_KEY=PRIV_B64)


def test_publish_sends_every_page_signed(session):
    seed(session)
    http = _HTTP()
    assert publish_dashboard(session, _settings(), http=http, sleep=lambda x: None)
    pages = {p for _, p, _, _ in http.calls}
    assert pages == ALL_PAGES
    for url, page, body, headers in http.calls:
        assert url == "https://x.vercel.app/api/publish" and headers["x-publish-signature"] and headers["x-publish-ts"]
        assert PRIV_B64 not in str(headers)  # private key never sent
        assert b"Anchorline Pilot" in body and b"public copy" in body
    assert not publish_dashboard(session, Settings(_env_file=None), http=http)  # not configured -> no-op


def test_one_failing_page_does_not_stop_the_others(session):
    seed(session)
    http = _HTTP(fail_page="karthik")
    assert publish_dashboard(session, _settings(), http=http, sleep=lambda x: None) is False
    assert {p for _, p, _, _ in http.calls} == ALL_PAGES          # all pages still tried
    err = session.scalar(select(RunLog).where(RunLog.job == "publish", RunLog.status == "error"))
    assert "karthik" in err.message


def _vercel_app(monkeypatch):
    spec = importlib.util.spec_from_file_location("vercel_site", Path(__file__).parents[1] / "deploy/vercel/app.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    store = {}

    async def put(body, page="index"):
        store[page] = body

    async def get(page="index"):
        return store.get(page)
    mod._put, mod._get = put, get
    monkeypatch.setenv("PUBLISH_PUBLIC_KEY", PUB_B64)
    return TestClient(mod.app), store


PAGE = b"<!doctype html><html><body>Portfolio value 100</body></html>"


def test_vercel_site_requires_valid_signature_and_serves_pages(monkeypatch):
    c, store = _vercel_app(monkeypatch)
    assert "Waiting for the first update" in c.get("/").text
    assert "Waiting for the first update" in c.get("/karthik").text
    url = "/api/publish?page=karthik"
    assert c.post(url, content=PAGE).status_code == 401                                          # unsigned
    assert c.post(url, content=PAGE, headers=sign(PAGE, OTHER_B64, page="karthik")).status_code == 401  # wrong key
    assert c.post(url, content=PAGE + b"x", headers=sign(PAGE, PRIV_B64, page="karthik")).status_code == 401  # tampered
    old = sign(PAGE, PRIV_B64, ts=int(time.time()) - 3600, page="karthik")
    assert c.post(url, content=PAGE, headers=old).status_code == 401                             # replayed / old
    bad = b"not html"
    assert c.post(url, content=bad, headers=sign(bad, PRIV_B64, page="karthik")).status_code == 400
    assert c.post("/api/publish?page=evil", content=PAGE, headers=sign(PAGE, PRIV_B64, page="evil")).status_code == 400
    assert c.post(url, content=PAGE, headers=sign(PAGE, PRIV_B64, page="karthik")).status_code == 200
    assert "Portfolio value 100" in c.get("/karthik").text
    fam = b"<!doctype html><html><body>Family fourteen</body></html>"
    assert c.post("/api/publish?page=family-14", content=fam,
                  headers=sign(fam, PRIV_B64, page="family-14")).status_code == 200
    assert "Family fourteen" in c.get("/family/14").text
    assert c.get("/family/15").status_code == 404 and c.get("/family/abc").status_code == 404
    assert c.get("/family", follow_redirects=False).headers["location"] == "/family/1"
    assert c.get("/health").json()["status"] == "ok"


def test_signature_is_bound_to_the_page_name(monkeypatch):
    """A body signed for 'karthik' cannot be stored as 'anand'."""
    c, store = _vercel_app(monkeypatch)
    h = sign(PAGE, PRIV_B64, page="karthik")
    assert c.post("/api/publish?page=anand", content=PAGE, headers=h).status_code == 401
    assert "anand" not in store


def test_legacy_signature_accepted_only_for_index(monkeypatch):
    c, store = _vercel_app(monkeypatch)
    legacy = sign(PAGE, PRIV_B64)                      # old laptop publisher: no page name
    assert c.post("/api/publish?page=karthik", content=PAGE, headers=legacy).status_code == 401
    assert c.post("/api/publish?page=index", content=PAGE, headers=legacy).status_code == 401
    assert c.post("/api/publish", content=PAGE, headers=legacy).status_code == 200
    assert "Portfolio value 100" in c.get("/").text
