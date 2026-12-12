from fastapi.testclient import TestClient

from app.main import app


def test_health_returns_200():
    with TestClient(app) as client:  # runs lifespan -> paper guard
        r = client.get("/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok" and body["paper_only"] is True
