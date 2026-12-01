"""Answer-quality evaluation against verified expected answers.

Scores each final answer with:
  - OutputEvaluator + the fact-recall rubric (the primary metric), and
  - FaithfulnessEvaluator (is the answer grounded in the tool results it saw).
Set KGAGENT_EVAL_FULL=1 to add Helpfulness, GoalSuccessRate and ToolSelection.

Requires a graph holding the dataset, GRAPH_SPEC pointing at its spec, and
Bedrock access for the agent and judge models:

    GRAPH_SPEC=datasets/anycompany-ops/graph.yaml pytest evals/test_output.py -s
"""

from __future__ import annotations

import os
import threading

from strands.types.exceptions import MaxTokensReachedException
from strands_evals.evaluators import (
    FaithfulnessEvaluator,
    GoalSuccessRateEvaluator,
    HelpfulnessEvaluator,
    OutputEvaluator,
    ToolSelectionAccuracyEvaluator,
)
from strands_evals.mappers import StrandsInMemorySessionMapper

from conftest import JUDGE_MODEL, EvalBuilder, flatten_trajectory, load_cases, load_rubric, run_experiment, save_report


def test_output_quality(config, memory_exporter):
    cases = load_cases()
    assert cases, "no eval cases found (evals/cases/*.json or $KGAGENT_EVAL_CASES)"

    lock = threading.Lock()
    usage: dict[str, dict] = {}
    outputs: dict[str, str] = {}
    trajectories: dict[str, list] = {}

    def task_fn(case):
        builder = EvalBuilder(
            config,
            trace_attributes={"gen_ai.conversation.id": case.session_id, "session.id": case.session_id},
        )
        session = builder.build()
        result, output = None, ""
        try:
            try:
                result = session.invoke_result(case.input)
                output = str(result)
            except MaxTokensReachedException:
                # The max-tokens retry middleware already retried once; score what is left.
                output = next(
                    (
                        "\n".join(b["text"] for b in m.get("content", []) if isinstance(b, dict) and "text" in b)
                        for m in reversed(session.agent.messages)
                        if m.get("role") == "assistant"
                    ),
                    "",
                )
        finally:
            session.close()

        metrics = getattr(result, "metrics", None)
        u = getattr(metrics, "accumulated_usage", None) or {}
        mapped = StrandsInMemorySessionMapper().map_to_session(
            memory_exporter.get_finished_spans(), session_id=case.session_id
        )
        with lock:
            usage[case.name] = {
                "input_tokens": u.get("inputTokens", 0),
                "output_tokens": u.get("outputTokens", 0),
                "cache_read_tokens": u.get("cacheReadInputTokens", 0),
                "cache_write_tokens": u.get("cacheWriteInputTokens", 0),
                "tool_calls": sum(tm.call_count for tm in getattr(metrics, "tool_metrics", {}).values()) if metrics else 0,
            }
            outputs[case.name] = output
            try:
                trajectories[case.name] = flatten_trajectory(mapped.model_dump() if hasattr(mapped, "model_dump") else mapped)
            except Exception:  # trajectory is diagnostic only
                trajectories[case.name] = []
        return {"output": output, "trajectory": mapped}

    rubric = load_rubric("output_fact_recall")
    evaluators = [
        OutputEvaluator(rubric=rubric["rubric"], include_inputs=True, model=JUDGE_MODEL, name="fact_recall"),
        FaithfulnessEvaluator(model=JUDGE_MODEL),
    ]
    if os.environ.get("KGAGENT_EVAL_FULL") == "1":
        evaluators += [
            HelpfulnessEvaluator(model=JUDGE_MODEL),
            GoalSuccessRateEvaluator(model=JUDGE_MODEL),
            ToolSelectionAccuracyEvaluator(model=JUDGE_MODEL),
        ]

    report = run_experiment(cases, evaluators, task_fn)
    path = save_report("output", report, usage, outputs, trajectories)

    import json

    summary = json.loads(path.read_text(encoding="utf-8"))["summary"]
    print("\n  Evaluator                     avg    pass   scored  judge-errors")
    for name, s in summary.items():
        print(f"  {name:28s} {s['avg_score']:.3f}  {s['pass_rate']:>4.0%}   {s['scored']:>4}    {s['judge_errors']}")
    n = max(len(usage), 1)
    print(
        f"\n  avg tool calls {sum(x['tool_calls'] for x in usage.values()) / n:.1f} · "
        f"avg input tokens {sum(x['input_tokens'] for x in usage.values()) / n:,.0f} "
        f"(cache read {sum(x['cache_read_tokens'] for x in usage.values()) / n:,.0f}) · "
        f"avg output tokens {sum(x['output_tokens'] for x in usage.values()) / n:,.0f}"
    )
    assert all(outputs.get(c.name) for c in cases), "some cases produced no answer"
