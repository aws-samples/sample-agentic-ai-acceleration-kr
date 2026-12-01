"""Shared fixtures and helpers for the Strands Evals harness.

- EvalBuilder: a SessionBuilder subclass that adds OTEL trace attributes so
  trace-level evaluators can find each case's spans. It inherits the full
  production agent (spec, tools, prompt, model + caching, guardrails).
- load_cases(): reads evals/cases/*.json (or $KGAGENT_EVAL_CASES).
- run_experiment(): runs cases in parallel.
- save_report(): one self-contained JSON per run in evals/reports/ — scores per
  evaluator, real token usage, and a flattened tool trajectory per case.

The agent talks to a real graph backend (NEPTUNE_ENDPOINT -> Neptune, else a
local Neo4j) and real Bedrock models; set GRAPH_SPEC to the dataset's spec.
"""

from __future__ import annotations

import asyncio
import json
import os
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml
from strands_evals import Case, Experiment

from kgagent.core.builder import SessionBuilder
from kgagent.core.config import AgentConfig

EVALS_DIR = Path(__file__).resolve().parent
REPORTS_DIR = EVALS_DIR / "reports"
DEFAULT_WORKERS = int(os.environ.get("KGAGENT_EVAL_WORKERS", "6"))
# Judge default: Claude Sonnet 5. Evaluators return structured output, which Strands
# gets by FORCING a tool call; the 5.5-generation models reject forced tool_choice, so
# Strands falls back to auto tool choice and the judge sometimes answers in prose —
# measured on this eval set: 6 of 22 FaithfulnessEvaluator calls errored on Sonnet 5.5,
# 0 on Sonnet 5. Errors are excluded from averages either way (see summarize()).
JUDGE_MODEL = os.environ.get("KGAGENT_JUDGE_MODEL", "global.anthropic.claude-sonnet-5")
_JUDGE_ERROR = "Evaluator error"


@pytest.fixture(scope="session")
def config() -> AgentConfig:
    return AgentConfig.from_env()


@pytest.fixture(scope="session")
def memory_exporter():
    from strands_evals.telemetry import StrandsEvalsTelemetry

    return StrandsEvalsTelemetry().setup_in_memory_exporter().in_memory_exporter


def load_cases() -> list[Case]:
    """Cases from $KGAGENT_EVAL_CASES (a file or directory), default evals/cases/.

    $KGAGENT_EVAL_LIMIT=N keeps the first N (a cheap pipeline check);
    $KGAGENT_EVAL_ONLY=name1,name2 runs just those cases.
    """
    src = Path(os.environ.get("KGAGENT_EVAL_CASES", EVALS_DIR / "cases"))
    files = sorted(src.glob("*.json")) if src.is_dir() else [src]
    cases: list[Case] = []
    for path in files:
        for item in json.loads(path.read_text(encoding="utf-8")):
            cases.append(
                Case(
                    name=item["name"],
                    input=item["input"],
                    expected_output=item.get("expected_output"),
                    metadata=item.get("metadata", {}),
                )
            )
    only = {x.strip() for x in os.environ.get("KGAGENT_EVAL_ONLY", "").split(",") if x.strip()}
    if only:
        cases = [c for c in cases if c.name in only]
    limit = os.environ.get("KGAGENT_EVAL_LIMIT")
    return cases[: int(limit)] if limit else cases


def load_rubric(name: str) -> dict:
    with open(EVALS_DIR / "rubrics" / f"{name}.yaml", encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def run_experiment(cases, evaluators, task_fn, max_workers: int | None = None):
    """Run cases on a worker pool (``Experiment.run_evaluations`` is sequential).

    task_fn must NOT clear the shared span exporter: cases run concurrently and
    each case's spans are selected by session id.
    """
    experiment = Experiment(cases=cases, evaluators=evaluators)
    workers = max_workers or DEFAULT_WORKERS
    return asyncio.run(experiment.run_evaluations_async(task_fn, max_workers=workers))


def summarize(report) -> dict[str, dict]:
    """Regroup a combined report's rows by evaluator: average score, pass rate, errors.

    A JUDGE failure (the evaluator itself crashed or returned no structured result)
    is recorded as score None and counted under ``errors`` — never as 0.0. Counting
    judge failures as zeros silently deflates the metric: in the project this sample
    came from, over a third of one run's "failures" were judge-side errors.
    """
    groups: dict[str, dict] = {}
    for i, case in enumerate(report.cases):
        name = case.get("evaluator", "unknown") if isinstance(case, dict) else "unknown"
        g = groups.setdefault(name, {"scores": {}, "passes": [], "errors": 0})
        reason = report.reasons[i] if i < len(report.reasons) else ""
        errored = isinstance(reason, str) and reason.startswith(_JUDGE_ERROR)
        score = None if errored else (report.scores[i] if i < len(report.scores) else None)
        g["errors"] += int(errored)
        g["scores"][case.get("name") if isinstance(case, dict) else str(i)] = score
        passed = report.test_passes[i] if i < len(report.test_passes) else None
        if passed is not None and not errored:
            g["passes"].append(bool(passed))
    for g in groups.values():
        valid = [s for s in g["scores"].values() if isinstance(s, (int, float))]
        g["avg_score"] = sum(valid) / len(valid) if valid else 0.0
        g["pass_rate"] = sum(g["passes"]) / len(g["passes"]) if g["passes"] else 0.0
        g["scored"] = len(valid)
        del g["passes"]
    return groups


def flatten_trajectory(traj: dict) -> list[dict]:
    """Reduce a mapped span trajectory to an ordered list of tool calls + text."""
    spans = [s for t in (traj or {}).get("traces") or [] for s in (t.get("spans") or [])]
    inference = [s for s in spans if s.get("span_type") == "inference"]
    final = max(inference, key=lambda s: len(s.get("messages") or []), default=None)
    messages = (final or {}).get("messages") or []
    results = {
        ci["tool_call_id"]: ci.get("content")
        for m in messages
        for ci in m.get("content") or []
        if ci.get("content_type") == "tool_result" and ci.get("tool_call_id")
    }
    steps = []
    for m in messages:
        if m.get("role") != "assistant":
            continue
        for ci in m.get("content") or []:
            if ci.get("content_type") == "tool_use":
                result = results.get(ci.get("tool_call_id"))
                steps.append(
                    {
                        "tool": ci.get("name"),
                        "arguments": ci.get("arguments"),
                        "result": (result[:600] + "…") if isinstance(result, str) and len(result) > 600 else result,
                    }
                )
    return steps


def save_report(test_name: str, report, usage: dict, outputs: dict, trajectories: dict) -> Path:
    REPORTS_DIR.mkdir(exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path = REPORTS_DIR / f"{test_name}_{ts}.json"
    by_eval = summarize(report)
    n = max(len(usage), 1)
    data = {
        "test": test_name,
        "timestamp": ts,
        "model": os.environ.get("LLM_MODEL_ID", AgentConfig.from_env().model_id),
        "judge_model": JUDGE_MODEL,
        "spec": os.environ.get("GRAPH_SPEC", ""),
        "summary": {
            k: {"avg_score": round(v["avg_score"], 3), "pass_rate": round(v["pass_rate"], 3),
                "scored": v["scored"], "judge_errors": v["errors"]}
            for k, v in by_eval.items()
        },
        "usage": {
            "avg_input_tokens": sum(u["input_tokens"] for u in usage.values()) / n,
            "avg_output_tokens": sum(u["output_tokens"] for u in usage.values()) / n,
            "avg_cache_read_tokens": sum(u["cache_read_tokens"] for u in usage.values()) / n,
            "avg_tool_calls": sum(u["tool_calls"] for u in usage.values()) / n,
        },
        "cases": {
            name: {
                "output": outputs.get(name),
                "scores": {ev: g["scores"].get(name) for ev, g in by_eval.items()},
                "usage": usage.get(name),
                "trajectory": trajectories.get(name),
            }
            for name in outputs
        },
        "reasons": [
            {"case": c.get("name"), "evaluator": c.get("evaluator"), "reason": report.reasons[i] if i < len(report.reasons) else None}
            for i, c in enumerate(report.cases)
            if isinstance(c, dict)
        ],
    }
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    print(f"\nReport saved: {path}")
    return path


class EvalBuilder(SessionBuilder):
    """SessionBuilder that tags the agent's spans with the case's session id."""

    def __init__(self, config: AgentConfig, trace_attributes: dict | None = None, spec=None):
        super().__init__(config, spec=spec)
        self._trace_attributes = trace_attributes

    def _build_agent(self, tools, hooks):
        agent = super()._build_agent(tools, hooks)
        if self._trace_attributes:
            agent.trace_attributes = {**(agent.trace_attributes or {}), **self._trace_attributes}
        return agent
