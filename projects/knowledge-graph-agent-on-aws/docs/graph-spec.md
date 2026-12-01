# Graph spec reference (`graph.yaml`)

One YAML file plugs a dataset into the agent. Everything domain-specific is
derived from it:

| Spec section | What it drives |
|---|---|
| `nodes`, `relationships`, `properties` | The schema section of the system prompt; property validation in `count_nodes` |
| `name_property`, `search_properties`, `display_properties` | How `search_nodes` matches and how every tool summarizes a node |
| `active` filters | Retired / soft-deleted records hidden by every tool, and the scope rules the prompt gives for hand-written Cypher |
| `hierarchy` | Registers the `navigate` and `get_subtree` tools |
| `query_tools` | Extra domain tools, each a parameterized read-only Cypher query |
| `examples` | Verified Cypher templates the prompt shows for questions no tool covers |
| `source` blocks | How `kgagent ingest` maps your CSV files onto nodes and relationships |

A complete worked example is [`datasets/anycompany-ops/graph.yaml`](../datasets/anycompany-ops/graph.yaml).
Check any spec with `kgagent validate --spec graph.yaml [--data] [--graph]`.

Identifiers (labels, relationship types, property names) must match
`[A-Za-z_][A-Za-z0-9_]*` — they are interpolated into Cypher, so the loader
rejects anything else.

## Top level

| Field | Required | Default | Meaning |
|---|---|---|---|
| `name` | yes | | Short dataset name, shown in the prompt. |
| `description` | | | One or two sentences on what the graph holds. |
| `id_property` | | `_id` | Node identity property. Must be unique across labels. `kgagent ingest` writes `"<Label>:<key>"`, which also lets tools derive the label from an id. |
| `agent` | | | See below. |
| `nodes` | yes | | List of node labels. |
| `relationships` | | | List of relationship types. |
| `hierarchy` | | | Optional containment tree. |
| `search.synonyms` | | | Keyword → extra search terms, e.g. `k8s: [eks]`. Keys are matched case-insensitively. |
| `query_tools` | | | Optional domain tools. |
| `examples` | | | Optional verified Cypher templates. |

### `agent`

| Field | Default | Meaning |
|---|---|---|
| `name` | `Knowledge graph assistant` | Used in the default role text. |
| `role` | generic | Who the assistant is and what it answers. First section of the prompt. |
| `language` | `auto` | `auto` replies in the language of the question; otherwise e.g. `Korean`. |
| `instructions` | | Domain rules appended to the prompt ("tier 1 = customer-facing", "blast radius means …"). Keep it to facts the model cannot infer from the schema. |

## `nodes`

```yaml
nodes:
  - label: Service
    description: A deployable software service.
    name_property: name                    # display name
    search_properties: [name, description] # what search_nodes matches
    display_properties: [tier, lifecycle]  # shown next to the name in tool results
    active: {property: lifecycle, not_in: [retired]}
    properties:
      name: {type: string, description: "Unique kebab-case name"}
      tier: {type: int, values: [1, 2, 3], description: "1 = customer-facing"}
      lifecycle: {type: string, values: [production, deprecated, retired]}
      owner_name: {type: string, column: OWNER}   # property name != CSV column
    source: {file: data/services.csv, key: service_id}
```

| Field | Meaning |
|---|---|
| `label` | Node label. |
| `description` | One line for the prompt. |
| `name_property` | Property used as the node's display name. |
| `search_properties` | String properties `search_nodes` matches (case-insensitive substring, then word overlap). Defaults to `name_property`. Keep them to names, titles and short descriptions. |
| `display_properties` | Small properties included whenever a node appears in a list (status, severity, dates). They let the model answer "which of these are tier 1?" without a call per node. |
| `properties` | Map of property → `{type, description, values, column}`. `type` is one of `string`, `int`, `float`, `bool`, `date` (dates are ISO-8601 strings, compared as strings). `values` lists known values; they are shown to the model and stop it guessing codes. `column` is the CSV column when it differs from the property name. |
| `active` | Retired-record filter, below. |
| `source` | CSV mapping for `kgagent ingest`: `file` (relative to the spec) and `key` (the column whose value becomes `"<Label>:<key>"`). Omit it when the data is already in a graph. |

### `active` — retired and soft-deleted records

Exactly one of:

- `{property: use_yn, equals: "Y"}` — active only when the property equals the
  value. A missing property counts as **inactive**.
- `{property: status, not_in: [archived, deleted]}` — active unless the
  property is one of the values. A missing property counts as **active**.

Every tool applies the filter; the prompt tells the model to apply it in
hand-written Cypher, and explicitly lists the labels that have **no** filter.
That second part matters: filtering a label on a property it does not carry
returns zero rows without any error, and it was the single most common cause
of empty answers in the project this sample grew out of.

`kgagent validate --graph` fails a filter whose property no node carries, or
that hides every node.

## `relationships`

```yaml
relationships:
  - type: DEPENDS_ON
    from: Service
    to: Service
    description: "(a)-[:DEPENDS_ON]->(b): a calls b at runtime."
    properties:
      kind: {type: string, values: [sync, async]}
    active: {property: active, equals: true}       # optional, same rules as nodes
    source: {file: data/deps.csv, from_key: service_id, to_key: depends_on_id}
```

Direction matters — say in the `description` what each direction means.
Self-referencing relationships (`from == to`) are listed in the prompt as
chains for the `traverse` tool. A type may appear more than once with
different label pairs. In `source`, a row whose `from_key` or `to_key` is
empty is skipped (no relationship); a key that matches no node is reported as
a dangling edge and blocks the load.

## `hierarchy`

A strict containment tree — every node has at most one parent at the level
above. Declaring it registers `navigate` and `get_subtree`.

```yaml
hierarchy:
  description: Ownership tree.
  levels:                                  # top -> bottom
    - label: BusinessUnit
    - label: Team
      parent_relationship: PART_OF         # must connect Team and BusinessUnit
      order_property: seq                  # optional sort key (default: name)
    - label: Service
      parent_relationship: OWNED_BY
  attachments:                             # counted per row by get_subtree
    - {label: Incident, relationship: AFFECTED, level: Service}
```

The edge direction (child → parent or parent → child) is read from the
relationship's `from`/`to`, so both modelling styles work. `kgagent validate
--graph` warns when a child has more than one parent, because subtree totals
would then double count.

## `query_tools`

Domain questions your users ask constantly, captured as tested queries
instead of hoping the model writes the right Cypher every time.

```yaml
query_tools:
  - name: service_oncall
    description: Current on-call engineers for a service. Use for "who do I page for X".
    parameters:
      service_id: {type: string, description: "Service _id, e.g. Service:checkout-api"}
      include_past: {type: boolean, default: false}
    cypher: |
      MATCH (e:Engineer)-[o:ON_CALL_FOR]->(s:Service {_id: $service_id})
      WHERE $include_past OR o.active = true
      RETURN e.name AS engineer, o.rotation AS rotation
    example_args: {service_id: "Service:checkout-api"}
```

- `name`: snake_case, unique, must not collide with a built-in tool.
- `parameters`: `type` is `string`, `integer`, `number` or `boolean`. A
  parameter with a `default` is optional. Values are bound as Cypher
  parameters (`$name`), never interpolated.
- `cypher`: must be read-only — checked when the spec loads and again on
  every call. Apply `active` filters yourself here.
- `example_args`: used by `kgagent validate --graph` to run the tool once.
- The first sentence of `description` goes into the prompt's tool guide; the
  whole description is the tool's description. Say *when* to use it.

Keep the total tool count under ~15–20: past that, tool selection degrades.

## `examples`

```yaml
examples:
  - question: Which team's services had the most incidents?
    cypher: |
      MATCH (i:Incident)-[:AFFECTED]->(:Service)-[:OWNED_BY]->(t:Team)
      RETURN t.name AS team, count(DISTINCT i) AS incidents ORDER BY incidents DESC LIMIT 5
    notes: Optional extra guidance shown above the query.
```

Shown in the prompt as templates for `run_readonly_cypher`. Only add queries
you have run — `kgagent validate --graph` runs each one. Wrong examples are
worse than none: the model copies them.

## Portable openCypher

The tools and the prompt stick to the subset Amazon Neptune and Neo4j both
accept. If you write `query_tools` or `examples`, follow the same rules —
each of these makes Neptune reject the query outright:

1. No `CALL` procedures or APOC; no `EXISTS { … }` / `COUNT { … }`
   subqueries (use a pattern predicate `WHERE NOT ((a)-[:R]->(:L))`).
2. Comments only with `//`.
3. Each MATCH pattern on one line.
4. No plain `MATCH` after an `OPTIONAL MATCH`.
