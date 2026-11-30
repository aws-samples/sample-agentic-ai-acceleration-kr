# Evaluation

A [Strands Evals](https://strandsagents.com/docs/user-guide/evals-sdk/) harness
that scores the agent's final answers against verified reference answers.

```bash
export GRAPH_SPEC=datasets/anycompany-ops/graph.yaml AWS_REGION=us-east-1
pytest evals/test_output.py -s                        # all cases
KGAGENT_EVAL_LIMIT=3 pytest evals/test_output.py -s   # quick pipeline check
KGAGENT_EVAL_ONLY=blast-radius-config pytest evals/test_output.py -s
```

Each run writes `evals/reports/output_<timestamp>.json`: per-evaluator average,
pass rate and judge-error count; per case the answer, scores, token usage and
the tool trajectory (tool, arguments, truncated result).

## What is measured

| Evaluator | Question it answers |
|---|---|
| `fact_recall` (OutputEvaluator + `rubrics/output_fact_recall.yaml`) | What fraction of the reference answer's key facts (entities, numbers, relationships) is in the answer? **Primary metric.** |
| `FaithfulnessEvaluator` | Is the answer grounded in what the tools returned? |
| `KGAGENT_EVAL_FULL=1` adds Helpfulness, GoalSuccessRate, ToolSelectionAccuracy | |

One axis per evaluator, on purpose: a blended score cannot tell you whether
the agent got more facts right or just wrote a nicer answer.

## Judge model

Default `global.anthropic.claude-sonnet-5` (override with `KGAGENT_JUDGE_MODEL`).
Evaluators need structured output, which Strands obtains by forcing a tool
call. The 5.5-generation models reject forced tool choice, so Strands falls
back to auto tool choice and the judge sometimes replies in prose. Measured on
this eval set: 6 of 22 faithfulness judgments errored with Sonnet 5.5 as the
judge, 0 with Sonnet 5.

Whatever the judge, an evaluator error is recorded as **missing** — excluded
from the average and counted under `judge_errors` — never as a zero.

## Writing cases for your data

`cases/*.json` is a list of:

```json
{
  "name": "blast-radius-config",
  "input": "If config-service has an outage, how many active services are affected?",
  "expected_output": "18 active services depend on config-service directly or transitively: …",
  "metadata": {
    "category": "chain",
    "golden_cypher": "MATCH (s:Service)-[:DEPENDS_ON*1..6]->(:Service {name:'config-service'}) WHERE … RETURN count(DISTINCT s)"
  }
}
```

1. Write the question the way a user would.
2. Write the `golden_cypher` that computes the answer, run it, and write
   `expected_output` from its result. Never type a reference answer from
   memory. Apply the same scope rules as the agent (retired records out).
3. State the facts the answer must contain, and only those: the rubric scores
   recall of the key facts in `expected_output`.
4. Cover your categories: lookup, one-hop neighbors, chains, paths, hierarchy
   rollups, aggregates and rankings, coverage gaps, scope traps (retired
   records), negative questions (things that do not exist), and every
   language your users ask in.

After any data change, re-run the ground truth and fix stale references:

```bash
python evals/verify_cases.py evals/cases/my-cases.json
```

To use your own cases: `KGAGENT_EVAL_CASES=path/to/cases.json` (a file or a
directory of `*.json`).

## Iterating on prompts and tools

If you tune against the eval, split the cases into a train set you iterate on
and a held-out test set you only score, and keep a change only if the test
score improves too. Compare runs on paired cases and look at trimmed means:
LLM-judged scores and token cost both move a few percent between identical
runs.
