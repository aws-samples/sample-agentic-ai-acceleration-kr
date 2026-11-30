"""kgagent command line.

    kgagent validate   --spec graph.yaml [--data] [--graph]   check a spec (and its CSVs / the live graph)
    kgagent ingest     --spec graph.yaml --target neo4j       load the spec's CSVs into Neo4j
    kgagent ingest     --spec graph.yaml --target neptune-bulk --out build/bulk
    kgagent introspect --out graph.yaml                       draft a spec from a loaded graph
    kgagent prompt     --spec graph.yaml                      print the rendered system prompt
    kgagent ask        --spec graph.yaml "question"           one question
    kgagent chat       --spec graph.yaml                      interactive session

The spec path defaults to $GRAPH_SPEC, then ./graph.yaml. The graph backend is
chosen from the environment (NEPTUNE_ENDPOINT -> Neptune, else Neo4j); see
.env.example.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys

from .spec import SpecError, load_spec


def _spec_path(args) -> str:
    return args.spec or os.environ.get("GRAPH_SPEC") or "graph.yaml"


def _load(args):
    try:
        return load_spec(_spec_path(args))
    except SpecError as e:
        print(f"✗ {e}", file=sys.stderr)
        raise SystemExit(2) from e


# ── validate ─────────────────────────────────────────────────────────


def cmd_validate(args) -> int:
    spec = _load(args)
    print(f"✓ spec {spec.name!r}: {len(spec.nodes)} labels, {len(spec.relationships)} relationships"
          + (f", hierarchy {' -> '.join(lvl.label for lvl in spec.hierarchy.levels)}" if spec.hierarchy else "")
          + (f", {len(spec.query_tools)} query tools" if spec.query_tools else ""))
    failed = False
    if args.data:
        from .ingest import read_dataset

        ds = read_dataset(spec)
        for w in ds.warnings:
            print(f"  ! {w}")
        for e in ds.errors:
            print(f"  ✗ {e}")
        failed |= bool(ds.errors)
        if not ds.errors:
            print(f"✓ data: {len(ds.nodes)} nodes, {len(ds.edges)} relationships")
            for k, v in ds.counts().items():
                print(f"    {k:24s} {v}")
    if args.graph:
        from .backend import make_backend
        from .spec.check import check_graph

        backend = make_backend()
        try:
            rep = check_graph(spec, backend)
        finally:
            backend.close()
        for line in rep.ok:
            print(f"  ✓ {line}")
        for line in rep.warnings:
            print(f"  ! {line}")
        for line in rep.errors:
            print(f"  ✗ {line}")
        failed |= bool(rep.errors)
        print("✗ graph check failed" if rep.errors else "✓ graph matches the spec")
    return 1 if failed else 0


# ── ingest ───────────────────────────────────────────────────────────


def cmd_ingest(args) -> int:
    from .ingest import read_dataset

    spec = _load(args)
    ds = read_dataset(spec)
    for w in ds.warnings:
        print(f"  ! {w}")
    if ds.errors:
        for e in ds.errors:
            print(f"  ✗ {e}")
        print("✗ data has errors — nothing was written", file=sys.stderr)
        return 1
    if args.target == "neptune-bulk":
        from .ingest import write_bulk

        written = write_bulk(spec, ds, args.out)
        for path, n in written.items():
            print(f"  {path:32s} {n:7d} rows")
        print(f"✓ Neptune bulk-load files written to {args.out}/ — upload to S3, then run infra/load_neptune.sh")
        return 0

    from .ingest.neo4j_loader import load_neo4j

    loaded = load_neo4j(
        spec,
        ds,
        uri=os.environ.get("NEO4J_URI", "bolt://localhost:7687"),
        user=os.environ.get("NEO4J_USER", "neo4j"),
        password=os.environ.get("NEO4J_PASSWORD", "localdev-password"),
        database=os.environ.get("NEO4J_DATABASE") or None,
        wipe=args.wipe,
    )
    for k, n in loaded.items():
        print(f"  {k:24s} {n:7d}")
    print("✓ loaded into Neo4j")
    return 0


# ── introspect ───────────────────────────────────────────────────────


def cmd_introspect(args) -> int:
    from .backend import make_backend
    from .spec.introspect import introspect, to_yaml

    backend = make_backend()
    try:
        draft = introspect(backend, id_property=args.id_property)
    finally:
        backend.close()
    text = to_yaml(draft)
    if args.out == "-":
        print(text)
    else:
        if os.path.exists(args.out) and not args.force:
            print(f"✗ {args.out} exists; pass --force to overwrite", file=sys.stderr)
            return 1
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(text)
        print(f"✓ draft spec written to {args.out} — review the TODOs, then: kgagent validate --spec {args.out} --graph")
    return 0


# ── prompt / ask / chat ──────────────────────────────────────────────


def cmd_prompt(args) -> int:
    from .prompts.system import build_system_prompt

    print(build_system_prompt(_load(args)))
    return 0


class _TracePrinter:
    """Hook that prints each tool call to stderr (``--trace``)."""

    def register_hooks(self, registry, **_):
        from strands.hooks import BeforeToolCallEvent

        registry.add_callback(BeforeToolCallEvent, self._before)

    def _before(self, event):
        tu = event.tool_use
        args = json.dumps(tu.get("input", {}), ensure_ascii=False)
        print(f"  → {tu.get('name')}({args[:200]})", file=sys.stderr)


def _session(args):
    from .core.builder import SessionBuilder
    from .core.config import AgentConfig

    spec = _load(args)
    trace = args.trace

    class _Builder(SessionBuilder):
        def _build_hooks(self):
            hooks = super()._build_hooks()
            return hooks + [_TracePrinter()] if trace else hooks

    session = _Builder(AgentConfig.from_env(spec_path=_spec_path(args)), spec=spec).build()
    if not session.backend.health():
        print("WARNING: graph backend health check failed — is it reachable?", file=sys.stderr)
    return session


def cmd_ask(args) -> int:
    session = _session(args)
    try:
        print(session.invoke(" ".join(args.question)))
    finally:
        session.close()
    return 0


def cmd_chat(args) -> int:
    session = _session(args)
    print("Knowledge graph agent. Ask a question (empty line or Ctrl-D to quit).")
    try:
        while True:
            try:
                prompt = input("\n> ").strip()
            except EOFError:
                break
            if not prompt:
                break
            print(session.invoke(prompt))
    finally:
        session.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="kgagent", description=__doc__.split("\n\n")[0])
    parser.add_argument("-v", "--verbose", action="store_true", help="log every graph query")
    sub = parser.add_subparsers(dest="cmd", required=True)

    def add(name, fn, help_):
        p = sub.add_parser(name, help=help_)
        p.add_argument("--spec", help="path to graph.yaml (default: $GRAPH_SPEC or ./graph.yaml)")
        p.set_defaults(fn=fn)
        return p

    p = add("validate", cmd_validate, "check a spec, its CSV data, and/or the live graph")
    p.add_argument("--data", action="store_true", help="also read the spec's CSV sources")
    p.add_argument("--graph", action="store_true", help="also check the live graph")

    p = add("ingest", cmd_ingest, "load the spec's CSV sources into a graph")
    p.add_argument("--target", choices=["neo4j", "neptune-bulk"], default="neo4j")
    p.add_argument("--out", default="build/bulk", help="output dir for --target neptune-bulk")
    p.add_argument("--wipe", action="store_true", help="delete everything in the Neo4j database first")

    p = sub.add_parser("introspect", help="draft a graph.yaml from a loaded graph")
    p.add_argument("--out", default="graph.yaml", help="output path, or - for stdout")
    p.add_argument("--id-property", default="_id")
    p.add_argument("--force", action="store_true")
    p.set_defaults(fn=cmd_introspect)

    add("prompt", cmd_prompt, "print the rendered system prompt")
    p = add("ask", cmd_ask, "ask one question")
    p.add_argument("question", nargs="+")
    p.add_argument("--trace", action="store_true", help="print tool calls")
    p = add("chat", cmd_chat, "interactive session")
    p.add_argument("--trace", action="store_true", help="print tool calls")

    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(message)s")
    if args.verbose:
        logging.getLogger("kgagent").setLevel(logging.INFO)
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
