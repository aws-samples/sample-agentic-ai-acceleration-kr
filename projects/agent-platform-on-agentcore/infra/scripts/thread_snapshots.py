"""Export the exact S3 snapshots named by a DynamoDB scan and rebind them on restore."""
import argparse
import gzip
import hashlib
import json
import os
import uuid
from contextlib import closing
from pathlib import Path


def reference(row):
    if "snapshot" not in row:
        return None
    ref = {k: v["S"] for k, v in row["snapshot"]["M"].items()}
    thread_id = row["thread_id"]["S"]
    if "/" in thread_id or not ref.get("Key", "").startswith(f"thread-state/{thread_id}/"):
        raise ValueError(f"Invalid snapshot key for thread {thread_id}")
    if ref.keys() - {"Key", "VersionId"}:
        raise ValueError(f"Invalid snapshot reference for thread {thread_id}")
    return ref


def read_snapshot(s3, bucket, owner, ref):
    response = s3.get_object(Bucket=bucket, ExpectedBucketOwner=owner, **ref)
    with closing(response["Body"]) as stream:
        data = stream.read()
    payload = json.loads(gzip.decompress(data))
    if not isinstance(payload["values"], dict) or not isinstance(payload["metadata"], dict):
        raise ValueError(f"Invalid thread snapshot {ref['Key']}")
    return data, response.get("VersionId")


def capture(s3, bucket, owner, scan, directory):
    directory.mkdir(parents=True, exist_ok=True)
    entries = {}
    for row in scan["Items"]:
        ref = reference(row)
        if ref is None:
            continue
        tid = row["thread_id"]["S"]
        data, version = read_snapshot(s3, bucket, owner, ref)
        digest = hashlib.sha256(data).hexdigest()
        (directory / digest).write_bytes(data)
        entries[tid] = {"source": ref, "version": version, "sha256": digest}
    (directory / "manifest.json").write_text(json.dumps({"bucket": bucket, "threads": entries}))


def rebind(s3, bucket, owner, scan, directory, *, upload):
    manifest = directory / "manifest.json"
    entries = json.loads(manifest.read_text())["threads"] if manifest.exists() else {}
    found = set()
    for row in scan["Items"]:
        ref = reference(row)
        if ref is None:
            continue
        tid = row["thread_id"]["S"]
        entry = entries.get(tid)
        if not entry or entry["source"] != ref:
            raise ValueError(f"No matching snapshot backup for thread {tid}")
        found.add(tid)
        digest = entry["sha256"]
        if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
            raise ValueError(f"Invalid snapshot digest for thread {tid}")
        data = (directory / digest).read_bytes()
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError(f"Corrupt snapshot backup for thread {tid}")
        if upload:
            # Upload under a fresh immutable key. Even a forced same-bucket
            # restore cannot overwrite a key-only pointer in live/PITR rows.
            key = f"thread-state/{tid}/{uuid.uuid4().hex}.json.gz"
            response = s3.put_object(Bucket=bucket, ExpectedBucketOwner=owner, Key=key,
                                     Body=data, ContentType="application/json", ContentEncoding="gzip")
            ref = {"Key": key}
            if version := response.get("VersionId"):
                ref["VersionId"] = version
        elif entry.get("version"):
            ref = {**ref, "VersionId": entry["version"]}
        reopened, _ = read_snapshot(s3, bucket, owner, ref)
        if hashlib.sha256(reopened).hexdigest() != digest:
            raise ValueError(f"Restored snapshot differs from backup for thread {tid}")
        row["snapshot"] = {"M": {k: {"S": v} for k, v in ref.items()}}
    if set(entries) != found:
        raise ValueError("Snapshot manifest and scanned thread IDs differ")


def verify_rows(s3, bucket, owner, scan, directory):
    """Open the pointers from the post-write scan just as the server would."""
    manifest = directory / "manifest.json"
    entries = json.loads(manifest.read_text())["threads"] if manifest.exists() else {}
    seen = set()
    for row in scan["Items"]:
        ref = reference(row)
        if ref is not None:
            tid = row["thread_id"]["S"]
            data, _ = read_snapshot(s3, bucket, owner, ref)
            if hashlib.sha256(data).hexdigest() != entries[tid]["sha256"]:
                raise ValueError(f"Restored thread {tid} does not match archived content")
            seen.add(tid)
    if seen != set(entries):
        raise ValueError("Restored thread references differ from the backup")


def verify_files(s3, bucket, owner, directory, *, exclude_snapshots):
    def digest(stream):
        result = hashlib.sha256()
        for part in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(part)
        return result.digest()

    count = 0
    for path in directory.rglob("*"):
        key = path.relative_to(directory).as_posix()
        if not path.is_file() or (exclude_snapshots and key.startswith("thread-state/")):
            continue
        response = s3.get_object(Bucket=bucket, Key=key, ExpectedBucketOwner=owner)
        with closing(response["Body"]) as stored, path.open("rb") as archived:
            if digest(stored) != digest(archived):
                raise ValueError(f"Restored file differs from backup: {key}")
        count += 1
    return count


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("capture", "restore", "existing", "verify", "files", "clean"))
    parser.add_argument("bucket")
    parser.add_argument("owner")
    parser.add_argument("scan", nargs="?", type=Path)
    parser.add_argument("directory", nargs="?", type=Path)
    parser.add_argument("output", nargs="?", type=Path)
    parser.add_argument("--exclude-snapshots", action="store_true")
    args = parser.parse_args()
    import boto3
    s3 = boto3.client("s3", region_name=os.environ.get("AWS_REGION"))
    if args.action == "clean":
        # Rehearsal buckets are versioned. 's3 rb --force' leaves versions.
        target = {"Bucket": args.bucket, "ExpectedBucketOwner": args.owner}
        while True:
            page = s3.list_object_versions(**target)
            versions = [{"Key": obj["Key"], "VersionId": obj["VersionId"]}
                        for kind in ("Versions", "DeleteMarkers") for obj in page.get(kind, [])]
            if not versions:
                break
            result = s3.delete_objects(**target, Delete={"Objects": versions})
            if result.get("Errors"):
                raise RuntimeError(f"Could not clean rehearsal bucket {args.bucket}")
        s3.delete_bucket(**target)
        return
    if args.action == "files":
        print(verify_files(s3, args.bucket, args.owner, args.scan, exclude_snapshots=args.exclude_snapshots))
        return
    scan = json.loads(args.scan.read_text())
    if args.action == "capture":
        capture(s3, args.bucket, args.owner, scan, args.directory)
    elif args.action == "verify":
        verify_rows(s3, args.bucket, args.owner, scan, args.directory)
    else:
        rebind(s3, args.bucket, args.owner, scan, args.directory, upload=args.action == "restore")
        args.output.write_text(json.dumps(scan))


if __name__ == "__main__":
    main()
