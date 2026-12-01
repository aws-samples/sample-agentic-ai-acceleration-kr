#!/usr/bin/env python3
"""Re-run every case's golden_cypher against the live graph and show the result.

Expected answers go stale when the data changes, and a stale reference makes a
correct agent look wrong. In the project this sample came from, regenerating the
reference answers from the graph moved the measured score more than any tool
change did. Run this after every data load and update `expected_output` where
the printed ground truth no longer matches it.

    python evals/verify_cases.py [evals/cases/anycompany-ops.json] [--only name1,name2]
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from kgagent.backend import make_backend

HERE = Path(__file__).resolve().parent


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cases", nargs="?", default=str(HERE / "cases" / "anycompany-ops.json"))
    ap.add_argument("--only", default="")
    args = ap.parse_args()
    only = {x for x in args.only.split(",") if x}

    backend = make_backend()
    failures = 0
    try:
        for case in json.loads(Path(args.cases).read_text(encoding="utf-8")):
            if only and case["name"] not in only:
                continue
            cypher = (case.get("metadata") or {}).get("golden_cypher")
            print(f"\n## {case['name']}\nQ: {case['input']}\nexpected: {case.get('expected_output')}")
            if not cypher:
                print("  (no golden_cypher)")
                continue
            r = backend.run_cypher(cypher, row_limit=50, timeout_s=60)
            if r.error:
                failures += 1
                print(f"  ✗ {r.error}")
                continue
            for rec in r.records:
                print("  →", json.dumps(rec, ensure_ascii=False, default=str))
            if not r.records:
                print("  → (no rows)")
    finally:
        backend.close()
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
