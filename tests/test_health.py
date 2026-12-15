from fastapi.testclient import TestClient

import app.main as main
from app.config import Settings
from app.main import app


def test_health_returns_200(monkeypatch):
    # never start the real scheduler from a test (the live system may be running on this computer)
    monkeypatch.setattr(main, "get_settings", lambda: Settings(_env_file=None, RUN_SCHEDULER=False))
    with TestClient(app) as client:  # runs lifespan -> paper guard
        r = client.get("/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok" and body["paper_only"] is True and body["scheduler"] is False
