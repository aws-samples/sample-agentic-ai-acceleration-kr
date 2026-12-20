"""Find unreachable thread snapshots. Drain all thread writers before using --apply."""
import argparse
import os
import re
import time
from pathlib import Path

import boto3
from dotenv import load_dotenv

PREFIX = "thread-state/"
# ThreadRepository writes one immutable candidate at this path per oversized save.
SNAPSHOT = re.compile(r"thread-state/([^/]+)/[0-9a-f]{32}\.json\.gz")


def inventory(s3, bucket):
    for page in s3.get_paginator("list_object_versions").paginate(Bucket=bucket, Prefix=PREFIX):
        # Delete markers carry no transcript and preserve key-only read behavior.
        yield from page.get("Versions", [])


# Start the clock when a version is first observed to be unreachable. A snapshot
# may have been current for years before it was replaced or its thread deleted.
RETENTION_SECONDS = 35 * 24 * 3600
GC_TAG = "thread-snapshot-unreferenced"


def _reference(table, thread_id):
    row = table.get_item(Key={"thread_id": thread_id}, ConsistentRead=True,
                         ProjectionExpression="#snap", ExpressionAttributeNames={"#snap": "snapshot"})
    ref = row.get("Item", {}).get("snapshot")
    if ref is not None and (not isinstance(ref, dict) or not isinstance(ref.get("Key"), str)):
        raise ValueError(f"Cannot interpret snapshot reference on thread {thread_id}")
    return ref


def reconcile(s3, bucket, table, *, apply=False, clock=time.time):
    count = 0
    # PITR restores create a new table. An earlier table's observation cannot
    # establish when the restored table stopped referencing an object.
    table_id = table.table_id
    if not table_id:
        raise ValueError("Cannot identify the source table for retention")
    now = int(clock())
    for entry in inventory(s3, bucket):
        key, version = entry["Key"], entry["VersionId"]
        match = SNAPSHOT.fullmatch(key)
        if not match:
            continue
        obj = {"Bucket": bucket, "Key": key, "VersionId": version}
        tags = {t["Key"]: t["Value"] for t in s3.get_object_tagging(**obj)["TagSet"]}
        observed = tags.get(GC_TAG, "")
        ref = _reference(table, match[1])
        if ref and ref["Key"] == key:
            # Keep every version of a referenced key, including legacy
            # key-only and unresolved references. Reset any old observation.
            if observed and apply:
                del tags[GC_TAG]
                s3.put_object_tagging(**obj, Tagging={"TagSet": [
                    {"Key": k, "Value": v} for k, v in tags.items()]})
            continue
        identity, _, timestamp = observed.partition(":")
        if identity != table_id or not timestamp.isdecimal():
            print(f"{'Marking' if apply else 'Would mark'} {key} version {version} unreferenced")
            if apply:
                tags[GC_TAG] = f"{table_id}:{now}"
                s3.put_object_tagging(**obj, Tagging={"TagSet": [
                    {"Key": k, "Value": v} for k, v in tags.items()]})
            continue
        if now - int(timestamp) < RETENTION_SECONDS:
            continue
        print(f"{'Deleting' if apply else 'Would delete'} {key} version {version}")
        if apply:
            s3.delete_object(**obj)
        count += 1
    return count


def main():
    load_dotenv(Path(__file__).resolve().parents[1] / ".env")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bucket", default=os.getenv("ARTIFACTS_BUCKET"))
    parser.add_argument("--table", default=os.getenv("DYNAMODB_THREADS_TABLE"))
    parser.add_argument("--region", default=os.getenv("AWS_REGION", "ap-northeast-1"))
    parser.add_argument("--apply", action="store_true", help="Delete the listed versions with writers paused.")
    args = parser.parse_args()
    if not args.bucket or not args.table:
        parser.error("Specify the artifacts bucket and corresponding threads table for the same deployment")
    print(f"Bucket {args.bucket}, prefix {PREFIX}, threads table {args.table}, region {args.region}")
    session = boto3.Session(region_name=args.region)
    count = reconcile(session.client("s3"), args.bucket, session.resource("dynamodb").Table(args.table),
                      apply=args.apply)
    print(f"{count} {'deleted' if args.apply else 'eligible for deletion'} versions")


if __name__ == "__main__":
    main()
