# Evaluation Benchmark (Phase 11)

## Dataset (`evals/benchmark.jsonl`)

Reproducible 40-case benchmark across four categories:
- **15** `bug_fix` tasks
- **10** `feature` tasks
- **10** `test_gen` tasks
- **5** `refactor` tasks

Each record defines `task_id`, `category`, `difficulty`, `fixture`, `issue_description`, `expected_behavior`, `acceptance_criteria`, `expected_files`, and `validation_hint`.

## Metrics & Denominators (`evals/evaluation_runner.py`)

Environment failures (`environment_error`) and unsupported tasks (`unsupported`) are **excluded** from the agent-evaluated denominator and reported separately.

- `task_completion_rate`: `completed / agent_evaluated_cases`
- `test_pass_rate`: `tests_passed / agent_evaluated_cases`
- `patch_acceptance_rate`: `patch_accepted / agent_evaluated_cases`
- `regression_rate`: `regressions / agent_evaluated_cases`
- `file_localization_accuracy`: cases touching ≥1 expected file / `agent_evaluated_cases`
- `retry_recovery_rate`: retried cases passing tests / total retried cases
- `mean_duration_ms`, `median_duration_ms`, `avg_token_usage`, `estimated_cost_per_task_usd` (null when unavailable)

## Execution Status

**No live benchmark run has been executed yet** (requires configured `GEMINI_API_KEY` or running Ollama + Docker Desktop daemon). Metric formulas and JSON/Markdown report generation are verified with deterministic unit tests in `backend/tests/test_security_and_evals.py`. No benchmark results are fabricated.
