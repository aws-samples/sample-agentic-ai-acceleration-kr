import pytest

from scripts.reconcile_thread_snapshots import GC_TAG, RETENTION_SECONDS, reconcile


def key(thread):
    return f"thread-state/{thread}/{'a' * 32}.json.gz"


def entry(thread, version, latest=False):
    return {"Key": key(thread), "VersionId": version, "IsLatest": latest}


class Storage:
    def __init__(self, pages):
        self.pages = pages
        self.deleted = []
        self.tags = {}

    def get_paginator(self, operation):
        assert operation == "list_object_versions"
        return self

    def paginate(self, Bucket, Prefix):
        assert Bucket == "artifacts" and Prefix == "thread-state/"
        yield from self.pages

    def get_object_tagging(self, Bucket, Key, VersionId):
        return {"TagSet": self.tags.get((Key, VersionId), [])}

    def put_object_tagging(self, Bucket, Key, VersionId, Tagging):
        self.tags[(Key, VersionId)] = Tagging["TagSet"]

    def delete_object(self, Bucket, Key, VersionId):
        assert Bucket == "artifacts"
        self.deleted.append((Key, VersionId))


class Threads:
    table_id = "threads-table-uuid"

    def __init__(self, refs):
        self.refs = refs

    def get_item(self, Key, ConsistentRead, **kwargs):
        assert ConsistentRead
        ref = self.refs.get(Key["thread_id"])
        return {"Item": {"snapshot": ref}} if ref else {}


def test_clock_starts_on_first_unreferenced_observation_and_markers_stay():
    storage = Storage([
        {"Versions": [entry("a", "v3", True), entry("a", "v2")]},
        {"DeleteMarkers": [entry("a", "marker"), entry("b", "old-marker")],
         "Versions": [entry("a", "v1"), entry("b", "null", True), entry("b", "old"),
                      entry("c", "uncommitted", True),
                      {"Key": "thread-state/unrecognized", "VersionId": "skip", "IsLatest": True}]}
    ])
    threads = Threads({"a": {"Key": key("a"), "VersionId": "v2"},
                       "b": {"Key": key("b")}})
    obj = (key("c"), "uncommitted")
    storage.tags[obj] = [{"Key": "keep", "Value": "owner-tag"}]
    assert reconcile(storage, "artifacts", threads, clock=lambda: 1) == 0
    assert len(storage.tags[obj]) == 1
    assert reconcile(storage, "artifacts", threads, apply=True, clock=lambda: 100) == 0
    assert storage.tags[obj] == [{"Key": "keep", "Value": "owner-tag"},
                                 {"Key": GC_TAG, "Value": f"{threads.table_id}:100"}]
    assert reconcile(storage, "artifacts", threads, apply=True, clock=lambda: 99 + RETENTION_SECONDS) == 0
    assert reconcile(storage, "artifacts", threads, clock=lambda: 100 + RETENTION_SECONDS) == 1
    assert storage.deleted == []
    assert reconcile(storage, "artifacts", threads, apply=True, clock=lambda: 100 + RETENTION_SECONDS) == 1
    assert storage.deleted == [obj]


def test_unresolved_data_versions_preserve_surviving_history():
    storage = Storage([{"Versions": [entry("a", "old"), entry("b", "old", True)],
                        "DeleteMarkers": [entry("a", "marker", True)]}])
    threads = Threads({"a": {"Key": key("a")}, "b": {"Key": key("b"), "VersionId": "missing"}})
    assert reconcile(storage, "artifacts", threads, apply=True) == 0
    assert not storage.deleted


def test_read_failure_cannot_be_mistaken_for_a_deleted_thread():
    class Unavailable(Threads):
        def get_item(self, **kwargs):
            raise RuntimeError("table unavailable")

    storage = Storage([{"Versions": [entry("a", "old", True)]}])
    with pytest.raises(RuntimeError, match="table unavailable"):
        reconcile(storage, "artifacts", Unavailable({}), apply=True)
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
    reconcile(storage, "artifacts", threads, apply=True, clock=lambda: 0)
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
    reconcile(storage, "artifacts", FreshRead({}), apply=True, clock=lambda: 0)
    assert reconcile(storage, "artifacts", FreshRead({}), apply=True) == 1
    assert storage.deleted == [(key("t"), "old")]


def test_live_and_restored_tables_restart_the_retention_window():
    storage = Storage([{"Versions": [entry("t", "v1", True)]}])
    table = Threads({})
    def apply(t):
        return reconcile(storage, "artifacts", table, apply=True, clock=lambda: t)
    assert apply(0) == 0
    table.refs["t"] = {"Key": key("t"), "VersionId": "v1"}
    assert apply(RETENTION_SECONDS) == 0
    del table.refs["t"]
    assert apply(2 * RETENTION_SECONDS) == 0
    table.table_id = "restored-table"
    assert apply(3 * RETENTION_SECONDS) == 0
    assert apply(4 * RETENTION_SECONDS) == 1
