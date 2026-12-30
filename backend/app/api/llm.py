from fastapi import APIRouter

from app.config import get_settings
from app.models.llm import LLMHealthResponse, ProvidersListResponse
from app.services.llm_gateway import check_llm_health, list_providers

router = APIRouter(prefix="/api/llm", tags=["llm"])


@router.get("/providers", response_model=ProvidersListResponse)
def get_llm_providers() -> ProvidersListResponse:
    """Return supported LLM providers and their secret-free availability status."""
    return list_providers(get_settings())


@router.get("/health", response_model=LLMHealthResponse)
def get_llm_health() -> LLMHealthResponse:
    """Return health diagnostics for the active configured LLM provider."""
    return check_llm_health(get_settings())
