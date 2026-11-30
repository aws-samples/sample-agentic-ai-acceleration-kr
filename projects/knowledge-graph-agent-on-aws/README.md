# Knowledge Graph Agent on AWS

*[한국어 README](README.ko.md)*

A [Strands Agents](https://strandsagents.com) agent that answers natural-language
questions over **your own knowledge graph**. Describe your data in one
`graph.yaml`, load it (or point at a graph you already have), and ask
questions: "what breaks if ledger-service goes down?", "which tier-1 services
have no runbook?", "결제 사업부의 팀별 장애 건수는?".

It runs on **Neo4j** locally and on **Amazon Neptune** in production with no code
changes, on **Amazon Bedrock** models, and deploys to **Amazon Bedrock AgentCore
Runtime**.

> ⚠️ **Sample code.** For learning and reference. Review IAM scope, network
> exposure, cost and data handling before production use. The bundled dataset
> is entirely fictional.

## Why a graph agent, and why this design

Text-to-Cypher alone breaks in predictable ways on real graphs: it forgets
scope filters (retired records), filters on properties a label does not have
(silently zero rows), writes queries one engine accepts and another rejects,
and dumps huge result sets into the context. This agent puts a small set of
**generic, spec-driven graph tools** in front of a read-only Cypher fallback:

| Tool | Use |
|---|---|
| `search_nodes(keyword, label)` | Entry point — ranked keyword match across labels (phrase → words → synonyms) |
| `get_node(node_id)` | Properties + relationship counts, so the model knows what to expand |
| `get_neighbors(node_id, relationship, direction, …)` | One hop, paginated, with edge properties |
| `traverse(node_id, relationship, direction, max_depth)` | Chains: dependencies, prerequisites, blast radius — grouped by hop |
| `find_paths(from_id, to_id)` | Shortest connections between two nodes |
| `count_nodes(label, group_by, filters, connected_to)` | Scoped counts and breakdowns without hand-written Cypher |
| `navigate` / `get_subtree` | Hierarchy walk and one-call rollups (when the spec declares a hierarchy) |
| *your `query_tools`* | Domain questions captured as tested Cypher in `graph.yaml` |
| `run_readonly_cypher(query)` | Fallback for multi-hop aggregates and rankings |

Every tool applies the spec's retired-record filters itself, returns summaries
with IDs to drill into, and stays within the openCypher subset both Neptune and
Neo4j accept.

The design follows a production graph agent described on the AWS Tech Blog
([Part 1](https://aws.amazon.com/ko/blogs/tech/woongjin-ai-ready-data-semantic-layer-part-1/),
[Part 2](https://aws.amazon.com/ko/blogs/tech/woongjin-ai-ready-data-graph-agent-part-2/)),
generalized so any graph plugs in. The 19 principles behind it — golden set
first, scope rules in code, progressive disclosure, read-only by construction,
verified prompt caching, budgets, private-by-default deployment, and more —
are in [docs/design-principles.md](docs/design-principles.md).

## Architecture

![Deployed architecture: caller, AgentCore Runtime in VPC mode, Amazon Neptune, Amazon Bedrock through VPC endpoints](docs/architecture/architecture.en.png)

Deployed on AWS (as verified in [docs/deploy.md](docs/deploy.md)). Inside the agent:

```
            graph.yaml  (labels, relationships, filters, hierarchy, query tools, examples)
                │
     ┌──────────┼──────────────────────────────┐
     ▼          ▼                              ▼
  ingest     system prompt (static, cached)   tools (generic + spec query tools)
  CSV → Neo4j / Neptune bulk files                 │
                                                   ▼
  Strands Agent ── Bedrock (Claude) ──────► GraphBackend (read-only guard, row caps, timeouts)
  (max-tokens retry, tool budget,                  ├── Neo4j (Bolt)            local / eval
   cache-safe conversation manager)                └── Amazon Neptune (SigV4)  production
```

```
kgagent/
├── spec/        graph.yaml model + loader, introspect (draft a spec), check (validate vs live graph)
├── ingest/      CSV → typed records → Neo4j loader / Neptune bulk-load CSVs
├── tools/       search, explore, aggregate, hierarchy, spec query tools, Cypher fallback
├── prompts/     system.md (instructions) + schema rendered from the spec
├── backend/     GraphBackend ABC, Neo4j, Neptune (SigV4), read-only guard
├── core/        config, SessionBuilder, conversation manager, guardrails
├── cli.py       kgagent validate | ingest | introspect | prompt | ask | chat
└── app.py       AgentCore Runtime entrypoint
datasets/anycompany-ops/   fictional sample: CSVs + graph.yaml + generator
evals/                     Strands Evals harness + verified cases for the sample
infra/                     CloudFormation (VPC, Neptune, bastion, AgentCore access) + loader
```

## Quick start (local, ~5 minutes)

Requirements: Python 3.10+, Docker or [Finch](https://github.com/runfinch/finch),
AWS credentials with Amazon Bedrock access to Claude.

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[evals,runtime]"
cp .env.example .env && set -a && . ./.env && set +a

docker compose up -d                       # or: finch compose up -d   (Neo4j on localhost)

kgagent validate --data                    # check the sample spec and its CSVs
kgagent ingest                             # load them into Neo4j
kgagent validate --graph                   # spec vs live graph; runs examples + query tools

kgagent ask --trace "If config-service fails, which tier-1 services are affected?"
kgagent chat
```

`GRAPH_SPEC` in `.env` points the commands at `datasets/anycompany-ops/graph.yaml`;
pass `--spec` to use another one.

## Bring your own data

Pick the path that matches where your data is.

### A. Plain CSV / table exports → a graph

1. Copy `datasets/anycompany-ops/graph.yaml` next to your CSVs.
2. For each entity, add a `nodes:` entry with a `source: {file, key}` block; for
   each link (a foreign-key column, or a join table), a `relationships:` entry
   with `source: {file, from_key, to_key}`. Map properties; rename columns with
   `column:`.
3. Mark retired / soft-deleted records with `active:` and say what each
   relationship direction means in its `description`.
4. Check and load:

   ```bash
   kgagent validate --spec my/graph.yaml --data          # missing columns, bad types, dangling edges
   kgagent ingest   --spec my/graph.yaml                 # → local Neo4j
   kgagent ingest   --spec my/graph.yaml --target neptune-bulk --out build/bulk   # → Neptune
   ```

### B. Already in Neo4j or Neptune → a spec

```bash
kgagent introspect --out my/graph.yaml          # samples labels, relationships, properties
# edit the TODOs: descriptions, name/search properties, suggested active filters
kgagent validate --spec my/graph.yaml --graph
```

Nodes need a string identity property (default `_id`; set `id_property` to use
yours).

### C. Make it good

- Add a `hierarchy:` if the data has a containment tree (org → team → service,
  course → module → lesson, region → site → device).
- Turn the 3–5 questions your users ask most into `query_tools`.
- Add verified `examples:` for questions only Cypher can answer.
- Write eval cases with a `golden_cypher` each, and run the eval (below).

Field reference: [docs/graph-spec.md](docs/graph-spec.md).

## Evaluation

```bash
GRAPH_SPEC=datasets/anycompany-ops/graph.yaml pytest evals/test_output.py -s
pytest                          # unit tests; + integration tests when Neo4j has the sample loaded
python evals/verify_cases.py    # re-run each case's golden_cypher after a data change
```

Baseline on the sample (22 cases, measured 2026-11-30; agent
`global.anthropic.claude-opus-5-5`, judge `global.anthropic.claude-sonnet-5`):

| Metric | Local Neo4j | Amazon Neptune |
|---|---|---|
| Fact recall vs. verified answers (avg / cases ≥ 0.8) | 0.950 / 82% | 0.953 / 86% |
| Faithfulness to tool results (avg / pass) | 0.875 / 100% | 0.920 / 100% |
| Judge errors | 0 | 0 |
| Tool calls per question (avg) | 1.6 | 1.5 |
| Input tokens served from the prompt cache | ~99.9% | ~99.9% |

LLM-judged scores vary run to run by a few points. See
[evals/README.md](evals/README.md) for writing cases for your own data.

## Deploy to AWS

[docs/deploy.md](docs/deploy.md): CloudFormation for a private VPC, Neptune
(IAM auth), an SSM-only bastion and AgentCore VPC access; bulk load; SSM
tunnel for validation; container build; AgentCore Runtime in VPC mode. No
public endpoints are created. The whole procedure was run end to end in
us-east-1 on 2026-11-30 with the sample dataset.

## Configuration

All settings are environment variables — see [.env.example](.env.example).
Backend selection: `GRAPH_BACKEND` → `NEPTUNE_ENDPOINT` present → Neo4j.

| Variable | Default | |
|---|---|---|
| `GRAPH_SPEC` | `graph.yaml` | Path to the graph spec |
| `LLM_MODEL_ID` | `global.anthropic.claude-opus-5-5` | Bedrock model / inference profile |
| `LLM_MAX_TOKENS` | `16000` | Output cap (thinking counts toward it) |
| `GRAPH_ROW_LIMIT` / `GRAPH_CYPHER_TIMEOUT_S` | `200` / `30` | Per-query caps |
| `KGAGENT_MAXTOKEN_RETRY` | `1` | Concise retry on truncation |
| `KGAGENT_TOOL_BUDGET` / `AGENT_MAX_TOOL_CALLS` | `0` / `20` | Optional tool-call cap per turn |

## Safety

- **Read-only, twice.** Write and procedure clauses (`CREATE`, `MERGE`, `SET`,
  `DELETE`, `CALL`, `LOAD`, …) are rejected by the Cypher tool and again by every
  backend; comments and string literals are ignored so prose cannot trip it.
  Spec query tools are checked when the spec loads. Use read-only database
  credentials as well.
- **Bounded.** Row limits are injected and capped, every query has a timeout,
  multi-hop expansion caps each frontier.
- **No public endpoints.** Neptune is VPC-only with IAM auth; the AgentCore
  runtime is invoked with SigV4.
- **Auditable.** Every graph query logs one JSON line (tool, query, rows,
  truncation, latency, error).
- **Lean responses.** The AgentCore entrypoint streams text, tool names/inputs
  and the final answer — not raw tool results or internal objects.

## License

MIT-0. See the repository [LICENSE](../../LICENSE).
