import json
import logging
import time
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from app.models.llm import (
    LLMAuthenticationError,
    LLMConfigurationError,
    LLMError,
    LLMModelNotFoundError,
    LLMQuotaExhaustedError,
    LLMRateLimitError,
    LLMRequest,
    LLMResponse,
    LLMStructuredOutputError,
    LLMTimeoutError,
    LLMUnavailableError,
    ProviderHealthInfo,
    TokenUsage,
    redact_secrets,
)

logger = logging.getLogger(__name__)
T = TypeVar("T", bound=BaseModel)


class GeminiProvider:
    """Google Gemini adapter using the official `google-genai` Python SDK."""

    provider_name = "gemini"

    def __init__(
        self,
        api_key: str,
        model_name: str = "gemini-2.0-flash",
        timeout_seconds: float = 60.0,
        max_retries: int = 2,
        client: Any | None = None,
    ) -> None:
        self._api_key = api_key.strip()
        self.model_name = model_name.strip()
        self._timeout_seconds = timeout_seconds
        self._max_retries = max(0, min(max_retries, 5))
        self._client = client

    def _get_client(self, timeout_seconds: float) -> Any:
        if self._client is not None:
            return self._client
        if not self._api_key:
            raise LLMAuthenticationError(
                "GEMINI_API_KEY is not configured. Set it in .env to use Gemini.",
                provider=self.provider_name,
                code="missing_api_key",
                status_code=401,
                retryable=False,
            )
        try:
            from google import genai
            from google.genai import types
        except ImportError as exc:
            raise LLMConfigurationError(
                "The 'google-genai' SDK is not installed.",
                provider=self.provider_name,
                code="missing_sdk",
                retryable=False,
            ) from exc

        http_options = types.HttpOptions(timeout=int(timeout_seconds * 1000))
        return genai.Client(api_key=self._api_key, http_options=http_options)

    def _classify_error(self, exc: Exception) -> LLMError:
        secrets = [self._api_key] if self._api_key else []
        raw_msg = str(exc)
        lower = raw_msg.lower()
        status_code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
        if not isinstance(status_code, int):
            status_code = None

        if isinstance(exc, LLMError):
            return exc

        if isinstance(exc, TimeoutError) or "timeout" in lower or "timed out" in lower:
            return LLMTimeoutError(
                f"Gemini request timed out: {raw_msg}",
                provider=self.provider_name,
                code="timeout",
                status_code=504,
                retryable=True,
                secrets=secrets,
            )

        if status_code in {401, 403} or "api_key_invalid" in lower or "invalid api key" in lower or "unauthenticated" in lower:
            return LLMAuthenticationError(
                f"Gemini authentication failed: {raw_msg}",
                provider=self.provider_name,
                code="auth_error",
                status_code=status_code or 401,
                retryable=False,
                secrets=secrets,
            )

        if "quota" in lower or "billing" in lower or "exceeded your current quota" in lower:
            return LLMQuotaExhaustedError(
                f"Gemini quota exhausted: {raw_msg}",
                provider=self.provider_name,
                code="quota_exhausted",
                status_code=status_code or 429,
                retryable=False,
                secrets=secrets,
            )

        if status_code == 429 or "rate limit" in lower or "resource_exhausted" in lower:
            return LLMRateLimitError(
                f"Gemini rate limit exceeded: {raw_msg}",
                provider=self.provider_name,
                code="rate_limited",
                status_code=429,
                retryable=True,
                secrets=secrets,
            )

        if status_code == 404 or "not found" in lower:
            return LLMModelNotFoundError(
                f"Gemini model '{self.model_name}' not found or unavailable: {raw_msg}",
                provider=self.provider_name,
                code="model_not_found",
                status_code=404,
                retryable=False,
                secrets=secrets,
            )

        return LLMUnavailableError(
            f"Gemini request failed: {raw_msg}",
            provider=self.provider_name,
            code="provider_error",
            status_code=status_code,
            retryable=status_code in {500, 502, 503, 504} if status_code else True,
            secrets=secrets,
        )

    def _build_contents(self, request: LLMRequest) -> tuple[str | None, list[dict[str, Any]]]:
        system_parts: list[str] = []
        if request.system_prompt:
            system_parts.append(request.system_prompt)
        contents: list[dict[str, Any]] = []
        for msg in request.messages:
            if msg.role == "system":
                system_parts.append(msg.content)
            else:
                role = "model" if msg.role == "assistant" else "user"
                contents.append({"role": role, "parts": [{"text": msg.content}]})
        system_instruction = "\n\n".join(system_parts) if system_parts else None
        return system_instruction, contents

    def _invoke(
        self,
        request: LLMRequest,
        response_schema: type[BaseModel] | None = None,
    ) -> LLMResponse:
        timeout = request.timeout_seconds or self._timeout_seconds
        client = self._get_client(timeout)
        system_instruction, contents = self._build_contents(request)

        config_kwargs: dict[str, Any] = {"temperature": request.temperature}
        if system_instruction:
            config_kwargs["system_instruction"] = system_instruction
        if request.max_tokens is not None:
            config_kwargs["max_output_tokens"] = request.max_tokens
        if response_schema is not None:
            config_kwargs["response_mime_type"] = "application/json"
            config_kwargs["response_schema"] = response_schema

        try:
            from google.genai import types

            gen_config = types.GenerateContentConfig(**config_kwargs)
        except Exception:
            gen_config = config_kwargs

        last_error: LLMError | None = None
        for attempt in range(self._max_retries + 1):
            started = time.perf_counter()
            try:
                raw_response = client.models.generate_content(
                    model=self.model_name,
                    contents=contents,
                    config=gen_config,
                )
                latency_ms = round((time.perf_counter() - started) * 1000.0, 2)
                text = getattr(raw_response, "text", None) or ""
                usage_meta = getattr(raw_response, "usage_metadata", None)
                usage = TokenUsage(
                    prompt_tokens=getattr(usage_meta, "prompt_token_count", None) if usage_meta else None,
                    completion_tokens=(
                        getattr(usage_meta, "candidates_token_count", None) if usage_meta else None
                    ),
                    total_tokens=getattr(usage_meta, "total_token_count", None) if usage_meta else None,
                )
                finish_reason = None
                candidates = getattr(raw_response, "candidates", None)
                if candidates and len(candidates) > 0:
                    fr = getattr(candidates[0], "finish_reason", None)
                    finish_reason = str(fr) if fr is not None else None

                logger.info(
                    "Gemini call succeeded (model=%s, latency=%.1fms, total_tokens=%s)",
                    self.model_name,
                    latency_ms,
                    usage.total_tokens,
                )
                return LLMResponse(
                    provider=self.provider_name,
                    model=self.model_name,
                    content=text,
                    latency_ms=latency_ms,
                    usage=usage,
                    finish_reason=finish_reason,
                )
            except Exception as exc:
                err = self._classify_error(exc)
                last_error = err
                if not err.retryable or attempt >= self._max_retries:
                    logger.warning(
                        "Gemini call failed (attempt=%d/%d, code=%s): %s",
                        attempt + 1,
                        self._max_retries + 1,
                        err.code,
                        redact_secrets(err.message, [self._api_key] if self._api_key else []),
                    )
                    raise err from exc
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
                f"Gemini returned invalid structured JSON for {schema.__name__}: {exc}",
                provider=self.provider_name,
                code="invalid_structured_output",
                retryable=False,
            ) from exc

        response.parsed = validated.model_dump()
        return response, validated

    def health_check(self) -> ProviderHealthInfo:
        """Check configuration without making an expensive generation call."""
        if not self.model_name:
            return ProviderHealthInfo(
                provider=self.provider_name,
                configured=False,
                available=False,
                selected_model="",
                status="not_configured",
                detail="GEMINI_MODEL is not configured.",
            )
        if not self._api_key:
            return ProviderHealthInfo(
                provider=self.provider_name,
                configured=False,
                available=False,
                selected_model=self.model_name,
                status="not_configured",
                detail="GEMINI_API_KEY is not set. Add it to .env to enable Gemini.",
            )
        return ProviderHealthInfo(
            provider=self.provider_name,
            configured=True,
            available=True,
            selected_model=self.model_name,
            status="ok",
            detail="API key configured (live quota and model access are not probed during health checks).",
        )
