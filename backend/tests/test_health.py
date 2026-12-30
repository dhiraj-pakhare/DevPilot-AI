from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def test_health_endpoint_returns_ok() -> None:
    response = client.get("/api/health")
    assert response.status_code == 200

    data = response.json()
    assert data["status"] == "ok"
    assert data["service"] == "DevPilot AI"
    assert data["version"] == "0.1.0"
    assert "environment" in data
    assert "timestamp" in data
    assert data["python_version"].startswith("3.12")
    assert "platform" in data

    tools = data["tools"]
    assert isinstance(tools["git"], bool)
    assert isinstance(tools["docker"], bool)
    assert isinstance(tools["ollama"], bool)


def test_unknown_endpoint_returns_404() -> None:
    response = client.get("/api/nonexistent")
    assert response.status_code == 404
