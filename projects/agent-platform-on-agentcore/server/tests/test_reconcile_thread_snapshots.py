import pytest

from scripts.reconcile_thread_snapshots import reconcile


def key(thread):
    return f"thread-state/{thread}/{'a' * 32}.json.gz"


def entry(thread, version, latest=False):
    return {"Key": key(thread), "VersionId": version, "IsLatest": latest}


class Storage:
    def __init__(self, pages):
        self.pages = pages
        self.deleted = []

    def get_paginator(self, operation):
        assert operation == "list_object_versions"
        return self

    def paginate(self, Bucket, Prefix):
        assert Bucket == "artifacts" and Prefix == "thread-state/"
        yield from self.pages

    def delete_object(self, Bucket, Key, VersionId):
        assert Bucket == "artifacts"
        self.deleted.append((Key, VersionId))


class Threads:
    def __init__(self, refs):
        self.refs = refs

    def get_item(self, Key, ConsistentRead, **kwargs):
        assert ConsistentRead
        ref = self.refs.get(Key["thread_id"])
        return {"Item": {"snapshot": ref}} if ref else {}


def test_all_pages_versions_and_markers_are_compared_to_the_thread():
    storage = Storage([
        {"Versions": [entry("a", "v3", True), entry("a", "v2")]},
        {"DeleteMarkers": [entry("a", "marker"), entry("b", "old-marker")],
         "Versions": [entry("a", "v1"), entry("b", "null", True), entry("b", "old"),
                      entry("c", "uncommitted", True),
                      {"Key": "thread-state/unrecognized", "VersionId": "skip", "IsLatest": True}]}
    ])
    threads = Threads({"a": {"Key": key("a"), "VersionId": "v2"},
                       "b": {"Key": key("b")}})
    assert reconcile(storage, "artifacts", threads) == 6
    assert storage.deleted == []
    assert reconcile(storage, "artifacts", threads, apply=True) == 6
    assert set(storage.deleted) == {(key("a"), v) for v in ("v3", "v1", "marker")} | {
        (key("b"), "old-marker"), (key("b"), "old"), (key("c"), "uncommitted")}


def test_unresolved_data_versions_preserve_surviving_history():
    storage = Storage([{"Versions": [entry("a", "old"), entry("b", "old", True)],
                        "DeleteMarkers": [entry("a", "marker", True)]}])
    threads = Threads({"a": {"Key": key("a")}, "b": {"Key": key("b"), "VersionId": "missing"}})
    assert reconcile(storage, "artifacts", threads, apply=True) == 0
    assert not storage.deleted


def test_read_failure_cannot_be_mistaken_for_a_deleted_thread():
    class Unavailable:
        def get_item(self, **kwargs):
            raise RuntimeError("table unavailable")

    storage = Storage([{"Versions": [entry("a", "old", True)]}])
    with pytest.raises(RuntimeError, match="table unavailable"):
        reconcile(storage, "artifacts", Unavailable(), apply=True)
    assert not storage.deleted


def test_partial_deletion_can_resume_and_an_empty_rerun_does_nothing():
    class FlakyStorage(Storage):
        def __init__(self):
            super().__init__([{"Versions": [entry("deleted", "old"), entry("deleted", "new", True)]}])
            self.fail_once = True

        def delete_object(self, Bucket, Key, VersionId):
            if self.fail_once and VersionId == "new":
                self.fail_once = False
                raise RuntimeError("temporary S3 failure")
            super().delete_object(Bucket, Key, VersionId)
            self.pages[0]["Versions"] = [v for v in self.pages[0]["Versions"] if v["VersionId"] != VersionId]

    storage = FlakyStorage()
    threads = Threads({})
    with pytest.raises(RuntimeError, match="temporary S3"):
        reconcile(storage, "artifacts", threads, apply=True)
    assert reconcile(storage, "artifacts", threads, apply=True) == 1
    assert reconcile(storage, "artifacts", threads, apply=True) == 0
    assert storage.deleted == [(key("deleted"), "old"), (key("deleted"), "new")]


def test_authoritative_pointer_is_read_again_before_each_deletion():
    class FreshRead(Threads):
        def get_item(self, Key, ConsistentRead, **kwargs):
            self.refs = {} if not storage.deleted else {"t": {"Key": key("t"), "VersionId": "live"}}
            return super().get_item(Key, ConsistentRead, **kwargs)

    storage = Storage([{"Versions": [entry("t", "old"), entry("t", "live", True)]}])
    assert reconcile(storage, "artifacts", FreshRead({}), apply=True) == 1
    assert storage.deleted == [(key("t"), "old")]
