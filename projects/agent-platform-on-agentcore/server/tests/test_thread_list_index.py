"""The thread listing is one Query on a list index, carrying only the row.

It used to Scan the whole table: at 88k threads (589MB) a sidebar load read ~75k
RCU and took 6-9s, the server CPU sat at 100% deserialising transcripts, and 50
concurrent users got 57% 504s (bst load test, 2026-10-18). These pin which index
answers which listing, that no transcript is read for a page that has summaries,
and that a write carries what the indexes need (and nothing DynamoDB rejects).
"""
import json
import os
import sys

import pytest
from botocore.exceptions import ClientError

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from models.thread import Thread  # noqa: E402
from repositories import thread_repository as tr  # noqa: E402
from repositories.thread_repository import ThreadRepository, summary_of  # noqa: E402

TABLE = "threads"


def _values(n):
    return {"messages": [
        {"type": "human", "content": f"question {n}"},
        {"type": "ai", "content": [{"type": "text", "text": f"answer {n}"}]},
        {"type": "human", "content": "again"},
        {"type": "ai", "content": "second answer"},
    ]}


def _item(n, owner="me", agent="rec-a", legacy=False):
    item = {"thread_id": f"t{n:02d}", "created_at": f"2026-10-01T00:00:{n:02d}",
            "updated_at": f"2026-10-11T00:{n:02d}:00", "status": "busy" if n % 4 == 0 else "idle",
            "values": json.dumps(_values(n)), "metadata": json.dumps({"k": n % 2}),
            "owner_sub": owner, "agent_record_id": agent, "agent_name": "A", "scope": "all"}
    if not legacy:
        item["summary"] = json.dumps(summary_of(_values(n)))
    return item


class FakeIndexTable:
    """Query over in-memory items for the three list indexes, paged by Limit."""

    def __init__(self, items, missing_indexes=False):
        self.items, self.queries, self.missing = items, [], missing_indexes
        self.puts = []

    def query(self, IndexName, KeyConditionExpression, ScanIndexForward, Limit,
              FilterExpression=None, ExclusiveStartKey=None):
        if self.missing:
            raise ClientError({"Error": {"Code": "ValidationException", "Message": "no index"}}, "Query")
        self.queries.append(IndexName)
        attr = {tr.OWNER_INDEX: "owner_sub", tr.AGENT_INDEX: "agent_record_id", tr.SCOPE_INDEX: "scope"}[IndexName]
        value = KeyConditionExpression.get_expression()["values"][1]
        rows = sorted((i for i in self.items if i.get(attr) == value),
                      key=lambda i: i["updated_at"], reverse=not ScanIndexForward)
        start = int(ExclusiveStartKey["n"]) if ExclusiveStartKey else 0
        chunk = rows[start:start + Limit]
        if FilterExpression is not None:
            chunk = [i for i in chunk if _matches(FilterExpression, i)]
        # The index projection: no transcript.
        out = {"Items": [{k: v for k, v in i.items() if k != "values"} for i in chunk]}
        if start + Limit < len(rows):
            out["LastEvaluatedKey"] = {"n": str(start + Limit)}
        return out

    def put_item(self, Item, ConditionExpression, **kwargs):
        self.puts.append(Item)


def _matches(cond, item):
    expr = cond.get_expression()
    if expr["operator"] == "AND":
        return all(_matches(c, item) for c in expr["values"])
    name, value = expr["values"]
    return item.get(name.name) == value


class FakeResource:
    def __init__(self, items):
        self.by_id = {i["thread_id"]: i for i in items}
        self.batches = []

    def batch_get_item(self, RequestItems):
        keys = [k["thread_id"] for k in RequestItems[TABLE]["Keys"]]
        self.batches.append(keys)
        return {"Responses": {TABLE: [self.by_id[k] for k in keys if k in self.by_id]}}


def _repo(items, **kw):
    repo = ThreadRepository.__new__(ThreadRepository)
    repo.table_name = TABLE
    repo.table = FakeIndexTable(items, **kw)
    repo.dynamodb = FakeResource(items)
    return repo


ITEMS = ([_item(n) for n in range(1, 21)] + [_item(n, owner="other", agent="rec-b") for n in range(21, 31)])


def test_a_users_sidebar_queries_the_owner_index_and_reads_no_transcript():
    repo = _repo(ITEMS)
    page = repo.search("me", limit=5)
    assert repo.table.queries == [tr.OWNER_INDEX]
    assert repo.dynamodb.batches == []
    assert [t.thread_id for t in page] == ["t20", "t19", "t18", "t17", "t16"]
    assert page[0].values == {"messages": [{"type": "human", "content": "question 20"},
                                           {"type": "ai", "content": "answer 20"}], "turns": 2}


def test_admin_lists_every_thread_through_the_scope_index():
    repo = _repo(ITEMS)
    page = repo.search(None, limit=3, offset=1)
    assert repo.table.queries == [tr.SCOPE_INDEX]
    assert [t.thread_id for t in page] == ["t29", "t28", "t27"]


def test_an_agents_threads_use_the_agent_index_and_keep_the_owner_scope():
    repo = _repo(ITEMS)
    assert [t.thread_id for t in repo.search("me", limit=50, agent_record_id="rec-b")] == []
    assert len(repo.search(None, limit=50, agent_record_id="rec-b")) == 10
    assert set(repo.table.queries) == {tr.AGENT_INDEX}


def test_a_filtered_page_is_filled_across_query_pages():
    repo = _repo(ITEMS)
    busy = repo.search("me", limit=5, status="busy")
    assert [t.thread_id for t in busy] == ["t20", "t16", "t12", "t08", "t04"]
    odd = repo.search("me", limit=3, metadata={"k": 1})
    assert [t.thread_id for t in odd] == ["t19", "t17", "t15"]


def test_rows_written_before_summaries_are_read_in_full():
    items = [_item(n, legacy=n in (19, 17)) for n in range(1, 21)]
    repo = _repo(items)
    page = repo.search("me", limit=4)
    assert repo.dynamodb.batches == [["t19", "t17"]]
    assert page[1].values["messages"][0]["content"] == "question 19"
    assert page[1].values["turns"] == 2


def test_a_table_without_the_indexes_falls_back_to_the_scan(monkeypatch):
    repo = _repo(ITEMS, missing_indexes=True)
    called = {}
    monkeypatch.setattr(repo, "_scan_search", lambda *a, **kw: called.setdefault("scan", []) or [])
    repo.search("me", limit=5)
    assert "scan" in called


def test_created_at_sorting_still_uses_the_scan(monkeypatch):
    repo = _repo(ITEMS)
    monkeypatch.setattr(repo, "_scan_search", lambda *a, **kw: ["scanned"])
    assert repo.search("me", sort_by="created_at") == ["scanned"]
    assert repo.table.queries == []


@pytest.mark.parametrize("owner,agent", [("", ""), ("me", ""), ("", "rec-a")])
def test_writes_carry_index_fields_and_never_an_empty_key(owner, agent):
    repo = _repo([])
    thread = Thread(thread_id="t1", created_at="c", updated_at="u", values=_values(1),
                    owner_sub=owner, agent_record_id=agent)
    repo.create(thread)
    repo.update("t1", thread)
    for item in repo.table.puts:
        assert item["scope"] == "all"
        assert json.loads(item["summary"])["turns"] == 2
        for key in ("owner_sub", "agent_record_id"):
            assert item.get(key, None) != ""


def test_a_long_first_message_is_clipped_in_the_summary():
    summary = summary_of({"messages": [{"type": "human", "content": "x" * 5000}]})
    assert len(summary["messages"][0]["content"]) == tr.SUMMARY_CHARS
    assert summary["turns"] == 0


# --- the 400 KB item cap ------------------------------------------------------

def _huge(pairs, ai_bytes, tool_bytes=0):
    msgs = []
    for i in range(pairs):
        ai = {"type": "ai", "content": "a" * ai_bytes, "id": f"a{i}"}
        if tool_bytes:
            ai["tool_calls"] = [{"id": f"t{i}", "name": "fetch_url", "args": {}, "result": "r" * tool_bytes}]
        msgs += [{"type": "human", "content": f"q{i}", "id": f"h{i}"}, ai]
    return {"messages": msgs}


def test_a_transcript_that_fits_is_stored_unchanged():
    values = _huge(3, 100)
    assert json.loads(tr.fit_values(values)) == values


def test_old_tool_results_are_clipped_before_any_message_is_dropped():
    values = _huge(30, 200, tool_bytes=20_000)  # ~600 KB, mostly tool output
    stored = json.loads(tr.fit_values(values))
    assert len(stored["messages"]) == 60 and "trimmed_messages" not in stored
    assert len(stored["messages"][1]["tool_calls"][0]["result"]) < 2_100
    assert len(stored["messages"][-1]["tool_calls"][0]["result"]) == 20_000  # recent kept whole
    assert len(json.dumps(stored).encode()) <= tr.VALUES_MAX_BYTES


def test_the_oldest_exchanges_go_when_clipping_is_not_enough():
    values = _huge(40, 15_000)  # ~600 KB of answers
    stored = json.loads(tr.fit_values(values))
    assert len(json.dumps(stored).encode()) <= tr.VALUES_MAX_BYTES
    assert stored["messages"][0]["type"] == "human"
    assert stored["trimmed_messages"] == 80 - len(stored["messages"])
    assert stored["messages"][-1]["id"] == "a39"


def test_every_save_of_a_huge_thread_fits_the_item_cap():
    repo = _repo([])
    thread = Thread(thread_id="t1", created_at="c", updated_at="u", values=_huge(40, 15_000), owner_sub="me")
    repo.update("t1", thread)
    assert len(repo.table.puts[-1]["values"].encode()) <= tr.VALUES_MAX_BYTES
    assert json.loads(repo.table.puts[-1]["summary"])["turns"] == 40  # the true count, not the kept one


def test_large_runtime_result_on_first_turn_keeps_its_call_and_fits_the_item():
    values = _huge(1, 80, tool_bytes=1)
    call = values["messages"][-1]["tool_calls"][0]
    call["result"] = [{"text": "문서 한 줄\n" * 40_000}]
    stored = tr.fit_values(values)
    assert len(stored.encode()) <= tr.VALUES_MAX_BYTES
    saved = json.loads(stored)["messages"][-1]["tool_calls"][0]
    assert saved["id"] == call["id"]
    assert saved["result"].endswith("[clipped to fit the 400 KB store]")
    assert isinstance(call["result"], list)


def test_a_collision_reallocates_without_overwriting_and_a_save_cannot_recreate_a_deleted_row(monkeypatch):
    from services.thread_service import ThreadNotFound, ThreadService

    repo = _repo([])
    items = {}

    def conditional_put(Item, ConditionExpression, ExpressionAttributeValues=None):
        thread_id = Item["thread_id"]
        if ConditionExpression == "attribute_not_exists(thread_id)":
            allowed = thread_id not in items
        else:
            assert ConditionExpression == "revision = :revision"
            allowed = items.get(thread_id, {}).get("revision") == ExpressionAttributeValues[":revision"]
        if not allowed:
            raise ClientError({"Error": {"Code": "ConditionalCheckFailedException"}}, "PutItem")
        items[thread_id] = Item

    monkeypatch.setattr(repo.table, "put_item", conditional_put)
    monkeypatch.setattr(repo.table, "get_item", lambda Key, **kwargs: {"Item": items.get(Key["thread_id"])},
                        raising=False)
    ids = iter(["first", "first", "second"])
    monkeypatch.setattr("services.thread_service.uuid.uuid4", lambda: next(ids))
    service = ThreadService(repo)
    first = service.create_thread("alice")
    second = service.create_thread("bob")
    assert first.thread_id == "first" and second.thread_id == "second"
    assert items["first"]["owner_sub"] == "alice"
    del items["first"]
    with pytest.raises(ThreadNotFound):
        repo.update(first.thread_id, first)
    assert "first" not in items


class RevisionTable(FakeIndexTable):
    def __init__(self):
        super().__init__([])
        self.before_put = None

    def get_item(self, Key, **kwargs):
        return {"Item": self.items[0]} if self.items else {}

    def put_item(self, Item, ConditionExpression, ExpressionAttributeValues=None):
        if self.before_put:
            change, self.before_put = self.before_put, None
            change()
        old = self.items[0] if self.items else {}
        if ConditionExpression == "attribute_not_exists(thread_id)":
            allowed = not old
        elif ConditionExpression == "revision = :revision":
            allowed = old.get("revision") == ExpressionAttributeValues[":revision"]
        else:
            assert ConditionExpression == "attribute_exists(thread_id) AND attribute_not_exists(revision)"
            allowed = bool(old) and "revision" not in old
        if not allowed:
            raise ClientError({"Error": {"Code": "ConditionalCheckFailedException"}}, "PutItem")
        self.items[:] = [Item]

    def delete_item(self, Key):
        return {"Attributes": self.items.pop()}


class MemoryBlobs:
    def __init__(self):
        self.objects = {}

    def put_object(self, Bucket, Key, Body, **kwargs):
        self.objects[Key] = Body
        return {"VersionId": "v"}

    def get_object(self, Bucket, Key, VersionId):
        from io import BytesIO
        return {"Body": BytesIO(self.objects[Key])}

    def delete_object(self, Bucket, Key, VersionId):
        del self.objects[Key]


def _writable_repo():
    repo = _repo([])
    repo.bucket = "test-blobs"
    repo.blobs = MemoryBlobs()
    repo.table = RevisionTable()
    return repo


def test_oversized_answer_metadata_and_files_round_trip_and_list():
    from models.thread import ThreadStateUpdate
    from services.thread_service import ThreadService
    repo = _writable_repo()
    values = _huge(1, 500_000)
    values["files"] = {"한글": "x" * 180_000}
    metadata = {"kind": "document", "context": "메타데이터" * 40_000}
    thread = Thread(thread_id="t", created_at="c", updated_at="u", values=values,
                    owner_sub="me", metadata=metadata)
    repo.create(thread)
    stored = repo.table.items[0]
    assert tr._item_bytes(stored) < tr.ITEM_MAX_BYTES
    assert stored["metadata"] == "null" and stored["values"] == "{}"
    assert json.loads(stored["summary"])["turns"] == 1
    assert repo.get("t").values == values
    page = repo.search("me", metadata={"kind": "document"})
    assert page[0].metadata == metadata and page[0].values["turns"] == 1

    service = ThreadService(repo)
    service.update_thread_state("t", ThreadStateUpdate(metadata={"new": True}))
    assert repo.get("t").values == values
    assert len(repo.blobs.objects) == 2
    repo.delete("t")
    assert repo.get("t") is None
    assert repo._read_thread(stored).values == values


def test_legacy_revision_conflict_replays_file_and_message_edits_without_clobbering():
    from models.thread import ThreadStateUpdate
    from services.thread_service import ThreadService
    repo = _writable_repo()
    repo.table.items[:] = [_item(1)]  # legacy row without a revision
    service = ThreadService(repo)
    msg = {"type": "ai", "content": "streamed answer", "id": "new"}
    repo.table.before_put = lambda: service.update_thread_messages("t01", [msg])
    service.update_thread_state("t01", ThreadStateUpdate(values={"files": ["one"]}, metadata={"tab": 2}))
    saved = repo.get("t01")
    assert saved.values["messages"] == _values(1)["messages"] + [msg]
    assert saved.values["files"] == ["one"] and saved.metadata["tab"] == 2

    # Reverse the winner. Both large candidate objects must remain private to
    # their writer until CAS succeeds; only the winning candidate can be read through the row.
    msg = {**msg, "content": "long" * 125_000}
    repo.table.before_put = lambda: service.update_thread_state(
        "t01", ThreadStateUpdate(values={"files": ["two"]}))
    service.update_thread_messages("t01", [msg])
    saved = repo.get("t01")
    assert saved.values["files"] == ["two"]
    assert saved.values["messages"] == _values(1)["messages"] + [msg]
    assert saved._snapshot["Key"] in repo.blobs.objects


def test_local_storage_bounds_the_final_pair_and_refuses_irreducible_metadata():
    repo = _writable_repo()
    repo.bucket = ""
    thread = Thread(thread_id="t", created_at="c", updated_at="u",
                    values={"messages": [{"type": "human", "content": "問" * 140_000},
                                         {"type": "ai", "content": "答" * 140_000}]})
    repo.create(thread)
    saved = repo.get("t")
    assert [m["type"] for m in saved.values["messages"]] == ["human", "ai"]
    assert all(m["clipped"] for m in saved.values["messages"])
    assert tr._item_bytes(repo.table.items[0]) <= tr.ITEM_MAX_BYTES
    saved.metadata = {"value": "X" * tr.ITEM_MAX_BYTES}
    with pytest.raises(tr.ThreadTooLarge):
        repo.update("t", saved)
    assert not repo.get("t").metadata


def test_takeover_rejects_pending_thread_commit_and_preserves_history():
    from types import SimpleNamespace
    from services.run_leases import RunFence, RunLeases, RunLeaseUnavailable, current_fence
    repo = _writable_repo()
    thread = Thread(thread_id="t", created_at="c", updated_at="u", values=_huge(1, 500_000))
    repo.create(thread)
    initial_key = thread._snapshot["Key"]
    leases = RunLeases(SimpleNamespace(table_name="runs"), 8000, clock=lambda: 10)
    fence = RunFence(leases, "t", "old-run")

    def transact(TransactItems):
        condition, put = TransactItems
        assert condition == {"ConditionCheck": {
            "TableName": "runs",
            "Key": {"thread_id": "t"},
            "ConditionExpression": "run_id = :run AND lease_until >= :now",
            "ExpressionAttributeValues": {":run": "old-run", ":now": 10_000},
        }}
        assert put["Put"]["Item"]["revision"] == 2
        assert put["Put"]["ExpressionAttributeValues"] == {":revision": 1}
        raise ClientError({"Error": {"Code": "TransactionCanceledException"},
                           "CancellationReasons": [{"Code": "ConditionalCheckFailed"}, {"Code": "None"}]},
                          "TransactWriteItems")

    repo.dynamodb.meta = SimpleNamespace(client=SimpleNamespace(transact_write_items=transact))
    token = current_fence.set(fence)
    try:
        thread.metadata = {"late": True}
        with pytest.raises(RunLeaseUnavailable):
            repo.update("t", thread)
    finally:
        current_fence.reset(token)
    assert fence.revoked.is_set()
    assert initial_key in repo.blobs.objects
    assert not repo.get("t").metadata


def test_combined_size_moves_transcript_out_and_keeps_inline_metadata_for_listing(monkeypatch):
    repo = _writable_repo()
    values = _huge(1, 275_000)
    metadata = {"note": "x" * 150_000}
    repo.create(Thread(thread_id="t", created_at="c", updated_at="u", values=values,
                       owner_sub="me", metadata=metadata))
    stored = repo.table.items[0]
    assert stored["snapshot"] and json.loads(stored["metadata"]) == metadata
    assert tr._item_bytes(stored) <= tr.ITEM_MAX_BYTES
    monkeypatch.setattr(repo.blobs, "get_object", lambda **kw: pytest.fail("list downloaded the transcript"))
    assert repo.search("me")[0].metadata == metadata


def test_sdk_retry_after_committed_put_keeps_its_snapshot(monkeypatch):
    repo = _writable_repo()
    write = repo.table.put_item

    def lose_response_then_retry(**args):
        write(**args)
        write(**args)  # the retry sees the revision committed by the first request

    monkeypatch.setattr(repo.table, "put_item", lose_response_then_retry)
    thread = Thread(thread_id="t", created_at="c", updated_at="u", values=_huge(1, 500_000))
    repo.create(thread)
    assert repo.get("t").values == thread.values
    thread.metadata = {"updated": True}
    repo.update("t", thread)
    assert repo.get("t").metadata == thread.metadata
    assert thread._snapshot["Key"] in repo.blobs.objects


@pytest.mark.parametrize("code", ["TransactionConflictException", "TransactionCanceledException", "InternalServerError"])
def test_response_loss_and_sdk_conflict_reopens_the_committed_transcript(monkeypatch, code):
    repo = _writable_repo()
    thread = Thread(thread_id="t", created_at="c", updated_at="u", values=_huge(1, 500_000))
    repo.create(thread)
    original = repo.table.items[0]
    put = repo.table.put_item

    def commit_then_fail(**kwargs):
        put(**kwargs)
        raise ClientError({"Error": {"Code": code}}, "PutItem")

    monkeypatch.setattr(repo.table, "put_item", commit_then_fail)
    thread.values = {"messages": [{"type": "ai", "content": "새" * 200_000}]}
    repo.update("t", thread)
    assert repo.get("t").values == thread.values
    assert repo._read_thread(original).values == _huge(1, 500_000)


def test_write_history_survives_an_ambiguous_recovery_read(monkeypatch):
    repo = _writable_repo()
    thread = Thread(thread_id="t", created_at="c", updated_at="u", values=_huge(1, 500_000))
    repo.create(thread)
    put = repo.table.put_item

    def put_then_fail(**kwargs):
        put(**kwargs)
        raise ClientError({"Error": {"Code": "TransactionConflictException"}}, "PutItem")

    def unavailable(_):
        raise RuntimeError("read unavailable")

    monkeypatch.setattr(repo.table, "put_item", put_then_fail)
    monkeypatch.setattr(repo, "_current_write", unavailable)
    thread.metadata = {"saved": True}
    with pytest.raises(RuntimeError, match="read unavailable"):
        repo.update("t", thread)
    assert repo.get("t").metadata == thread.metadata
