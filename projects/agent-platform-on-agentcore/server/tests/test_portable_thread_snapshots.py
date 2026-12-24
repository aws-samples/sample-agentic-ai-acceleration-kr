import copy
import gzip
import importlib.util
import io
import json
from pathlib import Path

import pytest

from repositories.thread_repository import ThreadRepository

spec = importlib.util.spec_from_file_location(
    "thread_snapshots", Path(__file__).resolve().parents[2] / "infra/scripts/thread_snapshots.py")
snapshots = importlib.util.module_from_spec(spec)
spec.loader.exec_module(snapshots)


class VersionedBuckets:
    def __init__(self):
        self.keys = {}
        self.bad_reads = set()

    def put_object(self, Bucket, Key, Body, **kwargs):
        versions = self.keys.setdefault((Bucket, Key), {})
        version = f"{Bucket}-v{len(versions) + 1}"
        versions[version] = Body
        return {"VersionId": version}

    def get_object(self, Bucket, Key, VersionId=None, **kwargs):
        versions = self.keys[Bucket, Key]
        version = VersionId or next(reversed(versions))
        data = versions[version]
        if Bucket in self.bad_reads:
            data = gzip.compress(b'{"values":{},"metadata":{}}')
        return {"Body": io.BytesIO(data), "VersionId": version}


def world(*, pinned=True):
    s3 = VersionedBuckets()
    key = f"thread-state/t/{'a' * 32}.json.gz"
    payload = {"values": {"messages": [{"type": "human", "content": "원문" * 100_000}]}, "metadata": {"turn": 1}}
    response = s3.put_object(Bucket="source", Key=key, Body=gzip.compress(json.dumps(payload).encode()))
    ref = {"Key": {"S": key}}
    if pinned:
        ref["VersionId"] = {"S": response["VersionId"]}
    scan = {"Items": [{"thread_id": {"S": "t"}, "snapshot": {"M": ref}, "revision": {"N": "1"}}]}
    return s3, key, payload, scan


@pytest.mark.parametrize("pinned", [True, False])
def test_archived_pointer_reopens_its_original_content_in_another_bucket(tmp_path, pinned):
    s3, key, payload, scan = world(pinned=pinned)
    if pinned:
        s3.put_object(Bucket="source", Key=key, Body=gzip.compress(b'{"values":{"new":1},"metadata":{}}'))
    snapshots.capture(s3, "source", "owner", scan, tmp_path)
    s3.put_object(Bucket="source", Key=key, Body=gzip.compress(b'{"values":{"new":2},"metadata":{}}'))
    original = copy.deepcopy(scan)
    restored = copy.deepcopy(scan)
    snapshots.rebind(s3, "destination", "owner", restored, tmp_path, upload=True)
    snapshots.verify_rows(s3, "destination", "owner", restored, tmp_path)
    ref = snapshots.reference(restored["Items"][0])
    assert ref["Key"] != key and ref["VersionId"].startswith("destination-")
    repository = ThreadRepository.__new__(ThreadRepository)
    repository.bucket = "destination"
    repository.blobs = s3
    reopened = repository._read_thread({"thread_id": "t", "created_at": "", "updated_at": "", "snapshot": ref})
    assert reopened.values == payload["values"] and reopened.metadata == payload["metadata"]
    assert scan == original


def test_missing_archive_changed_rows_and_bad_destination_bytes_stop_the_restore(tmp_path):
    s3, key, _, scan = world()
    with pytest.raises(ValueError, match="No matching"):
        snapshots.rebind(s3, "dest", "owner", scan, tmp_path, upload=True)
    snapshots.capture(s3, "source", "owner", scan, tmp_path)
    changed = copy.deepcopy(scan)
    changed["Items"][0]["snapshot"]["M"]["VersionId"]["S"] = "unbacked"
    with pytest.raises(ValueError, match="No matching"):
        snapshots.rebind(s3, "dest", "owner", changed, tmp_path, upload=True)
    s3.bad_reads.add("dest")
    with pytest.raises(ValueError, match="differs"):
        snapshots.rebind(s3, "dest", "owner", scan, tmp_path, upload=True)
    for path in tmp_path.iterdir():
        if path.name != "manifest.json":
            path.write_bytes(b"bad")
    with pytest.raises(ValueError, match="Corrupt"):
        snapshots.rebind(s3, "dest", "owner", scan, tmp_path, upload=True)


def test_equal_file_counts_cannot_hide_corruption_in_a_restored_artifact(tmp_path):
    (tmp_path / "artifact").write_bytes(b"expected")
    s3 = VersionedBuckets()
    s3.put_object(Bucket="destination", Key="artifact", Body=b"same-len")
    with pytest.raises(ValueError, match="differs"):
        snapshots.verify_files(s3, "destination", "owner", tmp_path, exclude_snapshots=True)
    s3.put_object(Bucket="destination", Key="artifact", Body=b"expected")
    assert snapshots.verify_files(s3, "destination", "owner", tmp_path, exclude_snapshots=True) == 1
