"""
Thread repository for data access
"""
import gzip
import json
import logging
import secrets
import uuid
from functools import cached_property
from typing import Dict, List, Optional, Any

import boto3
from botocore.exceptions import BotoCoreError, ClientError
from boto3.dynamodb.conditions import Attr, Key

from core.config import ARTIFACTS_BUCKET
from repositories.base import BOTO_CONFIG, DynamoDBRepository
from services.run_leases import current_fence, RunLeaseUnavailable
from models.thread import Thread
from models.common import ThreadStatus


logger = logging.getLogger(__name__)


# The list indexes (infra/modules/dynamodb). Each is <attr> + updated_at.
OWNER_INDEX = "owner_sub-updated_at-index"
AGENT_INDEX = "agent_record_id-updated_at-index"
SCOPE_INDEX = "scope-updated_at-index"
# Every thread carries the same `scope`, so SCOPE_INDEX is "all threads, newest
# first" — the admin's listing. Thread writes are a few per second at most, far
# under one index partition's write ceiling.
SCOPE_ALL = "all"
# What a list row shows of the transcript: the first question (the title) and
# the first answer (the preview line). The web clips them to 50 and 100 chars.
SUMMARY_CHARS = 300


def _text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(
            block.get("text", "") for block in content
            if isinstance(block, dict) and isinstance(block.get("text"), str)
        )
    return ""


def summary_of(values: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """What a list row needs of a transcript: the first human and first ai
    message (text only, clipped) and the turn count (ai messages).

    Stored on the item and projected into the list indexes, so a sidebar page is
    built from the index alone instead of every thread's whole transcript. It is
    also the `values` a listed thread carries — `messages` plus `turns`."""
    messages = [m for m in (values or {}).get("messages") or [] if isinstance(m, dict)]
    out: List[Dict[str, Any]] = []
    for kind in ("human", "ai"):
        first = next((m for m in messages if m.get("type") == kind), None)
        if first is not None:
            out.append({"type": kind, "content": _text_of(first.get("content"))[:SUMMARY_CHARS]})
    return {"messages": out, "turns": sum(1 for m in messages if m.get("type") == "ai")}


# Inline-only local installations reserve headroom when compacting history.
VALUES_MAX_BYTES = 380_000
ITEM_MAX_BYTES = 400 * 1024


def _item_bytes(item: dict) -> int:
    # The row contains strings, a small integer revision and two string maps.
    def size(value):
        if isinstance(value, dict):
            return 3 + len(value) + sum(len(k.encode()) + size(v) for k, v in value.items())
        if isinstance(value, str):
            return len(value.encode())
        return 21  # upper bound for a DynamoDB number
    return size(item)


# Prefer to keep recent tool results whole when clipping older results is enough.
RECENT_MESSAGES_KEPT = 10
TOOL_RESULT_CLIP = 2_000


def _clip_tool_results(messages: List[Any]) -> None:
    """Shorten oversized outputs on the copies destined for the transcript."""
    for message in messages:
        calls = message.get("tool_calls") if isinstance(message, dict) else None
        if not calls:
            continue
        clipped = []
        for call in calls:
            result = call.get("result") if isinstance(call, dict) else None
            if isinstance(result, (list, dict)):
                result = json.dumps(result, ensure_ascii=False)
            if isinstance(result, str) and len(result) > TOOL_RESULT_CLIP:
                call = {**call, "result": result[:TOOL_RESULT_CLIP] + " …[clipped to fit the 400 KB store]"}
            clipped.append(call)
        message["tool_calls"] = clipped


def fit_values(values: Optional[Dict[str, Any]], limit: int = VALUES_MAX_BYTES) -> str:
    """The transcript as stored: unchanged when it fits, else compacted.

    Clip older tool results first, then recent results if needed. When the
    transcript still exceeds the limit, drop older exchanges and count their
    messages in `trimmed_messages` for the UI.
    """
    text = json.dumps(values) if values else "{}"
    if len(text.encode("utf-8")) <= limit:
        return text
    out = dict(values or {})
    messages = [dict(m) if isinstance(m, dict) else m for m in out.get("messages") or []]
    _clip_tool_results(messages[:-RECENT_MESSAGES_KEPT])
    out["messages"] = messages
    text = json.dumps(out)
    if len(text.encode("utf-8")) > limit:
        _clip_tool_results(messages[-RECENT_MESSAGES_KEPT:])
        text = json.dumps(out)
    trimmed = int(out.get("trimmed_messages") or 0)
    while len(text.encode("utf-8")) > limit and len(messages) > 2:
        messages.pop(0)
        trimmed += 1
        # Start on a question so the shown history never opens mid-exchange.
        while messages and isinstance(messages[0], dict) and messages[0].get("type") != "human" and len(messages) > 2:
            messages.pop(0)
            trimmed += 1
        out["trimmed_messages"] = trimmed
        text = json.dumps(out)
    if len(text.encode()) > limit:
        # Local installations without an object bucket keep a bounded preview of
        # an unusually large final answer or question, including multi-byte text.
        # Never silently discard settings, files or metadata to make room.
        for message in messages:
            if not isinstance(message, dict):
                continue
            for key in ("content", "reasoning", "tool_calls", "charts", "verifications"):
                if key not in message:
                    continue
                raw = message[key]
                preview = raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False)
                if len(json.dumps(raw)) > TOOL_RESULT_CLIP:
                    if key in ("content", "reasoning"):
                        message[key] = preview[:TOOL_RESULT_CLIP] + " …[clipped to fit the 400 KB store]"
                    else:
                        message.pop(key)
                    message["clipped"] = True
            text = json.dumps(out)
            if len(text.encode()) <= limit:
                break
    if len(text.encode()) > limit:
        raise ThreadTooLarge("Thread data exceeds the available storage limit")
    return text


class ThreadConflict(Exception):
    """Another writer committed this revision first."""


class ThreadTooLarge(Exception):
    """The inline thread cannot fit and object storage is unavailable."""


class ThreadNotFound(ValueError):
    """The thread no longer exists."""


class ThreadAlreadyExists(Exception):
    """Another thread already owns this primary key."""


class ThreadRepository(DynamoDBRepository):
    """Thread repository using DynamoDB"""

    bucket = ARTIFACTS_BUCKET

    @cached_property
    def blobs(self):
        return boto3.client("s3", region_name=self.region_name, config=BOTO_CONFIG)

    def _item(self, thread: Thread) -> dict:
        item = {
            "thread_id": thread.thread_id,
            "created_at": thread.created_at,
            "updated_at": thread.updated_at,
            "revision": thread._revision + 1,
            "write_id": secrets.token_hex(16),
            "status": thread.status.value if isinstance(thread.status, ThreadStatus) else thread.status,
            "scope": SCOPE_ALL,
            "summary": json.dumps(summary_of(thread.values), ensure_ascii=False),
            "metadata": json.dumps(thread.metadata or {}, ensure_ascii=False),
            "values": json.dumps(thread.values or {}, ensure_ascii=False),
            "agent_name": thread.agent_name,
        }
        for key in ("owner_sub", "agent_record_id", "basic_chat_model_id"):
            if value := getattr(thread, key):
                item[key] = value
        if thread.agent_target:
            item["agent_target"] = {k: v for k, v in thread.agent_target.items() if v}
        if thread.queued_turns:
            item["queued_turns"] = json.dumps(thread.queued_turns, ensure_ascii=False)
        total = _item_bytes(item)
        if total <= ITEM_MAX_BYTES:
            return item
        if not self.bucket:
            available = ITEM_MAX_BYTES - total + len(item["values"].encode())
            item["values"] = fit_values(thread.values, min(available, VALUES_MAX_BYTES))
            return item

        # Immutable candidates: two concurrent saves cannot overwrite each
        # other's blob before DynamoDB selects the winning revision.
        key = f"thread-state/{thread.thread_id}/{uuid.uuid4().hex}.json.gz"
        data = gzip.compress(json.dumps({"values": thread.values or {}, "metadata": thread.metadata or {}},
                                        ensure_ascii=False).encode())
        item["values"] = "{}"
        item["snapshot"] = {"Key": key}
        response = self.blobs.put_object(Bucket=self.bucket, Key=key, Body=data,
                                         ContentType="application/json", ContentEncoding="gzip")
        if version := response.get("VersionId"):
            item["snapshot"]["VersionId"] = version
        # 'null' is an internal marker in the already-projected metadata string.
        # API metadata is always an object. Ordinary lists still need only the GSI.
        if _item_bytes(item) > ITEM_MAX_BYTES:
            item["metadata"] = "null"
        if _item_bytes(item) > ITEM_MAX_BYTES:
            self._discard(item["snapshot"])
            raise ThreadTooLarge("Thread index fields exceed the storage limit")
        return item

    def _discard(self, snapshot):
        if snapshot:
            try:
                self.blobs.delete_object(Bucket=self.bucket, **snapshot)
            except Exception:
                logger.warning("Could not remove old thread snapshot %s", snapshot["Key"], exc_info=True)

    def _current_write(self, thread_id):
        # An SDK retry of PutItem can fail its condition after the first request
        # committed but its response was lost. Retain the blob that commit names.
        return self.table.get_item(Key={"thread_id": thread_id}, ConsistentRead=True,
                                   ProjectionExpression="thread_id, write_id").get("Item")

    def create(self, thread: Thread) -> Thread:
        item = self._item(thread)
        try:
            self.table.put_item(Item=item, ConditionExpression="attribute_not_exists(thread_id)")
        except (ClientError, BotoCoreError) as exc:
            current = self._current_write(thread.thread_id)
            if not current or current.get("write_id") != item["write_id"]:
                if isinstance(exc, ClientError) and exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                    raise ThreadAlreadyExists(thread.thread_id) from exc
                raise
        thread._revision = item["revision"]
        thread._snapshot = item.get("snapshot")
        return thread

    def get(self, thread_id: str) -> Optional[Thread]:
        for _ in range(5):
            item = self.table.get_item(Key={"thread_id": thread_id}, ConsistentRead=True).get("Item")
            if item is None:
                return None
            try:
                return self._read_thread(item)
            except ClientError as exc:
                # A concurrent commit/deletion may reclaim the old object between
                # the table read and the download. Re-read the authoritative pointer.
                if exc.response["Error"]["Code"] not in ("NoSuchKey", "NoSuchVersion", "404"):
                    raise
        raise ThreadConflict(f"Thread {thread_id} changed while being read")

    def _read_thread(self, item: dict) -> Thread:
        if snapshot := item.get("snapshot"):
            response = self.blobs.get_object(Bucket=self.bucket, **snapshot)
            body = response["Body"]
            try:
                payload = json.loads(gzip.decompress(body.read()))
            finally:
                body.close()
            return self._to_thread(item, payload)
        return self._to_thread(item)

    def from_scan_item(self, item: dict) -> Optional[Thread]:
        # An eventually consistent scan/batch may name a superseded snapshot.
        return self.get(item["thread_id"]) if item.get("snapshot") else self._to_thread(item)

    @staticmethod
    def _to_thread(item: Dict[str, Any], payload=None) -> Thread:
        thread = Thread(
            thread_id=item["thread_id"],
            created_at=item["created_at"],
            updated_at=item["updated_at"],
            status=item.get("status", "idle"),
            values=payload["values"] if payload is not None else json.loads(item.get("values", "{}")),
            metadata=payload["metadata"] if payload is not None else json.loads(item.get("metadata", "{}")),
            owner_sub=item.get("owner_sub", ""),
            agent_record_id=item.get("agent_record_id", ""),
            agent_name=item.get("agent_name", ""),
            basic_chat_model_id=item.get("basic_chat_model_id") or None,
            agent_target=item.get("agent_target") or None,
            queued_turns=json.loads(item.get("queued_turns", "[]")),
        )
        thread._revision = int(item.get("revision", 0))
        thread._snapshot = item.get("snapshot")
        return thread

    def update(self, thread_id: str, thread: Thread) -> Thread:
        if thread_id != thread.thread_id:
            raise ValueError("Thread id differs from the row being updated")
        if not thread.created_at:
            existing = self.get(thread_id)
            if existing is None:
                raise ThreadNotFound(f"Thread {thread_id} not found")
            thread.created_at = existing.created_at
        fence = current_fence.get()
        if fence is not None:
            fence.check(thread_id)
        item = self._item(thread)
        condition = "attribute_exists(thread_id) AND attribute_not_exists(revision)"
        args = {}
        if thread._revision:
            condition = "revision = :revision"
            args["ExpressionAttributeValues"] = {":revision": thread._revision}
        put = dict(Item=item, ConditionExpression=condition, **args)
        try:
            if fence is None:
                self.table.put_item(**put)
            else:
                self.dynamodb.meta.client.transact_write_items(TransactItems=[
                    {"ConditionCheck": fence.condition(thread_id)},
                    {"Put": {"TableName": self.table_name, **put}},
                ])
        except RunLeaseUnavailable:
            self._discard(item.get("snapshot"))
            raise
        except (ClientError, BotoCoreError) as exc:
            # A retry can conflict with our own successful write. A later edit
            # can also supersede it before this read. Either way the candidate
            # may belong to the table's PITR history and must survive.
            current = self._current_write(thread_id)
            if not current or current.get("write_id") != item["write_id"]:
                code = exc.response["Error"]["Code"] if isinstance(exc, ClientError) else None
                if code == "TransactionCanceledException" and fence is not None:
                    reasons = [r.get("Code") for r in exc.response.get("CancellationReasons", [])]
                    if reasons and reasons[0] == "ConditionalCheckFailed":
                        fence.revoked.set()
                        raise RunLeaseUnavailable("The run lease is no longer held") from exc
                    if reasons[1:] == ["ConditionalCheckFailed"] or "TransactionConflict" in reasons:
                        raise ThreadConflict(f"Thread {thread_id} changed during the save") from exc
                if code == "TransactionConflictException":
                    raise ThreadConflict(f"Thread {thread_id} is being saved by another writer") from exc
                if code == "ConditionalCheckFailedException":
                    if not current:
                        raise ThreadNotFound(f"Thread {thread_id} not found") from exc
                    raise ThreadConflict(f"Thread {thread_id} changed during the save") from exc
                raise
        thread._revision = item["revision"]
        thread._snapshot = item.get("snapshot")
        return thread

    def delete(self, thread_id: str) -> None:
        # Historical rows still point to the snapshot after a thread is deleted.
        self.table.delete_item(Key={"thread_id": thread_id})

    def search(
        self,
        owner_sub: Optional[str],
        limit: int = 20,
        offset: int = 0,
        sort_by: str = "updated_at",
        sort_order: str = "desc",
        status: Optional[ThreadStatus] = None,
        metadata: Optional[Dict[str, Any]] = None,
        agent_record_id: Optional[str] = None,
    ) -> List[Thread]:
        """Threads owned by `owner_sub`, or all of them when it is None.

        `owner_sub` is positional and has no default on purpose: `None` has to
        be passed deliberately, so a caller that simply forgets the argument
        gets a TypeError rather than a listing of everyone's threads. Only the
        admin path passes None.

        `agent_record_id` narrows to one agent's conversations (the insights
        drill-down); with an owner as well, to that owner's.

        A list row, not a thread: `values` holds only the first question and
        answer (`summary_of`), which is all the sidebar shows. Open a thread
        with `get` for its transcript. This is one Query on a list index; it
        used to Scan the whole table and BatchGet every row's transcript.
        """
        if sort_by == "updated_at":
            try:
                return self._index_search(owner_sub, limit, offset, sort_order, status, metadata, agent_record_id)
            except ClientError as exc:
                # A table created before the indexes existed. Slow, but correct.
                if exc.response.get("Error", {}).get("Code") != "ValidationException":
                    print(f"Error listing threads: {exc}")
                    return []
        return self._scan_search(
            owner_sub, limit=limit, offset=offset, sort_by=sort_by, sort_order=sort_order,
            status=status, metadata=metadata, agent_record_id=agent_record_id,
        )

    def _index_search(self, owner_sub, limit, offset, sort_order, status, metadata, agent_record_id):
        if agent_record_id:
            index, key = AGENT_INDEX, Key("agent_record_id").eq(agent_record_id)
        elif owner_sub is not None:
            index, key = OWNER_INDEX, Key("owner_sub").eq(owner_sub)
        else:
            index, key = SCOPE_INDEX, Key("scope").eq(SCOPE_ALL)
        filters = []
        if agent_record_id and owner_sub is not None:
            filters.append(Attr("owner_sub").eq(owner_sub))
        if status:
            filters.append(Attr("status").eq(status.value if isinstance(status, ThreadStatus) else status))
        want = offset + limit
        kwargs: Dict[str, Any] = {
            "IndexName": index,
            "KeyConditionExpression": key,
            "ScanIndexForward": sort_order == "asc",
            # Limit counts items read before the filter; a little headroom keeps
            # an unfiltered first page to a single round trip.
            "Limit": min(want + 20, 1000),
        }
        if filters:
            expression = filters[0]
            for extra in filters[1:]:
                expression = expression & extra
            kwargs["FilterExpression"] = expression
        rows: List[Dict[str, Any]] = []
        while len(rows) < want:
            response = self.table.query(**kwargs)
            for item in response.get("Items", []):
                if item.get("metadata") == "null":
                    thread = self.get(item["thread_id"])
                    if thread is None or (owner_sub is not None and thread.owner_sub != owner_sub):
                        continue
                    item["metadata"] = json.dumps(thread.metadata)
                if metadata and not self._metadata_matches(item, metadata):
                    continue
                rows.append(item)
            last = response.get("LastEvaluatedKey")
            if not last:
                break
            kwargs["ExclusiveStartKey"] = last
        page = rows[offset:want]
        # Threads written before `summary` existed: read those few in full.
        legacy = [r["thread_id"] for r in page if "summary" not in r]
        full = {i["thread_id"]: i for i in self._get_many(legacy)} if legacy else {}
        out = []
        for row in page:
            if row["thread_id"] in full:
                item = full[row["thread_id"]]
                if owner_sub is not None and item.get("owner_sub") != owner_sub:
                    continue
                summary = summary_of(json.loads(item.get("values", "{}")))
            else:
                if "summary" not in row:  # deleted since the index read
                    continue
                item = row
                summary = json.loads(row["summary"])
            out.append(self._to_list_thread(item, summary))
        return out

    @staticmethod
    def _metadata_matches(item: Dict[str, Any], metadata: Dict[str, Any]) -> bool:
        item_metadata = json.loads(item.get("metadata", "{}"))
        return all(item_metadata.get(k) == v for k, v in metadata.items())

    @staticmethod
    def _to_list_thread(item: Dict[str, Any], summary: Dict[str, Any]) -> Thread:
        return Thread(
            thread_id=item["thread_id"],
            created_at=item.get("created_at", ""),
            updated_at=item["updated_at"],
            status=item.get("status", "idle"),
            values=summary,
            metadata=json.loads(item.get("metadata", "{}")),
            owner_sub=item.get("owner_sub", ""),
            agent_record_id=item.get("agent_record_id", ""),
            agent_name=item.get("agent_name", ""),
        )

    def _scan_search(
        self,
        owner_sub: Optional[str],
        limit: int = 20,
        offset: int = 0,
        sort_by: str = "updated_at",
        sort_order: str = "desc",
        status: Optional[ThreadStatus] = None,
        metadata: Optional[Dict[str, Any]] = None,
        agent_record_id: Optional[str] = None,
    ) -> List[Thread]:
        """The pre-index listing: a full-table Scan, sorted and sliced in memory.

        Kept for what the indexes do not cover — sorting by `created_at`, and a
        stack whose table predates them (Query on a missing index raises).
        """
        filters = []
        if owner_sub is not None:
            filters.append(Attr("owner_sub").eq(owner_sub))
        if status:
            status_value = status.value if isinstance(status, ThreadStatus) else status
            filters.append(Attr("status").eq(status_value))
        if agent_record_id:
            filters.append(Attr("agent_record_id").eq(agent_record_id))

        # Filtering server-side rather than after the fact: a thread the caller
        # may not see must never be materialised into a Thread object here.
        scan_kwargs = {}
        if filters:
            expression = filters[0]
            for extra in filters[1:]:
                expression = expression & extra
            scan_kwargs["FilterExpression"] = expression

        # Only what the filter, sort and slice need. `values` is the whole
        # transcript — 7.4MB of the live table's 7.5MB, 343 threads, one a 408KB
        # item — and a listing of 20 used to read and deserialise all of it on
        # every sidebar load. The page's full items are fetched afterwards.
        scan_kwargs["ProjectionExpression"] = "thread_id, created_at, updated_at, metadata"

        try:
            # A single scan() stops at DynamoDB's 1MB page limit, so follow
            # LastEvaluatedKey — otherwise threads past the first page silently
            # vanish from the list. Sorting happens in-memory below, so every
            # page has to be collected before the offset/limit slice is correct.
            threads_data = []
            while True:
                response = self.table.scan(**scan_kwargs)
                threads_data.extend(response.get("Items", []))
                last_key = response.get("LastEvaluatedKey")
                if not last_key:
                    break
                scan_kwargs["ExclusiveStartKey"] = last_key

            # Filter by metadata if provided
            if metadata:
                filtered = []
                for item in threads_data:
                    if item.get("metadata") == "null":
                        thread = self.get(item["thread_id"])
                        if thread is None:
                            continue
                        item["metadata"] = json.dumps(thread.metadata)
                    if self._metadata_matches(item, metadata):
                        filtered.append(item)
                threads_data = filtered

            # Sort (in-memory)
            reverse = sort_order == "desc"
            if sort_by in ("updated_at", "created_at"):
                threads_data.sort(key=lambda i: i[sort_by], reverse=reverse)

            # Paginate
            page = [i["thread_id"] for i in threads_data[offset : offset + limit]]
            result = []
            for item in self._get_many(page):
                thread = self.from_scan_item(item)
                if thread is not None and (owner_sub is None or thread.owner_sub == owner_sub):
                    result.append(thread)
            return result

        except ClientError as e:
            print(f"Error scanning threads: {e}")
            return []

    def owners_of(self, thread_ids: List[str]) -> Dict[str, str]:
        """thread id -> owner sub for those of `thread_ids` that exist and are
        owned. 100 ids per BatchGetItem, only the two attributes."""
        found: Dict[str, str] = {}
        ids = list(dict.fromkeys(t for t in thread_ids if t))
        for i in range(0, len(ids), 100):
            request = {self.table_name: {
                "Keys": [{"thread_id": t} for t in ids[i : i + 100]],
                "ProjectionExpression": "thread_id, owner_sub",
            }}
            while request:
                response = self.dynamodb.batch_get_item(RequestItems=request)
                for item in response.get("Responses", {}).get(self.table_name, []):
                    if item.get("owner_sub"):
                        found[item["thread_id"]] = item["owner_sub"]
                request = response.get("UnprocessedKeys") or {}
        return found

    def _get_many(self, thread_ids: List[str]) -> List[Dict[str, Any]]:
        """Full items for `thread_ids`, in that order.

        BatchGetItem takes 100 keys per call (the route caps `limit` at 100)
        and may hand some back as UnprocessedKeys under throttling, which are
        retried. A thread deleted since the scan is simply absent.
        """
        found: Dict[str, Dict[str, Any]] = {}
        for i in range(0, len(thread_ids), 100):
            request = {self.table_name: {"Keys": [{"thread_id": t} for t in thread_ids[i : i + 100]]}}
            while request:
                response = self.dynamodb.batch_get_item(RequestItems=request)
                for item in response.get("Responses", {}).get(self.table_name, []):
                    found[item["thread_id"]] = item
                request = response.get("UnprocessedKeys") or {}
        return [found[t] for t in thread_ids if t in found]










