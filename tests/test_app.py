"""Unit tests for Supabase Auth and Sarvam API (Extract, Prism, Translate) routes."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from auth import get_current_user
from main import app

client = TestClient(app)


def _mock_user() -> dict:
    return {"id": "user-123", "email": "tester@example.com"}


def test_health_and_config(monkeypatch) -> None:
    monkeypatch.setenv("SUPABASE_URL", "https://demo.supabase.co")
    monkeypatch.setenv("SUPABASE_PUBLISHABLE_KEY", "sb_publishable_demo")
    monkeypatch.setenv("SUPABASE_SECRET_KEY", "sb_secret_demo")
    monkeypatch.setenv("SARVAM_API_KEY", "sarvam-key")

    health = client.get("/api/health")
    assert health.status_code == 200
    assert health.json() == {"status": "ok"}

    cfg = client.get("/api/config")
    assert cfg.status_code == 200
    data = cfg.json()
    assert data["supabase_configured"] is True
    assert data["sarvam_configured"] is True
    assert "sarvam-key" not in str(data)
    assert "sb_secret_demo" not in str(data)


def test_protected_route_requires_token() -> None:
    app.dependency_overrides.clear()
    resp = client.get("/api/me")
    assert resp.status_code == 401


def test_me_with_authenticated_user() -> None:
    app.dependency_overrides[get_current_user] = _mock_user
    try:
        resp = client.get("/api/me")
        assert resp.status_code == 200
        assert resp.json()["user"]["email"] == "tester@example.com"
    finally:
        app.dependency_overrides.clear()


def test_sarvam_extract_route(monkeypatch) -> None:
    monkeypatch.setenv("SARVAM_API_KEY", "test-key")
    app.dependency_overrides[get_current_user] = _mock_user
    expected = {
        "job_id": "job-abc",
        "status": "completed",
        "results": {"merchant": "Biryani House", "printed_total": 571},
    }
    try:
        with patch("main.extract_document", new=AsyncMock(return_value=expected)):
            resp = client.post(
                "/api/sarvam/extract",
                files={"file": ("bill.pdf", b"%PDF-1.4 fake", "application/pdf")},
                data={"language": "en-IN", "wait": "true"},
            )
        assert resp.status_code == 200
        assert resp.json() == expected
    finally:
        app.dependency_overrides.clear()


def test_sarvam_prism_route(monkeypatch) -> None:
    monkeypatch.setenv("SARVAM_API_KEY", "test-key")
    app.dependency_overrides[get_current_user] = _mock_user
    expected = {"item_2": {"yes": 0.87, "no": 0.13}}
    try:
        with patch("main.evaluate_prism", new=AsyncMock(return_value=expected)):
            resp = client.post(
                "/api/sarvam/prism",
                json={
                    "state": {"time": "23:10", "items": ["biryani 280", "brownie 149"]},
                    "questions": {
                        "item_2": {
                            "type": "noul",
                            "instructions": "Is the brownie an optional add-on worth asking about?",
                        }
                    },
                },
            )
        assert resp.status_code == 200
        assert resp.json() == expected
    finally:
        app.dependency_overrides.clear()


def test_sarvam_translate_route(monkeypatch) -> None:
    monkeypatch.setenv("SARVAM_API_KEY", "test-key")
    app.dependency_overrides[get_current_user] = _mock_user
    expected = {"translated_text": "Hello, how are you?"}
    try:
        with patch("main.translate_text", new=AsyncMock(return_value=expected)):
            resp = client.post(
                "/api/sarvam/translate",
                json={
                    "text": "नमस्ते, आप कैसे हैं?",
                    "source_language_code": "hi-IN",
                    "target_language_code": "en-IN",
                },
            )
        assert resp.status_code == 200
        assert resp.json() == expected
    finally:
        app.dependency_overrides.clear()


def test_missing_sarvam_key_returns_503(monkeypatch) -> None:
    monkeypatch.delenv("SARVAM_API_KEY", raising=False)
    app.dependency_overrides[get_current_user] = _mock_user
    try:
        resp = client.post(
            "/api/sarvam/translate",
            json={"text": "hello", "source_language_code": "en-IN", "target_language_code": "hi-IN"},
        )
        assert resp.status_code == 503
        assert "SARVAM_API_KEY" in resp.json()["error"]
    finally:
        app.dependency_overrides.clear()
