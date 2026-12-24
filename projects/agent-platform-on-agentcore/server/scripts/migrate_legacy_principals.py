"""Offline migration of explicitly verified legacy accounts to issuer-qualified IDs.

Supply only subjects whose complete legacy history has been verified to belong
to this issuer. A subject shared by multiple issuers cannot be migrated as an
account. Use backfill_thread_owner.py for individually attributed threads.
Pause all writers during cutover, including collectors. Defaults to a dry run.
"""
import argparse
import json
import os
import re
import sys
from pathlib import Path

import boto3
from boto3.dynamodb.types import TypeDeserializer, TypeSerializer
from dotenv import load_dotenv

SERVER = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVER))
from core.identity import principal_id  # noqa: E402

TABLES = {
    "threads": ("DYNAMODB_THREADS_TABLE", ("thread_id",)),
    "knowledge": ("KNOWLEDGE_TABLE", ("kb_key",)),
    "apps": ("APPS_TABLE", ("app_id",)),
    "teams": ("TEAMS_TABLE", ("pk", "sk")),
    "usage": ("USAGE_TABLE", ("pk", "sk")),
    "prefs": ("PREFS_TABLE", ("pk", "sk")),
    "users": ("USERS_TABLE", ("pk",)),
}
SERIALIZE = TypeSerializer().serialize
DESERIALIZE = TypeDeserializer().deserialize


def mapped_row(kind, old, subjects, issuer, provider):
    """Change only identity fields owned by each schema, retaining all other attributes."""
    row = old.copy()
    if kind == "threads" and row.get("owner_sub") in subjects:
        row["owner_sub"] = subjects[row["owner_sub"]]
        row["revision"] = row.get("revision", 0) + 1
    elif kind == "knowledge" and row.get("owner_id") in subjects:
        # Existing managed S3 prefixes and connector configuration still serve this KB.
        row["owner_id"] = subjects[row["owner_id"]]
    elif kind == "apps" and "doc" in row:
        doc = json.loads(row["doc"])
        changed = False
        for item, field in [(doc, "owner_sub"), (doc, "suspended_by"), (doc.get("pending") or {}, "requested_by"),
                            *((v, "uploaded_by") for v in doc.get("versions", []))]:
            if item.get(field) in subjects:
                item[field] = subjects[item[field]]
                changed = True
        if changed:
            row["owner_sub"] = doc["owner_sub"]
            row["rev"] += 1
            doc["rev"] = int(row["rev"])
            row["doc"] = json.dumps(doc, ensure_ascii=False, separators=(",", ":"))
    elif kind == "prefs":
        prefix, sep, raw = row["pk"].partition("#")
        if sep and prefix == "PREFS" and raw in subjects:
            row["pk"] = "PREFS#" + subjects[raw]
    elif kind == "teams" and row["pk"] == "BUDGET" and row["sk"].startswith("U#"):
        raw = row["sk"][2:]
        if raw in subjects:
            row["sk"] = "U#" + subjects[raw]
    elif kind == "teams" and row["pk"] == "GRANT":
        if any(row.get(field) in subjects for field in ("sub", "requested_by", "decided_by")):
            # This key controls which person receives the tool permission. Check
            # its full value, including any '#' in the subject or tool name.
            if not row.get("sub") or not row.get("tool") or row["sk"] != f'{row["sub"]}#{row["tool"]}':
                raise ValueError("Tool grant key disagrees with its subject or tool")
            for field in ("sub", "requested_by", "decided_by"):
                if row.get(field) in subjects:
                    row[field] = subjects[row[field]]
            row["sk"] = f'{row["sub"]}#{row["tool"]}'
    elif kind == "usage":
        if row.get("owner_sub") in subjects:
            row["owner_sub"] = subjects[row["owner_sub"]]
        if re.fullmatch(r"(?:USERS|GUARDRAIL_USERS|AGENT#.+#USERS)#\d{4}-\d{2}", row["pk"]):
            day, sep, raw = row["sk"].partition("#U#")
            if sep and re.fullmatch(r"D#\d{4}-\d{2}-\d{2}", day) and raw in subjects:
                row["sk"] = day + sep + subjects[raw]
    elif kind == "users" and not row.get("issuer") and row.get("sub") in subjects:
        # Old directory rows name a provider alias. The operator must also attest
        # which original alias corresponds to the verified issuer.
        if row.get("provider") != provider or row["pk"] != f'{provider}#{row["sub"]}':
            raise ValueError(f"Verify the legacy issuer/provider of directory row {row['pk']!r}")
        raw = row["sub"]
        row.update(pk="principal#" + subjects[raw], sub=subjects[raw], issuer=issuer, idp_sub=raw)
    return row


def apply_change(client, table, keys, old, row):
    """Keep key moves atomic. An existing destination must be reconciled explicitly."""
    old_key = {k: SERIALIZE(old[k]) for k in keys}
    new_key = {k: SERIALIZE(row[k]) for k in keys}
    changed = [k for k in row if row[k] != old.get(k)]
    if old_key != new_key:
        # Writers are stopped for the migration. Also catch changes to each
        # attribute read from the source and never overwrite another destination.
        names = {f"#a{i}": field for i, field in enumerate(old)}
        values = {f":v{i}": SERIALIZE(value) for i, value in enumerate(old.values())}
        condition = " AND ".join(f"#a{i} = :v{i}" for i in range(len(old)))
        client.transact_write_items(TransactItems=[
            {"Delete": {"TableName": table, "Key": old_key, "ConditionExpression": condition,
                        "ExpressionAttributeNames": names, "ExpressionAttributeValues": values}},
            {"Put": {"TableName": table, "Item": {k: SERIALIZE(v) for k, v in row.items()},
                     "ConditionExpression": "attribute_not_exists(#key)", "ExpressionAttributeNames": {"#key": keys[0]}}},
        ])
        return

    names = {f"#a{i}": field for i, field in enumerate(changed)}
    values = {f":new{i}": SERIALIZE(row[field]) for i, field in enumerate(changed)}
    conditions = []
    for i, field in enumerate(changed):
        if field in old:
            values[f":old{i}"] = SERIALIZE(old[field])
            conditions.append(f"#a{i} = :old{i}")
        else:
            conditions.append(f"attribute_not_exists(#a{i})")
    client.update_item(TableName=table, Key=old_key,
                       UpdateExpression="SET " + ", ".join(f"#a{i} = :new{i}" for i in range(len(changed))),
                       ConditionExpression=" AND ".join(conditions),
                       ExpressionAttributeNames=names, ExpressionAttributeValues=values)


def migrate(client, tables, subjects, issuer, provider, apply):
    for kind, table in tables.items():
        keys = TABLES[kind][1]
        changed = 0
        for page in client.get_paginator("scan").paginate(TableName=table, ConsistentRead=True):
            for item in page.get("Items", []):
                old = {key: DESERIALIZE(value) for key, value in item.items()}
                row = mapped_row(kind, old, subjects, issuer, provider)
                if row == old:
                    continue
                key = {field: old[field] for field in keys}
                print(f"{kind} {key} -> " + str({field: row[field] for field in keys}))
                if apply:
                    apply_change(client, table, keys, old, row)
                changed += 1
        print(f"{table}: {changed} {'migrated' if apply else 'would migrate'}")


def main():
    load_dotenv(SERVER / ".env")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--issuer", required=True, help="Previously verified issuer URL.")
    parser.add_argument("--provider", help="Original OIDC provider alias (only needed for OIDC directory rows).")
    parser.add_argument("--verified-subject", action="append", required=True,
                        help="Raw subject exclusively owned by this issuer throughout the source history. Repeatable.")
    parser.add_argument("--region", default=os.getenv("AWS_REGION", "ap-northeast-1"))
    parser.add_argument("--apply", action="store_true", help="Perform the reviewed migration with writers paused.")
    for kind, (env, _) in TABLES.items():
        parser.add_argument(f"--{kind}-table", default=os.getenv(env), help=f"Defaults to {env}.")
    args = parser.parse_args()
    subjects = {}
    for sub in args.verified_subject:
        if not sub or sub == "local" or re.fullmatch(r"p1-[0-9a-f]{64}", sub):
            parser.error("Expected a nonempty raw IdP subject.")
        subjects[sub] = principal_id(args.issuer, sub)
    tables = {kind: getattr(args, kind + "_table") for kind in TABLES if getattr(args, kind + "_table")}
    if not tables:
        parser.error("Provide at least one table name (environment or --<kind>-table).")
    if len(set(tables.values())) != len(tables):
        parser.error("Each schema requires its own table.")
    print("Configured tables: " + str(tables))
    print("Verified subjects: " + str(subjects))
    migrate(boto3.client("dynamodb", region_name=args.region), tables, subjects, args.issuer, args.provider, args.apply)


if __name__ == "__main__":
    main()
