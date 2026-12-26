"""Move explicitly identified legacy threads to a verified issuer and subject.

Check the identity of each thread owner against login/audit history first. The
same raw subject may belong to different people. Use --unowned for a selected
thread that predates ownership entirely.

    python scripts/backfill_thread_owner.py --thread-id THREAD --issuer ISS --owner-sub SUB --dry-run
"""
import argparse
import os
import sys
from pathlib import Path

import boto3
from botocore.exceptions import ClientError
from dotenv import load_dotenv

SERVER = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVER))
from core.identity import principal_id  # noqa: E402


def claim(table, thread_id, issuer, subject, *, unowned=False, dry_run=False):
    """Compare and set exactly one row, preserving concurrent state changes."""
    owner = principal_id(issuer, subject)
    expected = "" if unowned else subject
    row = table.get_item(Key={"thread_id": thread_id}, ConsistentRead=True,
                         ProjectionExpression="thread_id, owner_sub").get("Item")
    if not row:
        return "missing"
    if row.get("owner_sub") == owner:
        return "already migrated"
    if row.get("owner_sub", "") != expected:
        return "different owner"
    if dry_run:
        return "would migrate"
    match = "(attribute_not_exists(owner_sub) OR owner_sub = :old)" if unowned else "owner_sub = :old"
    try:
        table.update_item(
            Key={"thread_id": thread_id},
            UpdateExpression="SET owner_sub = :new ADD #revision :one",
            ExpressionAttributeNames={"#revision": "revision"},
            ConditionExpression=f"attribute_exists(thread_id) AND {match}",
            ExpressionAttributeValues={":old": expected, ":new": owner, ":one": 1},
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return "changed concurrently"
        raise
    return "migrated"


def main():
    load_dotenv(dotenv_path=SERVER / ".env")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--thread-id", required=True, action="append",
                        help="Verified thread ID. Repeat for additional verified threads of this owner.")
    parser.add_argument("--issuer", required=True, help="Verified token issuer URL.")
    parser.add_argument("--owner-sub", required=True, help="Raw subject from the issuer.")
    parser.add_argument("--unowned", action="store_true", help="Expect an absent or empty legacy owner.")
    parser.add_argument("--table", default=os.getenv("DYNAMODB_THREADS_TABLE", "langgraph-threads"))
    parser.add_argument("--region", default=os.getenv("AWS_REGION", "ap-northeast-1"))
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if not args.issuer or not args.owner_sub:
        parser.error("issuer and subject must be nonempty")
    if args.owner_sub.startswith("p1-") and len(args.owner_sub) == 67:
        parser.error("Expected a raw legacy subject, not an existing principal key.")
    print(f"Platform principal: {principal_id(args.issuer, args.owner_sub)}")
    table = boto3.resource("dynamodb", region_name=args.region).Table(args.table)
    success = True
    for thread_id in dict.fromkeys(args.thread_id):
        status = claim(table, thread_id, args.issuer, args.owner_sub,
                       unowned=args.unowned, dry_run=args.dry_run)
        print(f"{thread_id}: {status}")
        success = success and status in ("would migrate", "migrated", "already migrated")
    return 0 if success else 1


if __name__ == "__main__":
    sys.exit(main())
