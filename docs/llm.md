# LLM Provider Integration (Phase 4)

## Overview

Phase 4 adds a provider-independent LLM gateway (`backend/app/services/llm_gateway.py`) implementing a shared `LLMProvider` interface (`backend/app/models/llm.py`) for:

1. **Google Gemini API** (default reasoning & coding provider) via the official `google-genai` Python SDK.
2. **Ollama** (optional local provider) via the local HTTP API (`/api/tags` and `/api/chat`).

Both adapters support plain text generation, Pydantic-validated structured JSON output, timeouts, bounded retries for transient failures only, normalized errors, secret redaction, latency measurement, and token usage reporting where available. Providers never silently fall back to another provider after a failure.

## Configuration

Set these variables in `.env` (never commit `.env` to Git):

```env
LLM_PROVIDER=gemini
GEMINI_API_KEY=your_key_here
GEMINI_MODEL=gemini-2.0-flash
OLLAMA_BASE_URL=http://127.0.0.1:11434
OLLAMA_MODEL=qwen2.5-coder:1.5b
LLM_TIMEOUT_SECONDS=60
LLM_MAX_RETRIES=2
```

## Google Gemini Setup

1. Create an API key in Google AI Studio.
2. Set `GEMINI_API_KEY` in `.env` and `LLM_PROVIDER=gemini`.
3. Set `GEMINI_MODEL` to a model currently eligible for your tier/quota (e.g., verify availability in Google AI Studio).
4. **Quota note:** API usage is **not** assumed to be unlimited or always free. Free-tier rate limits, daily quotas, and eligible model lists can change.

## Ollama Local Setup (Optional)

Recommended lightweight quantized coding model for an **8 GB unified-memory Apple Silicon Mac**: `qwen2.5-coder:1.5b`.

1. Ensure Ollama is running natively on macOS (`ollama serve` or launch the Ollama app).
2. Manually pull the model when desired (DevPilot AI **never** auto-downloads models at startup):
   ```bash
   ollama pull qwen2.5-coder:1.5b
   ```
3. Switch provider in `.env`:
   ```env
   LLM_PROVIDER=ollama
   ```
4. **Hardware note:** Do not load multiple local models simultaneously, and avoid running Ollama alongside resource-intensive Docker tests on 8 GB RAM.

## Diagnostic Endpoints

- `GET /api/llm/providers` — Lists supported providers (`gemini`, `ollama`), configuration state, selected model, availability, and safe error details.
- `GET /api/llm/health` — Returns health status for the active configured provider plus per-provider status.

Neither endpoint exposes API keys, tokens, or sensitive config values, and neither triggers billable model-generation requests.

## Normalized Errors & Retries

All adapters normalize failures into typed `LLMError` subclasses with secret redaction:
- `LLMConfigurationError` (not retryable)
- `LLMAuthenticationError` (not retryable)
- `LLMQuotaExhaustedError` (not retryable)
- `LLMModelNotFoundError` (not retryable)
- `LLMStructuredOutputError` (not retryable)
- `LLMRateLimitError` (retryable up to `LLM_MAX_RETRIES`)
- `LLMTimeoutError` (retryable up to `LLM_MAX_RETRIES`)
- `LLMUnavailableError` (retryable only for transient 5xx/network errors)
