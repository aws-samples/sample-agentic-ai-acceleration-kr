"""Find unreachable thread snapshots. Drain all thread writers before using --apply."""
import argparse
import os
import re
from itertools import groupby
from operator import itemgetter
from pathlib import Path

import boto3
from dotenv import load_dotenv

PREFIX = "thread-state/"
# ThreadRepository writes one immutable candidate at this path per oversized save.
SNAPSHOT = re.compile(r"thread-state/([^/]+)/[0-9a-f]{32}\.json\.gz")


def inventory(s3, bucket):
    for page in s3.get_paginator("list_object_versions").paginate(Bucket=bucket, Prefix=PREFIX):
        # The API returns data and markers in separate arrays. Restore key order
        # so even a key spanning multiple pages is considered in its entirety.
        entries = [(entry["Key"], entry["VersionId"], entry["IsLatest"], kind == "Versions")
                   for kind in ("Versions", "DeleteMarkers") for entry in page.get(kind, [])]
        yield from sorted(entries, key=itemgetter(0))


def reconcile(s3, bucket, table, *, apply=False):
    count = 0
    for key, group in groupby(inventory(s3, bucket), key=itemgetter(0)):
        match = SNAPSHOT.fullmatch(key)
        if not match:
            continue
        entries = list(group)
        data_versions = {version for _, version, _, is_data in entries if is_data}
        latest = next((version for _, version, current, is_data in entries if current and is_data), None)
        for _, version, _, _ in entries:
            row = table.get_item(Key={"thread_id": match[1]}, ConsistentRead=True,
                                 ProjectionExpression="#snap", ExpressionAttributeNames={"#snap": "snapshot"})
            ref = row.get("Item", {}).get("snapshot")
            if ref is not None:
                if not isinstance(ref, dict) or not isinstance(ref.get("Key"), str):
                    raise ValueError(f"Cannot interpret snapshot reference on thread {match[1]}")
                if ref["Key"] == key:
                    # A key-only pointer reads the latest object. If its latest
                    # entry is a marker, or a pinned version is missing, leave all
                    # surviving versions available for recovery.
                    live = ref.get("VersionId", latest)
                    if live not in data_versions:
                        print(f"Retaining versions for unresolved reference {key}")
                        break
                    if version == live:
                        continue
            print(f"{'Deleting' if apply else 'Would delete'} {key} version {version}")
            if apply:
                s3.delete_object(Bucket=bucket, Key=key, VersionId=version)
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
    print(f"{count} {'deleted' if args.apply else 'unreferenced'} versions")


if __name__ == "__main__":
    main()
