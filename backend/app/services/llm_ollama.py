import json
import logging
import time
from typing import Any, TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from app.models.llm import (
    LLMError,
    LLMModelNotFoundError,
    LLMRequest,
    LLMResponse,
    LLMStructuredOutputError,
    LLMTimeoutError,
    LLMUnavailableError,
    ProviderHealthInfo,
    TokenUsage,
)

logger = logging.getLogger(__name__)
T = TypeVar("T", bound=BaseModel)


class OllamaProvider:
    """Optional local Ollama adapter communicating over the local HTTP API."""

    provider_name = "ollama"

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:11434",
        model_name: str = "qwen2.5-coder:1.5b",
        timeout_seconds: float = 60.0,
        max_retries: int = 1,
        http_client: httpx.Client | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self.model_name = model_name.strip()
        self._timeout_seconds = timeout_seconds
        self._max_retries = max(0, min(max_retries, 5))
        self._http_client = http_client

    def _client(self, timeout_seconds: float) -> tuple[httpx.Client, bool]:
        if self._http_client is not None:
            return self._http_client, False
        return httpx.Client(timeout=timeout_seconds, trust_env=False), True

    def _build_messages(self, request: LLMRequest) -> list[dict[str, str]]:
        messages: list[dict[str, str]] = []
        if request.system_prompt:
            messages.append({"role": "system", "content": request.system_prompt})
        for msg in request.messages:
            messages.append({"role": msg.role, "content": msg.content})
        return messages

    def _invoke(
        self,
        request: LLMRequest,
        response_schema: type[BaseModel] | None = None,
    ) -> LLMResponse:
        timeout = request.timeout_seconds or self._timeout_seconds
        payload: dict[str, Any] = {
            "model": self.model_name,
            "messages": self._build_messages(request),
            "stream": False,
            "options": {
                "temperature": request.temperature,
            },
        }
        if request.max_tokens is not None:
            payload["options"]["num_predict"] = request.max_tokens
        if response_schema is not None:
            payload["format"] = response_schema.model_json_schema()

        url = f"{self._base_url}/api/chat"
        last_error: LLMError | None = None

        for attempt in range(self._max_retries + 1):
            client, should_close = self._client(timeout)
            started = time.perf_counter()
            try:
                resp = client.post(url, json=payload, timeout=timeout)
                latency_ms = round((time.perf_counter() - started) * 1000.0, 2)

                if resp.status_code == 404:
                    raise LLMModelNotFoundError(
                        f"Ollama model '{self.model_name}' is not available locally. "
                        f"Pull it manually with: ollama pull {self.model_name}",
                        provider=self.provider_name,
                        code="model_not_found",
                        status_code=404,
                        retryable=False,
                    )
                if resp.status_code >= 500:
                    raise LLMUnavailableError(
                        f"Ollama server error ({resp.status_code}): {resp.text[:300]}",
                        provider=self.provider_name,
                        code="server_error",
                        status_code=resp.status_code,
                        retryable=True,
                    )
                if resp.status_code >= 400:
                    raise LLMError(
                        f"Ollama request rejected ({resp.status_code}): {resp.text[:300]}",
                        provider=self.provider_name,
                        code="bad_request",
                        status_code=resp.status_code,
                        retryable=False,
                    )

                data = resp.json()
                message = data.get("message") or {}
                content = message.get("content") or ""
                prompt_tokens = data.get("prompt_eval_count")
                completion_tokens = data.get("eval_count")
                total_tokens = (
                    (prompt_tokens or 0) + (completion_tokens or 0)
                    if (prompt_tokens is not None or completion_tokens is not None)
                    else None
                )

                logger.info(
                    "Ollama call succeeded (model=%s, latency=%.1fms, total_tokens=%s)",
                    self.model_name,
                    latency_ms,
                    total_tokens,
                )
                return LLMResponse(
                    provider=self.provider_name,
                    model=self.model_name,
                    content=content,
                    latency_ms=latency_ms,
                    usage=TokenUsage(
                        prompt_tokens=prompt_tokens,
                        completion_tokens=completion_tokens,
                        total_tokens=total_tokens,
                    ),
                    finish_reason=data.get("done_reason"),
                )
            except LLMError as exc:
                last_error = exc
                if not exc.retryable or attempt >= self._max_retries:
                    raise
            except httpx.TimeoutException as exc:
                last_error = LLMTimeoutError(
                    f"Ollama request timed out after {timeout}s.",
                    provider=self.provider_name,
                    code="timeout",
                    status_code=504,
                    retryable=True,
                )
                if attempt >= self._max_retries:
                    raise last_error from exc
            except httpx.ConnectError as exc:
                raise LLMUnavailableError(
                    f"Cannot connect to Ollama at {self._base_url}. Ensure Ollama is running.",
                    provider=self.provider_name,
                    code="service_unavailable",
                    status_code=503,
                    retryable=False,
                ) from exc
            except (httpx.HTTPError, ValueError) as exc:
                last_error = LLMUnavailableError(
                    f"Ollama communication error: {exc}",
                    provider=self.provider_name,
                    code="provider_error",
                    retryable=True,
                )
                if attempt >= self._max_retries:
                    raise last_error from exc
            finally:
                if should_close:
                    client.close()

            time.sleep(min(2.0 ** attempt * 0.25, 2.0))

        assert last_error is not None
        raise last_error

    def generate(self, request: LLMRequest) -> LLMResponse:
        return self._invoke(request, response_schema=None)

    def generate_structured(self, request: LLMRequest, schema: type[T]) -> tuple[LLMResponse, T]:
        response = self._invoke(request, response_schema=schema)
        try:
            payload = json.loads(response.content)
            validated = schema.model_validate(payload)
        except (json.JSONDecodeError, ValidationError) as exc:
            raise LLMStructuredOutputError(
                f"Ollama returned invalid structured JSON for {schema.__name__}: {exc}",
                provider=self.provider_name,
                code="invalid_structured_output",
                retryable=False,
            ) from exc

        response.parsed = validated.model_dump()
        return response, validated

    def health_check(self) -> ProviderHealthInfo:
        """Query `/api/tags` to check whether Ollama is running and the model is installed."""
        client, should_close = self._client(min(self._timeout_seconds, 5.0))
        try:
            resp = client.get(f"{self._base_url}/api/tags")
            if resp.status_code != 200:
                return ProviderHealthInfo(
                    provider=self.provider_name,
                    configured=True,
                    available=False,
                    selected_model=self.model_name,
                    status="error",
                    detail=f"Ollama responded with HTTP {resp.status_code}.",
                )
            data = resp.json()
            models = [m.get("name", "") for m in data.get("models", []) if isinstance(m, dict)]
            # Match exact tag or implicit `:latest`
            found = any(
                m == self.model_name or m == f"{self.model_name}:latest"
                for m in models
            )
            if not found:
                return ProviderHealthInfo(
                    provider=self.provider_name,
                    configured=True,
                    available=False,
                    selected_model=self.model_name,
                    status="model_missing",
                    detail=(
                        f"Ollama is running, but model '{self.model_name}' is not installed. "
                        f"Pull it manually with: ollama pull {self.model_name}"
                    ),
                    available_models=models,
                )
            return ProviderHealthInfo(
                provider=self.provider_name,
                configured=True,
                available=True,
                selected_model=self.model_name,
                status="ok",
                detail="Ollama is running and the configured model is installed.",
                available_models=models,
            )
        except httpx.ConnectError:
            return ProviderHealthInfo(
                provider=self.provider_name,
                configured=True,
                available=False,
                selected_model=self.model_name,
                status="unavailable",
                detail=f"Ollama service is not reachable at {self._base_url}.",
            )
        except httpx.TimeoutException:
            return ProviderHealthInfo(
                provider=self.provider_name,
                configured=True,
                available=False,
                selected_model=self.model_name,
                status="unavailable",
                detail=f"Timed out connecting to Ollama at {self._base_url}.",
            )
        except Exception as exc:
            return ProviderHealthInfo(
                provider=self.provider_name,
                configured=True,
                available=False,
                selected_model=self.model_name,
                status="error",
                detail=f"Failed to check Ollama health: {exc}",
            )
        finally:
            if should_close:
                client.close()
