# Observability (Phase 11)

## Correlation IDs & Structured Logging

- HTTP middleware in `backend/app/main.py` reads or generates `X-Correlation-ID`, stores it in a `contextvars.ContextVar` (`backend/app/observability/tracing.py`), and echoes it on every response.
- `RedactingJsonFormatter` outputs compact JSON logs containing `timestamp`, `level`, `logger`, `message`, `correlation_id`, and redacted exception traces without logging API tokens or full source files.

## Lightweight Metrics (`GET /api/metrics`)

Computes real persisted metrics directly from SQLite (no Prometheus/Grafana/Redis required on 8 GB unified RAM):
- `total_repositories`, `total_tasks`, `total_pull_requests`, `total_test_runs`, `total_debug_attempts`
- `task_status_counts`, `test_status_counts`, `failure_category_counts`, `provider_usage_counts`
- `total_tokens_consumed` (summed from `execution_metadata.llm_calls`)
- `avg_execution_duration_ms`, `avg_debug_attempts_per_task` (`null` when no data exists)
- `benchmark_status` (`"not_run"` until a live evaluation run is executed)
