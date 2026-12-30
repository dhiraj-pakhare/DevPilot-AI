import re
from typing import Any, Literal, Protocol, TypeVar

from pydantic import BaseModel, Field

T = TypeVar("T", bound=BaseModel)


def redact_secrets(text: str, secrets: list[str] | None = None) -> str:
    """Remove known API keys and common Google/Bearer secret patterns from strings."""
    cleaned = text
    if secrets:
        for secret in secrets:
            if secret and len(secret) >= 6:
                cleaned = cleaned.replace(secret, "[REDACTED]")
    # Redact Google API keys (AIza...) and Bearer tokens even if echoed unexpectedly.
    cleaned = re.sub(r"AIza[0-9A-Za-z\-_]{20,}", "[REDACTED_KEY]", cleaned)
    cleaned = re.sub(r"(?i)bearer\s+[A-Za-z0-9\-._~+/]+=*", "Bearer [REDACTED]", cleaned)
    cleaned = re.sub(r"(?i)(api[_-]?key\s*[=:]\s*)['\"]?[^'\"\s&]+['\"]?", r"\1[REDACTED]", cleaned)
    return cleaned


class LLMMessage(BaseModel):
    """Single message in a provider-independent LLM conversation."""

    role: Literal["system", "user", "assistant"]
    content: str = Field(..., min_length=1)


class LLMRequest(BaseModel):
    """Provider-independent LLM generation request."""

    messages: list[LLMMessage] = Field(..., min_length=1)
    system_prompt: str | None = None
    temperature: float = Field(default=0.1, ge=0.0, le=2.0)
    max_tokens: int | None = Field(default=None, ge=1, le=32768)
    timeout_seconds: float | None = Field(default=None, gt=0.0, le=300.0)


class TokenUsage(BaseModel):
    """Normalized token usage metrics when provided by the backend."""

    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None


class LLMResponse(BaseModel):
    """Provider-independent LLM generation response."""

    provider: str
    model: str
    content: str
    parsed: dict[str, Any] | None = None
    latency_ms: float
    usage: TokenUsage = Field(default_factory=TokenUsage)
    finish_reason: str | None = None


class ProviderHealthInfo(BaseModel):
    """Safe, secret-free diagnostic status for a single LLM provider."""

    provider: str
    configured: bool
    available: bool
    selected_model: str
    status: Literal["ok", "not_configured", "unavailable", "model_missing", "error"]
    detail: str | None = None
    available_models: list[str] | None = None


class ProvidersListResponse(BaseModel):
    """List of supported providers and the active configured provider."""

    configured_provider: str
    providers: list[ProviderHealthInfo]


class LLMHealthResponse(BaseModel):
    """Health report for the currently selected LLM provider."""

    configured_provider: str
    status: Literal["ok", "not_configured", "unavailable", "model_missing", "error"]
    available: bool
    selected_model: str
    detail: str | None = None
    providers: list[ProviderHealthInfo]


# --- Normalized LLM Errors ---


class LLMError(Exception):
    """Base normalized exception raised by all LLM adapters."""

    def __init__(
        self,
        message: str,
        *,
        provider: str,
        code: str = "llm_error",
        status_code: int | None = None,
        retryable: bool = False,
        secrets: list[str] | None = None,
    ) -> None:
        safe_message = redact_secrets(message, secrets)
        super().__init__(safe_message)
        self.message = safe_message
        self.provider = provider
        self.code = code
        self.status_code = status_code
        self.retryable = retryable


class LLMConfigurationError(LLMError):
    """Raised when provider configuration is invalid or incomplete."""


class LLMAuthenticationError(LLMError):
    """Raised when API credentials are missing or rejected."""


class LLMRateLimitError(LLMError):
    """Raised when the provider throttles requests (HTTP 429)."""


class LLMQuotaExhaustedError(LLMError):
    """Raised when the provider reports exhausted quota."""


class LLMTimeoutError(LLMError):
    """Raised when a provider request exceeds the configured timeout."""


class LLMUnavailableError(LLMError):
    """Raised when the provider service cannot be reached."""


class LLMModelNotFoundError(LLMError):
    """Raised when the requested model does not exist or is not installed."""


class LLMStructuredOutputError(LLMError):
    """Raised when structured JSON output cannot be parsed or fails schema validation."""


class LLMProvider(Protocol):
    """Common provider-independent interface for all LLM adapters."""

    provider_name: str
    model_name: str

    def generate(self, request: LLMRequest) -> LLMResponse:
        """Generate a text completion."""

    def generate_structured(self, request: LLMRequest, schema: type[T]) -> tuple[LLMResponse, T]:
        """Generate and validate a structured JSON response against a Pydantic schema."""

    def health_check(self) -> ProviderHealthInfo:
        """Return lightweight availability diagnostics without expensive generation calls."""
