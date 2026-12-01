"""Offline unit tests — no graph, no Bedrock."""

from __future__ import annotations

import csv
from pathlib import Path

import pytest

from kgagent.backend.guard import WriteQueryError, assert_read_only, ensure_row_limit
from kgagent.core.recovery import _system_with_instruction, _with_instruction
from kgagent.ingest import read_dataset, write_bulk
from kgagent.prompts.system import build_system_prompt
from kgagent.spec import SpecError, load_spec, parse_spec
from kgagent.tools.search import tokenize

ROOT = Path(__file__).resolve().parent.parent
SAMPLE = ROOT / "datasets" / "anycompany-ops" / "graph.yaml"


# ── guard ────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "query",
    [
        "MATCH (n) DETACH DELETE n",
        "CREATE (n:X)",
        "MATCH (n) SET n.x = 1",
        "MERGE (n:X {id: 1})",
        "CALL db.labels()",
        "match (n) remove n.x",
        "LOAD CSV FROM 'x' AS row RETURN row",
    ],
)
def test_guard_rejects_writes(query):
    with pytest.raises(WriteQueryError):
        assert_read_only(query)


@pytest.mark.parametrize(
    "query",
    [
        "MATCH (n) WHERE n.created_at > '2026' RETURN n",
        "MATCH (n) RETURN n // set the scope, then drop nothing",
        "MATCH (r:Runbook) WHERE r.title CONTAINS 'DELETE storm' RETURN r",
        "MATCH (n) WHERE n.dataset = 'a' RETURN n",
    ],
)
def test_guard_allows_reads(query):
    assert_read_only(query)


def test_row_limit_injection():
    assert ensure_row_limit("MATCH (n) RETURN n", 10).endswith("\nLIMIT 11")
    # A trailing // comment must not swallow the appended LIMIT.
    assert ensure_row_limit("MATCH (n) RETURN n // note", 5).endswith("\nLIMIT 6")
    # An existing LIMIT is left alone; a property named *_limit does not count as one.
    assert ensure_row_limit("MATCH (n) RETURN n LIMIT 3", 10) == "MATCH (n) RETURN n LIMIT 3"
    assert "LIMIT 11" in ensure_row_limit("MATCH (n) RETURN n.credit_limit", 10)


# ── spec ─────────────────────────────────────────────────────────────


def test_sample_spec_loads():
    spec = load_spec(SAMPLE)
    assert spec.labels == ["BusinessUnit", "Team", "Service", "Technology", "Engineer", "Incident", "Runbook"]
    assert [lvl.label for lvl in spec.hierarchy.levels] == ["BusinessUnit", "Team", "Service"]
    assert all(lvl.points_up for lvl in spec.hierarchy.levels[1:])
    assert {t.name for t in spec.query_tools} == {"service_oncall", "services_without_runbook"}
    assert spec.label_from_id("Service:checkout-api") == "Service"
    assert spec.label_from_id("Nope:x") is None


def test_active_filter_predicates():
    spec = load_spec(SAMPLE)
    assert spec.node_active("s", "Service") == "NOT coalesce(s.`lifecycle` IN ['retired'], false)"
    assert spec.node_active("t", "Team") == ""
    # Label-agnostic form only constrains labels that carry the filter.
    expr = spec.any_node_active("m")
    assert "NOT 'Service' IN labels(m)" in expr and "Team" not in expr
    assert spec.rel_active("r", "ON_CALL_FOR") == "r.`active` = true"
    assert spec.rel_active("r", None) == "(type(r) <> 'ON_CALL_FOR' OR r.`active` = true)"


def _minimal(**overrides) -> dict:
    raw = {
        "name": "t",
        "nodes": [{"label": "A", "name_property": "name", "properties": {"name": {"type": "string"}}},
                  {"label": "B"}],
        "relationships": [{"type": "R", "from": "A", "to": "B"}],
    }
    raw.update(overrides)
    return raw


def test_spec_errors_are_collected():
    with pytest.raises(SpecError) as e:
        parse_spec(_minimal(relationships=[{"type": "R", "from": "A", "to": "Missing"},
                                           {"type": "bad type", "from": "A", "to": "B"}]))
    msg = str(e.value)
    assert "Missing" in msg and "bad type" in msg


def test_spec_rejects_write_query_tool():
    with pytest.raises(SpecError, match="query tool nuke: Write/procedure operations are not allowed"):
        parse_spec(_minimal(query_tools=[{"name": "nuke", "description": "x", "cypher": "MATCH (n) DETACH DELETE n"}]))


def test_hierarchy_direction_inferred_both_ways():
    spec = parse_spec(_minimal(
        relationships=[{"type": "HAS", "from": "A", "to": "B"}],
        hierarchy={"levels": [{"label": "A"}, {"label": "B", "parent_relationship": "HAS"}]},
    ))
    assert spec.hierarchy.levels[1].points_up is False  # (A)-[:HAS]->(B): parent -> child
    with pytest.raises(SpecError, match="parent_relationship"):
        parse_spec(_minimal(hierarchy={"levels": [{"label": "A"}, {"label": "B", "parent_relationship": "NOPE"}]}))


def test_active_needs_exactly_one_rule():
    with pytest.raises(SpecError, match="exactly one"):
        parse_spec(_minimal(nodes=[{"label": "A", "active": {"property": "x", "equals": 1, "not_in": [2]}}, {"label": "B"}]))


# ── prompt ───────────────────────────────────────────────────────────


def test_prompt_renders_schema_and_is_deterministic():
    spec = load_spec(SAMPLE)
    p1, p2 = build_system_prompt(spec), build_system_prompt(spec)
    assert p1 == p2  # stable => cacheable prefix
    for needle in ("(:Service)-[:DEPENDS_ON", "get_subtree", "service_oncall", "lifecycle IN ['retired']",
                   "Each of these fails outright on Neptune", "Service:checkout-api"):
        assert needle in p1
    assert "values: ()" not in p1


def test_prompt_without_hierarchy_omits_hierarchy_tools():
    spec = parse_spec(_minimal())
    p = build_system_prompt(spec)
    assert "get_subtree" not in p and "navigate(" not in p
    assert "search_nodes" in p


# ── search tokenizer ─────────────────────────────────────────────────


def test_tokenize_strips_josa_and_expands_synonyms():
    assert tokenize("결제의 장애") == ["결제", "장애"]
    assert tokenize("k8s cluster", {"k8s": ["eks"]}) == ["k8s", "eks", "cluster"]
    assert tokenize("the checkout service") == ["checkout"]


# ── ingest ───────────────────────────────────────────────────────────


def test_read_sample_dataset():
    ds = read_dataset(load_spec(SAMPLE))
    assert not ds.errors
    counts = ds.counts()
    assert counts["Service"] == 50 and counts["[:DEPENDS_ON]"] == 94 and counts["[:ON_CALL_FOR]"] == 66
    svc = next(n for n in ds.nodes if n.id == "Service:checkout-api")
    assert svc.props["tier"] == 1 and svc.props["_id"] == "Service:checkout-api"
    edge = next(e for e in ds.edges if e.type == "ON_CALL_FOR")
    assert edge.props["active"] in (True, False)
    eng = next(n for n in ds.nodes if n.label == "Engineer")
    assert "name" in eng.props and "full_name" not in eng.props  # property <- column mapping


def test_dangling_edges_and_bad_values_are_reported(tmp_path):
    (tmp_path / "a.csv").write_text("id,name,n\n1,one,5\n2,two,x\n")
    (tmp_path / "b.csv").write_text("id\n9\n")
    (tmp_path / "r.csv").write_text("a,b\n1,9\n2,404\n")
    spec = parse_spec(
        {
            "name": "t",
            "nodes": [
                {"label": "A", "properties": {"name": {"type": "string"}, "n": {"type": "int"}},
                 "source": {"file": "a.csv", "key": "id"}},
                {"label": "B", "source": {"file": "b.csv", "key": "id"}},
            ],
            "relationships": [{"type": "R", "from": "A", "to": "B", "source": {"file": "r.csv", "from_key": "a", "to_key": "b"}}],
        },
        base_dir=tmp_path,
    )
    ds = read_dataset(spec)
    joined = "\n".join(ds.errors)
    assert "'x'" in joined or "invalid literal" in joined
    assert "endpoint not found" in joined and "404" in joined


def test_neptune_bulk_format(tmp_path):
    spec = load_spec(SAMPLE)
    written = write_bulk(spec, read_dataset(spec), tmp_path)
    assert written["nodes/Service.csv"] == 50
    with open(tmp_path / "nodes" / "Service.csv", newline="") as fh:
        header = next(csv.reader(fh))
    assert header[:3] == [":ID", ":LABEL", "_id:String"] and "tier:Long" in header
    with open(tmp_path / "edges" / "DEPENDS_ON.csv", newline="") as fh:
        header = next(csv.reader(fh))
    assert header[:4] == [":ID", ":START_ID", ":END_ID", ":TYPE"] and "critical:Bool" in header


# ── max-tokens retry helpers ─────────────────────────────────────────


def test_retry_instruction_is_added_to_a_copy():
    msgs = [{"role": "user", "content": [{"text": "q"}]}]
    out = _with_instruction(msgs, "BE BRIEF")
    assert out[-1]["content"][-1] == {"text": "BE BRIEF"}
    assert msgs == [{"role": "user", "content": [{"text": "q"}]}]  # original untouched
    system = [{"text": "sys"}, {"cachePoint": {"type": "default"}}]
    assert _system_with_instruction(system, "BE BRIEF")[-1] == {"text": "BE BRIEF"}
    assert system[-1] == {"cachePoint": {"type": "default"}}


# ── AgentCore client event protocol ──────────────────────────────────


def test_client_events_drop_internals():
    from types import SimpleNamespace

    from kgagent.app import to_client_events

    assert list(to_client_events({"data": "Hel", "agent": object()})) == [{"type": "text", "text": "Hel"}]
    msg = {"message": {"role": "assistant", "content": [{"text": "x"}, {"toolUse": {"name": "get_node", "input": {"node_id": "A:1"}, "toolUseId": "t"}}]}}
    assert list(to_client_events(msg)) == [{"type": "tool_use", "name": "get_node", "input": {"node_id": "A:1"}}]
    # Tool RESULTS (user-role messages carrying graph data) are never forwarded.
    assert list(to_client_events({"message": {"role": "user", "content": [{"toolResult": {"content": [{"text": "rows"}]}}]}})) == []
    result = SimpleNamespace(metrics=SimpleNamespace(accumulated_usage={"inputTokens": 3}), __str__=None)
    out = list(to_client_events({"result": result}))
    assert out[0]["type"] == "result" and out[0]["usage"] == {"inputTokens": 3}


# ── model / cache / tracing helpers ──────────────────────────────────


def test_cache_strategy_handles_inference_profile_arns():
    from kgagent.core.builder import cache_strategy

    assert cache_strategy("global.anthropic.claude-opus-5-5") == "auto"
    # An application inference profile ARN hides the model name; "auto" would
    # silently disable caching, so the explicit strategy is used.
    arn = "arn:aws:bedrock:us-east-1:123456789012:application-inference-profile/abc123"
    assert cache_strategy(arn) == "anthropic"
    assert cache_strategy(arn, override="off") == "off"
    assert cache_strategy("amazon.nova-pro-v1:0") == "auto"


def test_prompt_version_tracks_prompt_content():
    from kgagent.core.builder import prompt_version

    assert prompt_version("a") == prompt_version("a") != prompt_version("b")
    assert len(prompt_version("a")) == 12


def test_query_cache_keeps_successes_only():
    from kgagent.backend.base import QueryResult
    from kgagent.tools import QueryCache

    cache = QueryCache(max_entries=2)
    k1, k2, k3 = (QueryCache.key(f"q{i}", {"a": i}, 10) for i in range(3))
    cache.put(k1, QueryResult(records=[{"x": 1}], row_count=1))
    cache.put(k2, QueryResult(error="boom"))
    assert cache.get(k1).records == [{"x": 1}] and cache.get(k2) is None
    cache.put(k2, QueryResult(row_count=0))
    cache.put(k3, QueryResult(row_count=0))  # evicts the least recently used (k1)
    assert cache.get(k1) is None and cache.hits == 1
    cache.clear()
    assert cache.get(k3) is None


def test_neptune_tunnel_keeps_signed_host(monkeypatch):
    from kgagent.backend.neptune_backend import NeptuneBackend

    nb = NeptuneBackend("db.cluster-x.us-east-1.neptune.amazonaws.com", use_iam_auth=False, tunnel="127.0.0.1:18182")
    assert nb._url == "https://db.cluster-x.us-east-1.neptune.amazonaws.com:8182/openCypher"  # signed URL
    assert nb._send_url == "https://127.0.0.1:18182/openCypher"
    adapter = nb._session.get_adapter("https://127.0.0.1:18182/openCypher")
    assert adapter.poolmanager.connection_pool_kw["server_hostname"] == "db.cluster-x.us-east-1.neptune.amazonaws.com"


def test_neptune_retries_transient_engine_errors(monkeypatch):
    import kgagent.backend.neptune_backend as nbm
    from kgagent.backend.neptune_backend import NeptuneBackend

    class Resp:
        def __init__(self, status, text):
            self.status_code, self.text = status, text

        def json(self):
            return {"results": [{"n": 1}]}

    calls = []
    oom = Resp(500, '{"code":"MemoryLimitExceededException","message":"Operation terminated (out of memory)"}')
    replies = [oom, oom, Resp(200, "")]
    nb = NeptuneBackend("db.example", use_iam_auth=False)
    monkeypatch.setattr(nb._session, "post", lambda *a, **k: calls.append(1) or replies.pop(0))
    monkeypatch.setattr(nbm.time, "sleep", lambda s: None)
    r = nb.run_cypher("MATCH (n) RETURN 1 AS n")
    assert not r.error and r.records == [{"n": 1}] and len(calls) == 3

    # A non-retryable engine error (bad query) fails at once.
    calls.clear()
    replies[:] = [Resp(400, '{"code":"MalformedQueryException"}')]
    r = nb.run_cypher("MATCH (n RETURN n")
    assert "MalformedQueryException" in r.error and len(calls) == 1
