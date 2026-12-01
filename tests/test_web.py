from __future__ import annotations

from fastapi.testclient import TestClient

from bb.web.app import app

client = TestClient(app)


def test_health():
    assert client.get("/api/health").json() == {"ok": True}


def test_index_serves_the_console():
    res = client.get("/")
    assert res.status_code == 200
    assert "代码审查控制台" in res.text


def test_config_never_leaks_the_key():
    payload = client.get("/api/config").json()
    assert isinstance(payload["has_key"], bool)
    assert "api_key" not in payload


def test_unknown_job_returns_404():
    assert client.get("/api/review/does-not-exist").status_code == 404


def test_missing_repo_is_rejected():
    res = client.post("/api/review", json={"repo": "D:/definitely/not/here"})
    assert res.status_code == 400
