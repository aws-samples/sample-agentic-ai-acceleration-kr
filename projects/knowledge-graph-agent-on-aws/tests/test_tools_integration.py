"""Tool integration tests against a live Neo4j holding the sample dataset.

    docker compose up -d
    kgagent ingest --spec datasets/anycompany-ops/graph.yaml --target neo4j
    pytest -m integration

Runs against whichever backend the environment selects (NEPTUNE_ENDPOINT ->
Neptune, else local Neo4j), so the same tests check a Neptune deployment.
Skipped automatically when the graph is not reachable or the sample is not
loaded. No Bedrock calls.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from kgagent.core.config import AgentConfig
from kgagent.spec import load_spec

ROOT = Path(__file__).resolve().parent.parent
SAMPLE = ROOT / "datasets" / "anycompany-ops" / "graph.yaml"

pytestmark = pytest.mark.integration
QUERY_TOOLS = {"service_oncall", "services_without_runbook"}


@pytest.fixture(scope="module")
def tools():
    from kgagent.backend import make_backend
    from kgagent.tools import make_tools

    backend = make_backend()
    if not backend.health():
        pytest.skip("graph backend not reachable")
    r = backend.run_cypher("MATCH (s:Service) RETURN count(s) AS cnt")
    if r.error or not r.records or r.records[0]["cnt"] != 50:
        pytest.skip("sample dataset not loaded (kgagent ingest --spec datasets/anycompany-ops/graph.yaml)")
    built = make_tools(backend, load_spec(SAMPLE), AgentConfig.from_env(spec_path=str(SAMPLE)))
    yield {getattr(t, "tool_name", None) or t.__name__: t for t in built}
    backend.close()


def call(tools, name, **kwargs) -> dict:
    tool = tools[name]
    if name in QUERY_TOOLS:  # spec-defined PythonAgentTool: called with a tool_use dict
        out = tool._tool_func({"toolUseId": "t", "input": kwargs})["content"][0]["text"]
    else:
        out = tool(**kwargs)
    return json.loads(out)


def test_search_phrase_tokens_synonyms(tools):
    top = call(tools, "search_nodes", keyword="checkout")["matches"][0]
    assert top["_id"] == "Service:checkout-api"
    assert call(tools, "search_nodes", keyword="checkout api")["matches"][0]["_id"] == "Service:checkout-api"
    lag = call(tools, "search_nodes", keyword="kafka lag")
    assert lag["tier"] == "tokens" and lag["matches"][0]["_id"] == "Runbook:RB-118"
    assert call(tools, "search_nodes", keyword="k8s")["matches"][0]["_id"] == "Technology:eks"


def test_search_hides_retired(tools):
    ids = {m["_id"] for m in call(tools, "search_nodes", keyword="legacy")["matches"]}
    assert "Service:legacy-cart" not in ids and "Service:legacy-search" not in ids


def test_get_node_marks_retired(tools):
    out = call(tools, "get_node", node_id="Service:legacy-cart")
    assert out["node"]["active"] is False
    assert "error" in call(tools, "get_node", node_id="Service:nope")


def test_neighbors_paging_across_directions(tools):
    first = call(tools, "get_neighbors", node_id="Service:checkout-api", relationship="DEPENDS_ON", direction="out", page_size=4)
    assert first["page"]["total"] == 10 and first["page"]["next_page_offset"] == 4
    both = call(tools, "get_neighbors", node_id="Service:checkout-api", page_size=100)
    assert both["page"]["total"] == sum(both["counts"].values()) == len(both["neighbors"])


def test_traverse_blast_radius(tools):
    out = call(tools, "traverse", node_id="Service:config-service", relationship="DEPENDS_ON", direction="in", max_depth=6)
    assert out["total_reached"] == 18
    hop1 = {n["name"] for n in out["by_hop"][0]["nodes"]}
    assert {"pricing-service", "payment-gateway", "risk-rules-engine"} <= hop1


def test_find_paths(tools):
    out = call(tools, "find_paths", from_id="Engineer:e017", to_id="Service:fraud-scoring")
    assert out["paths"] and out["paths"][0]["length"] == 4


def test_count_nodes(tools):
    tiers = call(tools, "count_nodes", label="Service", group_by="tier")
    assert tiers["total"] == 47 and {g["key"]: g["count"] for g in tiers["groups"]} == {1: 22, 2: 18, 3: 7}
    sev = call(tools, "count_nodes", label="Incident", group_by="severity", connected_to="Service:checkout-api")
    assert sev["total"] == 6
    assert "error" in call(tools, "count_nodes", label="Service", group_by="owner")


def test_hierarchy(tools):
    sub = call(tools, "get_subtree", node_id="BusinessUnit:payments")
    assert sub["totals"] == {"Team": 3, "Service": 11, "Incident": 8, "Runbook": 6}
    anc = call(tools, "navigate", node_id="Team:payments-core", direction="ancestors")
    assert [r["_id"] for r in anc["results"]] == ["BusinessUnit:payments"]


def test_query_tools(tools):
    oncall = call(tools, "service_oncall", service_id="Service:payments-api")
    assert {r["rotation"] for r in oncall["records"]} == {"primary", "secondary"}
    gaps = call(tools, "services_without_runbook", tier=1)
    assert [r["service"] for r in gaps["records"]] == [
        "mobile-bff", "model-serving", "pricing-service", "risk-rules-engine", "user-profile-api"
    ]


def test_cypher_tool_is_read_only(tools):
    assert "error" in call(tools, "run_readonly_cypher", query="MATCH (n) DETACH DELETE n")
    ok = call(tools, "run_readonly_cypher", query="MATCH (s:Service) RETURN count(s) AS n")
    assert ok["records"] == [{"n": 50}]
