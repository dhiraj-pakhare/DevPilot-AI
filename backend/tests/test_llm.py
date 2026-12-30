import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel

from app.config import Settings, get_settings
from app.main import create_app
from app.models.llm import (
    LLMAuthenticationError,
    LLMConfigurationError,
    LLMMessage,
    LLMModelNotFoundError,
    LLMQuotaExhaustedError,
    LLMRateLimitError,
    LLMRequest,
    LLMStructuredOutputError,
    LLMTimeoutError,
    LLMUnavailableError,
    redact_secrets,
)
from app.services.llm_gateway import get_llm_provider, validate_llm_settings
from app.services.llm_gemini import GeminiProvider
from app.services.llm_ollama import OllamaProvider


class PlanSample(BaseModel):
    summary: str
    files: list[str]


def _make_request(prompt: str = "Explain this bug") -> LLMRequest:
    return LLMRequest(
        messages=[LLMMessage(role="user", content=prompt)],
        system_prompt="You are a concise software engineer.",
        temperature=0.0,
        max_tokens=256,
    )


def _mock_gemini_client(text: str, prompt_tokens: int = 12, completion_tokens: int = 8) -> MagicMock:
    client = MagicMock()
    client.models.generate_content.return_value = SimpleNamespace(
        text=text,
        usage_metadata=SimpleNamespace(
            prompt_token_count=prompt_tokens,
            candidates_token_count=completion_tokens,
            total_token_count=prompt_tokens + completion_tokens,
        ),
        candidates=[SimpleNamespace(finish_reason="STOP")],
    )
    return client


# --- Secret Redaction ---


def test_redact_secrets_removes_keys_and_tokens() -> None:
    fake_key = "AIzaSyFAKEKEY1234567890abcdefghijklmnop"
    text = f"Error using {fake_key} with Authorization: Bearer secret.jwt.token and api_key=my_secret_123"
    cleaned = redact_secrets(text, [fake_key])

    assert fake_key not in cleaned
    assert "secret.jwt.token" not in cleaned
    assert "my_secret_123" not in cleaned
    assert "[REDACTED]" in cleaned


# --- Gemini Adapter Tests ---


def test_gemini_generate_success() -> None:
    client = _mock_gemini_client("Root cause is an unhandled None value.")
    provider = GeminiProvider(api_key="test-key-123456", model_name="gemini-2.0-flash", client=client)

    resp = provider.generate(_make_request())
    assert resp.provider == "gemini"
    assert resp.model == "gemini-2.0-flash"
    assert "unhandled None" in resp.content
    assert resp.usage.prompt_tokens == 12
    assert resp.usage.completion_tokens == 8
    assert resp.usage.total_tokens == 20
    assert resp.latency_ms >= 0.0
    assert resp.finish_reason == "STOP"


def test_gemini_generate_structured_success() -> None:
    payload = {"summary": "Guard against invalid credentials", "files": ["app/auth.py"]}
    client = _mock_gemini_client(json.dumps(payload))
    provider = GeminiProvider(api_key="test-key-123456", model_name="gemini-2.0-flash", client=client)

    resp, parsed = provider.generate_structured(_make_request(), PlanSample)
    assert isinstance(parsed, PlanSample)
    assert parsed.summary == "Guard against invalid credentials"
    assert parsed.files == ["app/auth.py"]
    assert resp.parsed == payload


def test_gemini_generate_structured_invalid_json() -> None:
    client = _mock_gemini_client("not valid json")
    provider = GeminiProvider(api_key="test-key-123456", model_name="gemini-2.0-flash", client=client)

    with pytest.raises(LLMStructuredOutputError):
        provider.generate_structured(_make_request(), PlanSample)


def test_gemini_authentication_error_and_secret_redaction() -> None:
    secret = "AIzaSySecretTestKey9876543210abcdefghi"
    client = MagicMock()
    err = RuntimeError(f"401 API_KEY_INVALID for key {secret}")
    setattr(err, "code", 401)
    client.models.generate_content.side_effect = err

    provider = GeminiProvider(api_key=secret, max_retries=2, client=client)
    with pytest.raises(LLMAuthenticationError) as exc_info:
        provider.generate(_make_request())

    assert secret not in str(exc_info.value)
    # Non-retryable error must NOT be retried.
    assert client.models.generate_content.call_count == 1


def test_gemini_quota_exhausted_error_no_retry() -> None:
    client = MagicMock()
    err = RuntimeError("429 RESOURCE_EXHAUSTED: You exceeded your current quota.")
    setattr(err, "code", 429)
    client.models.generate_content.side_effect = err

    provider = GeminiProvider(api_key="test-key-123456", max_retries=2, client=client)
    with pytest.raises(LLMQuotaExhaustedError):
        provider.generate(_make_request())

    assert client.models.generate_content.call_count == 1


def test_gemini_rate_limit_respects_max_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.services.llm_gemini.time.sleep", lambda _s: None)
    client = MagicMock()
    err = RuntimeError("429 Rate limit exceeded, please retry later.")
    setattr(err, "code", 429)
    client.models.generate_content.side_effect = err

    provider = GeminiProvider(api_key="test-key-123456", max_retries=2, client=client)
    with pytest.raises(LLMRateLimitError):
        provider.generate(_make_request())

    # 1 initial attempt + 2 retries = 3 total attempts.
    assert client.models.generate_content.call_count == 3


def test_gemini_timeout_respects_retry_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.services.llm_gemini.time.sleep", lambda _s: None)
    client = MagicMock()
    client.models.generate_content.side_effect = TimeoutError("deadline exceeded")

    provider = GeminiProvider(api_key="test-key-123456", max_retries=1, client=client)
    with pytest.raises(LLMTimeoutError):
        provider.generate(_make_request())

    assert client.models.generate_content.call_count == 2


# --- Ollama Adapter Tests ---


def _mock_ollama_client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_ollama_generate_and_structured_success() -> None:
    def _handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/chat"
        body = json.loads(request.content.decode("utf-8"))
        if "format" in body:
            content = json.dumps({"summary": "Add null check", "files": ["src/app.py"]})
        else:
            content = "Use a guard clause."
        return httpx.Response(
            200,
            json={
                "message": {"role": "assistant", "content": content},
                "prompt_eval_count": 10,
                "eval_count": 6,
                "done_reason": "stop",
            },
        )

    provider = OllamaProvider(
        base_url="http://127.0.0.1:11434",
        model_name="qwen2.5-coder:1.5b",
        http_client=_mock_ollama_client(_handler),
    )

    resp = provider.generate(_make_request())
    assert resp.provider == "ollama"
    assert resp.model == "qwen2.5-coder:1.5b"
    assert resp.content == "Use a guard clause."
    assert resp.usage.total_tokens == 16

    s_resp, parsed = provider.generate_structured(_make_request(), PlanSample)
    assert isinstance(parsed, PlanSample)
    assert parsed.files == ["src/app.py"]
    assert s_resp.parsed == {"summary": "Add null check", "files": ["src/app.py"]}


def test_ollama_unavailable_error() -> None:
    def _handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    provider = OllamaProvider(http_client=_mock_ollama_client(_handler), max_retries=2)
    with pytest.raises(LLMUnavailableError, match="Cannot connect to Ollama"):
        provider.generate(_make_request())

    health = provider.health_check()
    assert health.available is False
    assert health.status == "unavailable"


def test_ollama_missing_model_health_and_generate() -> None:
    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "llama3.2:1b"}]})
        return httpx.Response(404, json={"error": "model not found"})

    provider = OllamaProvider(
        model_name="qwen2.5-coder:1.5b",
        http_client=_mock_ollama_client(_handler),
    )

    health = provider.health_check()
    assert health.available is False
    assert health.status == "model_missing"
    assert "ollama pull qwen2.5-coder:1.5b" in (health.detail or "")

    with pytest.raises(LLMModelNotFoundError):
        provider.generate(_make_request())


def test_ollama_health_ok_when_model_present() -> None:
    def _handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"models": [{"name": "qwen2.5-coder:1.5b"}]})

    provider = OllamaProvider(
        model_name="qwen2.5-coder:1.5b",
        http_client=_mock_ollama_client(_handler),
    )
    health = provider.health_check()
    assert health.available is True
    assert health.status == "ok"


# --- Gateway & Configuration Validation ---


def test_provider_selection_and_invalid_config() -> None:
    gemini_settings = Settings(llm_provider="gemini", gemini_api_key="test", gemini_model="gemini-2.0-flash")
    assert isinstance(get_llm_provider(gemini_settings), GeminiProvider)

    ollama_settings = Settings(llm_provider="ollama", ollama_model="qwen2.5-coder:1.5b")
    assert isinstance(get_llm_provider(ollama_settings), OllamaProvider)

    bad_provider = Settings(llm_provider="openai")
    with pytest.raises(LLMConfigurationError, match="Invalid LLM_PROVIDER"):
        validate_llm_settings(bad_provider)

    bad_timeout = Settings(llm_provider="gemini", llm_timeout_seconds=0)
    with pytest.raises(LLMConfigurationError, match="LLM_TIMEOUT_SECONDS"):
        validate_llm_settings(bad_timeout)

    bad_retries = Settings(llm_provider="gemini", llm_max_retries=10)
    with pytest.raises(LLMConfigurationError, match="LLM_MAX_RETRIES"):
        validate_llm_settings(bad_retries)


# --- API Diagnostics Endpoints ---


def test_llm_api_endpoints_never_expose_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    secret_key = "AIzaSySuperSecretValueShouldNeverAppear"
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", secret_key)
    monkeypatch.setenv("GEMINI_MODEL", "gemini-2.0-flash")
    get_settings.cache_clear()

    try:
        app = create_app()
        with TestClient(app) as client:
            providers_resp = client.get("/api/llm/providers")
            assert providers_resp.status_code == 200
            body_text = providers_resp.text
            assert secret_key not in body_text
            data = providers_resp.json()
            assert data["configured_provider"] == "gemini"
            names = {p["provider"] for p in data["providers"]}
            assert names == {"gemini", "ollama"}

            health_resp = client.get("/api/llm/health")
            assert health_resp.status_code == 200
            assert secret_key not in health_resp.text
            h = health_resp.json()
            assert h["configured_provider"] == "gemini"
            assert h["selected_model"] == "gemini-2.0-flash"
            assert h["available"] is True
            assert h["status"] == "ok"
    finally:
        get_settings.cache_clear()


def test_llm_health_reports_not_configured_without_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "")
    get_settings.cache_clear()

    try:
        app = create_app()
        with TestClient(app) as client:
            h = client.get("/api/llm/health").json()
            assert h["configured_provider"] == "gemini"
            assert h["available"] is False
            assert h["status"] == "not_configured"
    finally:
        get_settings.cache_clear()
