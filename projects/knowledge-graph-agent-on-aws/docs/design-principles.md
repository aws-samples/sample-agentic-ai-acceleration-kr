# Design principles

*[한국어](design-principles.ko.md)*

This sample generalizes a production graph agent built with Amazon Neptune,
Strands Agents and Amazon Bedrock AgentCore, described in the AWS Tech Blog
series:

- [Part 1 — Building a content-metadata semantic layer with Amazon Neptune](https://aws.amazon.com/ko/blogs/tech/woongjin-ai-ready-data-semantic-layer-part-1/)
- [Part 2 — Building a graph agent with Amazon Bedrock AgentCore](https://aws.amazon.com/ko/blogs/tech/woongjin-ai-ready-data-graph-agent-part-2/)

That agent answers natural-language questions over an education knowledge
graph. This project keeps its design and replaces everything domain-specific
with a spec (`graph.yaml`), so the same principles apply to any graph. Each
principle below says **why**, **where it lives in this code**, and **how to
apply it to your data**.

| # | Principle | Area |
|---|---|---|
| 1 | [Describe the graph once; derive everything from it](#1-describe-the-graph-once-derive-everything-from-it) | Data |
| 2 | [Put scope rules in code, not in the prompt](#2-put-scope-rules-in-code-not-in-the-prompt) | Data |
| 3 | [Build the golden set before the agent](#3-build-the-golden-set-before-the-agent) | Evaluation |
| 4 | [Few generic tools that mirror the graph, plus a read-only escape hatch](#4-few-generic-tools-that-mirror-the-graph-plus-a-read-only-escape-hatch) | Tools |
| 5 | [Progressive disclosure: summaries and counts first, IDs to drill in](#5-progressive-disclosure-summaries-and-counts-first-ids-to-drill-in) | Tools |
| 6 | [Read-only by construction, bounded by default](#6-read-only-by-construction-bounded-by-default) | Tools |
| 7 | [Walk one hop at a time; stay in portable openCypher](#7-walk-one-hop-at-a-time-stay-in-portable-opencypher) | Tools |
| 8 | [Lexical search first](#8-lexical-search-first) | Tools |
| 9 | [Deterministic questions get deterministic paths](#9-deterministic-questions-get-deterministic-paths) | Agent |
| 10 | [Ground every answer in tool output](#10-ground-every-answer-in-tool-output) | Agent |
| 11 | [A static prompt, and proof that caching is on](#11-a-static-prompt-and-proof-that-caching-is-on) | Cost |
| 12 | [Budgets and per-request memoization](#12-budgets-and-per-request-memoization) | Cost |
| 13 | [Prompt prose is routing](#13-prompt-prose-is-routing) | Agent |
| 14 | [Evaluate one axis at a time, and trust the eval before the score](#14-evaluate-one-axis-at-a-time-and-trust-the-eval-before-the-score) | Evaluation |
| 15 | [Keep the agent core independent of where it runs](#15-keep-the-agent-core-independent-of-where-it-runs) | Production |
| 16 | [Private by default, least privilege everywhere](#16-private-by-default-least-privilege-everywhere) | Production |
| 17 | [Bind sessions to callers](#17-bind-sessions-to-callers) | Production |
| 18 | [Observe by prompt version, tokens and tool calls](#18-observe-by-prompt-version-tokens-and-tool-calls) | Production |
| 19 | [Close the loop back into the graph](#19-close-the-loop-back-into-the-graph) | Data |

---

## 1. Describe the graph once; derive everything from it

**Why.** The agent's knowledge of the graph — labels, relationships and
their direction, which property names a node, which records are retired —
otherwise ends up copied into prompts, tool code and eval scripts, and the
copies drift. In the original project the hierarchy, content and concept
relationships were designed first as a semantic layer (Part 1); the agent
could then show the path it found in the graph as the evidence for its
answer.

**In this sample.** `graph.yaml` is the single source of truth. The prompt's
schema section, the active filters, the hierarchy tools, the spec query tools,
the CSV ingest mapping and `kgagent validate` all read it
(`kgagent/spec/model.py`).

**Apply it.** Write the spec before the prompt. Describe what each
relationship *direction* means ("(a)-[:DEPENDS_ON]->(b): a calls b"). List
known `values` for code-like properties so the model stops guessing codes.
Run `kgagent validate --graph` after every data load.

## 2. Put scope rules in code, not in the prompt

**Why.** Real graphs carry retired or soft-deleted records. A forgotten
filter fails silently: the answer looks fine and is wrong. Worse, filtering a
label on a property it does not carry returns zero rows with no error. That
was the most common cause of empty answers in the original project.

**In this sample.** Each label or relationship can declare an `active`
filter. Every tool applies it (`GraphSpec.node_active`, `any_node_active`,
`rel_active`). The prompt lists the filter for each label that has one **and**
names the labels that have none. `kgagent validate --graph` fails a filter
whose property no record carries, or that hides everything.

**Apply it.** Any "deleted", "use_yn", "status", "lifecycle" or "valid_to"
flag belongs in `active:`. Never rely on the prompt alone for it.

## 3. Build the golden set before the agent

**Why.** A fixed, verified set of questions defines what "working" means
before any tool exists. It then lets you compare tool designs and models on
the same questions. The original team derived it from the Competency Questions
gathered in the requirements workshop, and followed these rules (Part 2):

- split expected questions by role (persona) and situation;
- derive every expected answer from a **real query against the graph** — never
  from memory — and write it in verifiable units (numbers, lists);
- cover each role's frequent questions so no use case is missing;
- mix difficulties: simple lookups, multi-hop traversals, aggregates, and
  counter-examples (questions whose correct answer is "there is none");
- keep a **held-out split**: iterate on a development set, score a holdout
  you never tune against, and run the full set once things stabilize.

**In this sample.** Each case in `evals/cases/*.json` carries the
`golden_cypher` that produced its answer; `evals/verify_cases.py` re-runs them
after data changes. The 22 sample cases cover lookup, neighbors, chains,
paths, hierarchy rollups, aggregates, coverage gaps, scope traps, a negative
question and Korean questions.

**Apply it.** Write 20–60 cases from real user questions before tuning
anything. If you will iterate on prompts or tools, split them into
train and test first.

## 4. Few generic tools that mirror the graph, plus a read-only escape hatch

**Why.** A tool per question pattern multiplies tools, overlaps, and breaks on
the first question nobody anticipated. Tool selection also degrades as the
tool count grows. The original agent exposed six tools; this sample exposes
eight generic ones plus whatever the spec adds.

**In this sample.** Tools are graph operations: find (`search_nodes`), inspect
(`get_node`), expand one hop (`get_neighbors`), follow a chain (`traverse`),
connect two nodes (`find_paths`), count (`count_nodes`), walk a tree
(`navigate`, `get_subtree`). Domain-specific questions go into a few
`query_tools` in the spec, where a domain team can read and test them.
`run_readonly_cypher` is the fallback for multi-hop aggregates and rankings.

**Apply it.** Turn the 3–5 most frequent questions into `query_tools`. Keep
the total under ~15–20 tools.

## 5. Progressive disclosure: summaries and counts first, IDs to drill in

**Why.** Dumping graph results into the context fills it fast, and the model
loses track of where to look next. In the original agent, a content tool
returned at most 30 video titles but only a count plus 10 sample IDs for
questions; details came from a second tool on demand (Part 2). Raw row dumps
were the largest source of tool-result tokens.

**In this sample.** `get_node` returns relationship *counts*, not neighbors.
Lists are paginated with exact totals (`page.total`, `next_page_offset`).
`get_subtree` returns per-child counts and exact subtree totals instead of
content bodies. `display_properties` let lists show the few fields that
matter (status, severity, date). The Cypher tool runs with the full row cap,
so aggregates stay exact, but returns one page at a time. It also keeps "more
rows are in the buffer, page forward" separate from "the server cap cut the
result, narrow the query". Merging the two made the agent re-run the same
query in a loop.

**Apply it.** Pick `display_properties` per label, and keep long text out of
lists.

## 6. Read-only by construction, bounded by default

**Why.** The agent only reads. Give the database read-only credentials *and*
put a guard on every query path, so neither alone is a single point of failure
(Part 2).

**In this sample.** `backend/guard.py` rejects write and procedure clauses
(`CREATE`, `MERGE`, `SET`, `DELETE`, `REMOVE`, `DROP`, `CALL`, `LOAD`,
`FOREACH`), matched as whole words so `created_at` passes. Comments and string
literals are masked first, so a comment like "// set the scope" or a search for
"DELETE storm" cannot trip it. The guard runs in the Cypher tool, in every
backend, and on spec query tools at load time. Row limits are injected
(over-fetching by one row to detect truncation, on a new line so a trailing
`//` comment cannot swallow it), and every query has a timeout.

**Apply it.** Use a read-only database user or IAM policy
(`neptune-db:ReadDataViaQuery` only) in addition to the guard.

## 7. Walk one hop at a time; stay in portable openCypher

**Why.** A single variable-length pattern (`-[*1..k]-`) through a hub node can
blow up, applies scope filters awkwardly, and hides which hop found what.
Separately, Neptune's openCypher rejects several constructs Neo4j accepts. A
query that uses one fails outright and returns nothing.

**In this sample.** `traverse` and `find_paths` expand one hop per query,
keep the visited set in Python, apply filters at every hop, and cap each
frontier. `find_paths` searches from both ends. No tool uses `CALL`/APOC,
`EXISTS {}`/`COUNT {}` subqueries, `--` comments, MATCH patterns wrapped
across lines, or a plain `MATCH` after `OPTIONAL MATCH`. The prompt tells the
model the same rules.

**Apply it.** Run every Cypher snippet you put in a prompt, an example or a
query tool against the real engine before shipping it. `kgagent validate
--graph` runs the spec's examples and query tools.

## 8. Lexical search first

**Why.** Users rarely phrase an entity the way the data names it, but most
entity lookups in a structured graph are still lexical. Vector search was
measured as an alternative for this. It was no more accurate than lexical
matching, about twice as slow, and its failures were confident wrong matches.

**In this sample.** `search_nodes` matches the whole phrase case-insensitively,
including separator variants (`checkout api` ↔ `checkout-api`). If that finds
nothing, it ranks candidates by word overlap after stripping Korean particles,
and expands the spec's `search.synonyms`.

**Apply it.** Grow the synonym map from the eval's misses. Add vector search
only for long free-text properties.

## 9. Deterministic questions get deterministic paths

**Why.** Some questions are lookups of a stored attribute ("show this unit's
guide text"). Sending them through an LLM loop costs latency and tokens and
adds risk. The original agent detected them with rules and answered directly,
without the LLM (Part 2). It sent only questions that need generation — analysis,
recommendations, prerequisites — to the agent.

**In this sample.** Inside the agent, spec `query_tools` are the
deterministic path: one tool call, a fixed tested query. Outside the agent,
the natural place for a rule-based router is `kgagent/app.py`, before
`stream_async`: match the request, run a fixed query, and return without
building an agent.

**Apply it.** Look at the eval trajectories. Any question type that always
takes the same single call is a candidate for a query tool or a direct path.

## 10. Ground every answer in tool output

**Why.** Stricter grounding was one of the highest-impact quality fixes in the
original project (Part 2). If something is not in the graph, say so. Never invent
fields that are not in the schema.

**In this sample.** The grounding rules in `kgagent/prompts/system.md`:
state only facts that appeared in tool output; match the requested
cardinality; state the scope used ("active services only"); say plainly when
the graph has no answer and offer the closest candidates; keep general
explanations separate from graph facts; refer to people by name or role,
never inferring pronouns. `FaithfulnessEvaluator` measures this.

## 11. A static prompt, and proof that caching is on

**Why.** A graph agent's system prompt, schema and tool definitions are long
and identical on every request. They should be paid for once and read from
the cache afterwards. In the original project, caching turned out to be
silently **off**. The model was set to an application inference profile ARN for
cost tracking, Strands decides whether to cache by looking for a Claude model
name in the model ID, and the ARN contains none. Fixing it cut uncached input
tokens per case from 59,366 to 8, and effective input cost by about 70%
(Part 2).

**In this sample.** The prompt depends only on the spec and the tool set
(`kgagent/prompts/system.py`). `core/builder.py:cache_strategy` uses the
explicit `anthropic` cache strategy for ARNs (override with
`LLM_CACHE_STRATEGY`). The conversation manager clears old tool results
without touching the cached prefix. The eval report shows cache-read tokens
per case; about 99.9% of input tokens are cache reads on the sample.

**Apply it.** After any model or prompt change, check that `cacheReadInputTokens`
is non-zero in the eval report. Never put per-user or per-request data
(timestamps, user names) in the system prompt.

## 12. Budgets and per-request memoization

**Why.** Tool-call counts are right-skewed. Most questions take a few calls,
but a tail of runaway explorations costs several times the median without
better answers. The original project capped tool calls and tokens per
request and stopped re-running identical Cypher within a request. With the
other fixes, tool calls per turn fell from 7.0 to 3.2 and tokens per turn by
53% (Part 2).

**In this sample.**
- `core/budget.py` — a hook that cancels tool calls past `AGENT_MAX_TOOL_CALLS`
  and tells the model to answer with what it has (`KGAGENT_TOOL_BUDGET=1`).
  A hook is a harder stop than a prompt nudge, which suppressed needed calls as
  often as wasteful ones.
- `tools/_common.py:QueryCache` — identical queries within one request are
  served from memory; cleared at the start of every request.
- `core/recovery.py` — when a response stops on `max_tokens`, Strands raises and
  the user gets nothing. A Strands middleware retries once with a "be concise,
  at most N words" instruction. The instruction is added after the cached
  prompt prefix and exists only in that retry.

## 13. Prompt prose is routing

**Why.** The short tool guide in the system prompt ("start with
`search_nodes`", "use `get_subtree` instead of repeated `navigate`") looks
redundant next to the tool JSON schemas. Removing it measurably worsened tool
choice.

**In this sample.** `prompts/system.py` renders the guide for exactly the
tools registered, plus each spec query tool's first sentence. Keep the guide
short, but don't delete it.

## 14. Evaluate one axis at a time, and trust the eval before the score

**Why.** An eval is only as good as its references and its judge.

- **References go stale.** When the data changes, a correct agent looks
  wrong. Re-run each case's `golden_cypher` (`evals/verify_cases.py`).
- **One evaluator, one axis.** This sample's primary metric is fact recall;
  faithfulness is separate. A blended rubric cannot tell you whether the agent
  got more facts right or wrote a nicer answer. The original project's strict
  claim-level rubric scored low in absolute terms even when answers were
  right, so the team read it together with the other metrics (Part 2).
- **A judge error is not a zero.** The harness records evaluator failures as
  missing and counts them. On this sample, a 5.5-generation judge (which
  rejects forced tool choice, so structured output falls back to "auto")
  failed on 6 of 22 faithfulness calls. Counted as zeros, those would have
  looked like a faithfulness problem.
- **Score trajectories leniently.** Several tool paths reach the same correct
  answer. The original project scored tool paths with a lenient rubric, and
  removed the parameter schema from the tool-selection judge prompt so it judges
  only the choice (Part 2).
- **Change one thing, re-run, compare.** Compare paired cases and trimmed
  means: LLM-judged scores and token cost both move a few percent between
  identical runs. Accept a change only if it also holds on the held-out split.

## 15. Keep the agent core independent of where it runs

**Why.** The original agent first ran on Amazon EKS and later moved to
AgentCore Runtime. The graph backend and session assembly were already separate
from the serving code, so tools, prompts and evals stayed untouched. Only the
entrypoint, the arm64 build, dependency versions and the conversation store
changed (Part 2).

**In this sample.** `SessionBuilder` (`core/builder.py`) assembles the agent
from overridable steps. The same builder serves the CLI, the eval harness
(`EvalBuilder`) and the AgentCore entrypoint (`app.py`). The graph backend is
an interface (`backend/base.py`), with Neo4j and Neptune behind it selected by
environment variables.

**Apply it.** Add serving surfaces (an MCP server, an API) as new entrypoints
over the same builder, not as forks of the agent.

## 16. Private by default, least privilege everywhere

**Why.** The graph holds business data. In the original migration, the
runtime ran in VPC mode on the existing private subnets with one added
security group. Its execution role got only graph read, one inference profile
and the session store (Part 2).

**In this sample.** `infra/neptune.yaml` creates a VPC with no internet gateway
or NAT, Neptune with IAM auth, and a bastion reachable only through SSM. With
AgentCore access enabled it adds an agent security group (outbound only), the
VPC endpoints the runtime needs, and an execution role limited to
`neptune-db:ReadDataViaQuery`, one inference profile, ECR pull and its log
group. The runtime is invoked with SigV4; no public endpoint is created. The
entrypoint streams answer text, tool names/inputs and usage, not raw tool
results or internal objects.

## 17. Bind sessions to callers

**Why.** If a caller can pick any session ID, one user can read another's
conversation context. The original platform bound session IDs to tenant and
user identifiers. It moved conversation history to AgentCore Memory, using a
summarization strategy for long-term context (Part 2).

**In this sample.** AgentCore Runtime runs each `runtimeSessionId` in its own
isolated environment, and `app.py` keeps one agent per runtime session. The
caller must derive `runtimeSessionId` from the authenticated tenant and user,
never from client input alone. Persistent memory across sessions is not
included; add AgentCore Memory in `SessionBuilder` (load history before the
turn, save after).

## 18. Observe by prompt version, tokens and tool calls

**Why.** When a prompt change moves quality or cost, you need to split traces
by prompt version. The original team tagged spans with the prompt template and
version, and watched latency (session load, agent creation and loop time),
input/output/cache-read tokens, tool-call attempts, executions and
cancellations, and cost per model (Part 2).

**In this sample.** Every agent span carries `kgagent.spec`,
`llm.model_id`, and `llm.prompt_template.version` (a hash of the rendered
prompt; `core/builder.py`). Every graph query logs one JSON line (tool, query,
rows, truncation, latency, error, cache hits). The eval report records tokens,
cache reads and tool calls per case.

## 19. Close the loop back into the graph

**Why.** Questions the agent cannot answer often point at a relationship the
graph is missing, not at a weak agent. The original team fed those gaps back
into the semantic layer (Part 2).

**Apply it.** Review failed and "not in the graph" eval cases with a data
owner. Add the missing relationships or properties, update `graph.yaml`,
re-load, and re-run `verify_cases.py` and the eval.

---

Before production, review the deployment against the AWS Well-Architected
Framework's Agentic AI Lens. The original team did this before moving to
AgentCore and acted on its findings (Part 2).
