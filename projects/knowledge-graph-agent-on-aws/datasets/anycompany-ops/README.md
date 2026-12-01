# AnyCompany platform-engineering sample (fictional)

A small, entirely **fictional** knowledge graph for exercising the agent:
AnyCompany's business units, teams, services, runtime dependencies,
technologies, engineers and on-call rotations, incidents, and runbooks. No
real company, system or person is described.

The data is shaped like what most teams already have as tables — a service
catalog / CMDB export, an incident tracker, a wiki of runbooks — and
[`graph.yaml`](graph.yaml) maps those plain CSVs onto a graph. Use it as the
template for your own data.

```
(BusinessUnit)<-[:PART_OF]-(Team)<-[:OWNED_BY]-(Service)-[:DEPENDS_ON {kind, critical}]->(Service)
                             ^                    |  ^  ^
              (Engineer)-[:MEMBER_OF]             |  |  └-[:DOCUMENTS]-(Runbook)
              (Engineer)-[:ON_CALL_FOR {rotation, active}]->(Service)
                                                  |  └-[:AFFECTED {impact}]-(Incident)
                                                  └-[:USES]->(Technology)
```

| Label | Rows | Notes |
|---|---|---|
| BusinessUnit | 4 | top of the hierarchy |
| Team | 14 | |
| Service | 50 | 3 retired (hidden by the tools), 2 deprecated |
| Technology | 12 | |
| Engineer | 42 | 3 per team |
| Incident | 28 | 2025-2026, SEV1-SEV3 |
| Runbook | 27 | 2 archived (hidden by the tools) |

475 relationships in total. Things the data deliberately contains, so the
eval can test them:

- **Retired records** — `legacy-cart`, `legacy-search`, `legacy-sso` and two
  archived runbooks. The tools must hide them; a few questions are only
  answered correctly if they do.
- **Inactive relationships** — every tier-1 service keeps its previous
  on-call rotation with `active: false`.
- **Coverage gaps** — tier-1 services with no runbook, or only an archived one.
- **Chains** — dependency chains up to 6 hops long (blast radius questions).
- **Deprecated dependencies** — an active service still calling a deprecated one.

## Files

- `data/*.csv` — the source tables (CMDB-style column names, e.g.
  `owner_team_id`, `depends_on_service_id`, `full_name`).
- `graph.yaml` — the spec: nodes, relationships, filters, hierarchy, two query
  tools, three verified examples, and the CSV mapping.
- `generate.py` — writes `data/*.csv`. Deterministic; edit it to change the
  dataset, then re-run `kgagent ingest` and `python evals/verify_cases.py`.

```bash
kgagent validate --spec datasets/anycompany-ops/graph.yaml --data
kgagent ingest   --spec datasets/anycompany-ops/graph.yaml           # Neo4j
kgagent ingest   --spec datasets/anycompany-ops/graph.yaml --target neptune-bulk --out build/bulk
```
