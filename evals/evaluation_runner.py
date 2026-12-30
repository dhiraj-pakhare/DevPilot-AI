"""Reproducible benchmark loader, metric calculator, and report generator for DevPilot AI."""

from __future__ import annotations

import json
import statistics
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REQUIRED_CATEGORIES: dict[str, int] = {
    "bug_fix": 15,
    "feature": 10,
    "test_gen": 10,
    "refactor": 5,
}


@dataclass(frozen=True)
class BenchmarkCase:
    task_id: str
    category: str
    difficulty: str
    fixture: str
    issue_description: str
    expected_behavior: str
    acceptance_criteria: list[str]
    expected_files: list[str]
    validation_hint: str


@dataclass(frozen=True)
class CaseResult:
    task_id: str
    category: str
    outcome: str  # completed | partial | failed | environment_error | timed_out | unsupported
    tests_passed: bool
    patch_accepted: bool
    regression_detected: bool
    expected_files: list[str]
    modified_files: list[str]
    debug_attempts: int
    duration_ms: float
    provider: str | None = None
    model: str | None = None
    total_tokens: int | None = None
    estimated_cost_usd: float | None = None


def load_benchmark(benchmark_path: str | Path) -> list[BenchmarkCase]:
    path = Path(benchmark_path)
    cases: list[BenchmarkCase] = []
    seen_ids: set[str] = set()

    for line_no, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw.strip()
        if not line:
            continue
        data = json.loads(line)
        task_id = str(data["task_id"])
        if task_id in seen_ids:
            raise ValueError(f"Duplicate task_id '{task_id}' at line {line_no}")
        seen_ids.add(task_id)
        cases.append(
            BenchmarkCase(
                task_id=task_id,
                category=str(data["category"]),
                difficulty=str(data["difficulty"]),
                fixture=str(data["fixture"]),
                issue_description=str(data["issue_description"]),
                expected_behavior=str(data["expected_behavior"]),
                acceptance_criteria=list(data.get("acceptance_criteria") or []),
                expected_files=list(data.get("expected_files") or []),
                validation_hint=str(data.get("validation_hint") or ""),
            )
        )
    return cases


def validate_benchmark_distribution(cases: list[BenchmarkCase]) -> dict[str, int]:
    counts = dict(Counter(c.category for c in cases))
    if counts != REQUIRED_CATEGORIES:
        raise ValueError(
            f"Benchmark category distribution mismatch: got {counts}, expected {REQUIRED_CATEGORIES}"
        )
    return counts


def _safe_rate(numerator: int, denominator: int) -> float | None:
    if denominator <= 0:
        return None
    return round(numerator / denominator, 4)


def compute_metrics(results: list[CaseResult]) -> dict[str, Any]:
    """Compute exact benchmark metrics with explicit denominators (no fabricated values)."""
    total = len(results)
    outcome_counts = dict(Counter(r.outcome for r in results))
    agent_evaluated = [
        r for r in results if r.outcome not in {"environment_error", "unsupported"}
    ]
    denom = len(agent_evaluated)

    completed = sum(1 for r in agent_evaluated if r.outcome == "completed")
    tests_passed = sum(1 for r in agent_evaluated if r.tests_passed)
    patches_accepted = sum(1 for r in agent_evaluated if r.patch_accepted)
    regressions = sum(1 for r in agent_evaluated if r.regression_detected)

    loc_hits = 0
    for r in agent_evaluated:
        if r.expected_files and set(r.expected_files).intersection(set(r.modified_files)):
            loc_hits += 1

    retried = [r for r in agent_evaluated if r.debug_attempts > 0]
    retry_recovered = sum(1 for r in retried if r.tests_passed)

    durations = [r.duration_ms for r in agent_evaluated if r.duration_ms >= 0]
    tokens = [r.total_tokens for r in agent_evaluated if r.total_tokens is not None]
    costs = [r.estimated_cost_usd for r in agent_evaluated if r.estimated_cost_usd is not None]

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "total_cases": total,
        "agent_evaluated_cases": denom,
        "outcome_counts": outcome_counts,
        "task_completion_rate": _safe_rate(completed, denom),
        "test_pass_rate": _safe_rate(tests_passed, denom),
        "patch_acceptance_rate": _safe_rate(patches_accepted, denom),
        "regression_rate": _safe_rate(regressions, denom),
        "file_localization_accuracy": _safe_rate(loc_hits, denom),
        "retry_recovery_rate": _safe_rate(retry_recovered, len(retried)),
        "mean_duration_ms": round(statistics.fmean(durations), 2) if durations else None,
        "median_duration_ms": round(statistics.median(durations), 2) if durations else None,
        "avg_token_usage": round(statistics.fmean(tokens), 2) if tokens else None,
        "estimated_cost_per_task_usd": round(statistics.fmean(costs), 6) if costs else None,
    }


def render_markdown_report(metrics: dict[str, Any], results: list[CaseResult]) -> str:
    def _fmt(val: Any) -> str:
        return "N/A" if val is None else str(val)

    lines = [
        "# DevPilot AI Evaluation Report",
        "",
        f"Generated: `{metrics['generated_at']}`",
        "",
        "## Summary Metrics",
        "",
        "| Metric | Value |",
        "| --- | --- |",
        f"| Total cases | {metrics['total_cases']} |",
        f"| Agent-evaluated cases | {metrics['agent_evaluated_cases']} |",
        f"| Task completion rate | {_fmt(metrics['task_completion_rate'])} |",
        f"| Test pass rate | {_fmt(metrics['test_pass_rate'])} |",
        f"| Patch acceptance rate | {_fmt(metrics['patch_acceptance_rate'])} |",
        f"| Regression rate | {_fmt(metrics['regression_rate'])} |",
        f"| File localization accuracy | {_fmt(metrics['file_localization_accuracy'])} |",
        f"| Retry recovery rate | {_fmt(metrics['retry_recovery_rate'])} |",
        f"| Mean duration (ms) | {_fmt(metrics['mean_duration_ms'])} |",
        f"| Median duration (ms) | {_fmt(metrics['median_duration_ms'])} |",
        f"| Average token usage | {_fmt(metrics['avg_token_usage'])} |",
        f"| Estimated cost / task (USD) | {_fmt(metrics['estimated_cost_per_task_usd'])} |",
        "",
        "## Outcomes",
        "",
        f"`{json.dumps(metrics['outcome_counts'])}`",
        "",
        "## Per-Case Results",
        "",
        "| Task ID | Category | Outcome | Tests Passed | Debug Attempts | Duration (ms) |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for r in results:
        lines.append(
            f"| {r.task_id} | {r.category} | {r.outcome} | {r.tests_passed} | {r.debug_attempts} | {r.duration_ms:.1f} |"
        )
    return "\n".join(lines) + "\n"


def write_reports(
    output_dir: str | Path,
    results: list[CaseResult],
) -> tuple[Path, Path]:
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    metrics = compute_metrics(results)
    json_path = out / "evaluation_report.json"
    md_path = out / "evaluation_report.md"

    json_path.write_text(
        json.dumps({"metrics": metrics, "results": [asdict(r) for r in results]}, indent=2),
        encoding="utf-8",
    )
    md_path.write_text(render_markdown_report(metrics, results), encoding="utf-8")
    return json_path, md_path
