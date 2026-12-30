from app.config import Settings
from app.models.llm import (
    LLMConfigurationError,
    LLMHealthResponse,
    LLMProvider,
    ProviderHealthInfo,
    ProvidersListResponse,
)
from app.services.llm_gemini import GeminiProvider
from app.services.llm_ollama import OllamaProvider

SUPPORTED_PROVIDERS: tuple[str, ...] = ("gemini", "ollama")


def validate_llm_settings(settings: Settings) -> str:
    """Validate LLM gateway settings and return the normalized provider name."""
    provider = settings.llm_provider.strip().lower()
    if provider not in SUPPORTED_PROVIDERS:
        raise LLMConfigurationError(
            f"Invalid LLM_PROVIDER '{settings.llm_provider}'. Expected one of: {', '.join(SUPPORTED_PROVIDERS)}.",
            provider=provider or "unknown",
            code="invalid_provider",
            retryable=False,
        )
    if settings.llm_timeout_seconds <= 0 or settings.llm_timeout_seconds > 300:
        raise LLMConfigurationError(
            "LLM_TIMEOUT_SECONDS must be greater than 0 and at most 300.",
            provider=provider,
            code="invalid_timeout",
            retryable=False,
        )
    if settings.llm_max_retries < 0 or settings.llm_max_retries > 5:
        raise LLMConfigurationError(
            "LLM_MAX_RETRIES must be between 0 and 5.",
            provider=provider,
            code="invalid_retries",
            retryable=False,
        )
    return provider


def build_gemini_provider(settings: Settings) -> GeminiProvider:
    return GeminiProvider(
        api_key=settings.gemini_api_key,
        model_name=settings.gemini_model,
        timeout_seconds=settings.llm_timeout_seconds,
        max_retries=settings.llm_max_retries,
    )


def build_ollama_provider(settings: Settings) -> OllamaProvider:
    return OllamaProvider(
        base_url=settings.ollama_base_url,
        model_name=settings.ollama_model,
        timeout_seconds=settings.llm_timeout_seconds,
        max_retries=settings.llm_max_retries,
    )


def get_llm_provider(settings: Settings, provider_override: str | None = None) -> LLMProvider:
    """Return the configured LLM provider adapter without silent fallback."""
    if provider_override is not None:
        provider_name = provider_override.strip().lower()
        if provider_name not in SUPPORTED_PROVIDERS:
            raise LLMConfigurationError(
                f"Invalid provider override '{provider_override}'. Expected one of: {', '.join(SUPPORTED_PROVIDERS)}.",
                provider=provider_name or "unknown",
                code="invalid_provider",
                retryable=False,
            )
    else:
        provider_name = validate_llm_settings(settings)

    if provider_name == "gemini":
        return build_gemini_provider(settings)
    return build_ollama_provider(settings)


def list_providers(settings: Settings) -> ProvidersListResponse:
    """Return secret-free status for all supported LLM providers."""
    configured = settings.llm_provider.strip().lower()
    providers: list[ProviderHealthInfo] = [
        build_gemini_provider(settings).health_check(),
        build_ollama_provider(settings).health_check(),
    ]
    return ProvidersListResponse(configured_provider=configured, providers=providers)


def check_llm_health(settings: Settings) -> LLMHealthResponse:
    """Return health status for the active configured provider and all adapters."""
    configured = settings.llm_provider.strip().lower()
    providers: list[ProviderHealthInfo] = [
        build_gemini_provider(settings).health_check(),
        build_ollama_provider(settings).health_check(),
    ]

    try:
        validate_llm_settings(settings)
    except LLMConfigurationError as exc:
        return LLMHealthResponse(
            configured_provider=configured,
            status="error",
            available=False,
            selected_model="",
            detail=exc.message,
            providers=providers,
        )

    active = next((p for p in providers if p.provider == configured), providers[0])
    return LLMHealthResponse(
        configured_provider=configured,
        status=active.status,
        available=active.available,
        selected_model=active.selected_model,
        detail=active.detail,
        providers=providers,
    )
