from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.database.session import init_db, reset_engine
from app.main import create_app


@pytest.fixture()
def deploy_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_path = tmp_path / "test_deploy.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path}")
    monkeypatch.setenv("BACKEND_API_TOKEN", "strong-backend-token-xyz")
    monkeypatch.setenv("BACKEND_AUTH_REQUIRED", "true")
    monkeypatch.setenv("RATE_LIMIT_PER_MINUTE", "3")
    monkeypatch.setenv("MAX_REQUEST_BODY_BYTES", "256")
    get_settings.cache_clear()
    reset_engine()
    init_db()
    yield
    reset_engine()
    get_settings.cache_clear()


def test_backend_token_enforced_on_api_routes(deploy_env) -> None:
    with TestClient(create_app()) as client:
        # Missing token -> 401
        r_missing = client.get("/api/health")
        assert r_missing.status_code == 401

        # Wrong token -> 401
        r_wrong = client.get("/api/health", headers={"X-Backend-Token": "wrong"})
        assert r_wrong.status_code == 401

        # Valid X-Backend-Token -> 200
        r_ok = client.get("/api/health", headers={"X-Backend-Token": "strong-backend-token-xyz"})
        assert r_ok.status_code == 200
        assert r_ok.headers.get("X-Correlation-ID")

        # Valid Bearer token -> 200
        r_bearer = client.get(
            "/api/repositories",
            headers={"Authorization": "Bearer strong-backend-token-xyz"},
        )
        assert r_bearer.status_code == 200


def test_backend_auth_fails_closed_when_required_but_unset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'fc.db'}")
    monkeypatch.setenv("BACKEND_API_TOKEN", "")
    monkeypatch.setenv("BACKEND_AUTH_REQUIRED", "true")
    get_settings.cache_clear()
    reset_engine()
    init_db()
    try:
        with TestClient(create_app()) as client:
            resp = client.get("/api/health")
            assert resp.status_code == 401
    finally:
        reset_engine()
        get_settings.cache_clear()


def test_request_body_size_limit_returns_413(deploy_env) -> None:
    with TestClient(create_app()) as client:
        resp = client.post(
            "/api/repositories/connect",
            headers={"X-Backend-Token": "strong-backend-token-xyz"},
            json={"url": "https://github.com/acme/" + ("a" * 500)},
        )
        assert resp.status_code == 413


def test_rate_limit_returns_429(deploy_env) -> None:
    with TestClient(create_app()) as client:
        headers = {"X-Backend-Token": "strong-backend-token-xyz"}
        assert client.get("/api/health", headers=headers).status_code == 200
        assert client.get("/api/health", headers=headers).status_code == 200
        assert client.get("/api/health", headers=headers).status_code == 200
        r4 = client.get("/api/health", headers=headers)
        assert r4.status_code == 429
        assert r4.headers.get("Retry-After") == "60"


def test_production_mode_disables_openapi_docs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'prod.db'}")
    monkeypatch.setenv("APP_ENV", "production")
    get_settings.cache_clear()
    reset_engine()
    init_db()
    try:
        with TestClient(create_app()) as client:
            assert client.get("/docs").status_code == 404
            assert client.get("/redoc").status_code == 404
            assert client.get("/openapi.json").status_code == 404
    finally:
        reset_engine()
        get_settings.cache_clear()
