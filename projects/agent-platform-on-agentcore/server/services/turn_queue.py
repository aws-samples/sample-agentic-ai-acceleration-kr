"""Requests a person sends while the agent is still working.

They wait on the conversation's own row and run one at a time, in order, once
the turn ahead of them finishes. On the row rather than in the task's memory: a
browser that closes, or a server task that is replaced, must not lose them.

An entry's id is the id its question will have in the transcript, and the write
that adds the question is the write that drops the entry (`save_question`). So a
task killed between the two leaves the entry waiting, and none runs twice.

Only a turn that finished normally starts the next one. After a Stop, a failure
or a redeploy the entries stay where they are until the person says go on: what
they asked for next usually assumed the turn before it had worked.
"""
import json
from typing import Any, Dict, List

from models.thread import Thread
from services.thread_service import ThreadService, mutate_thread

MAX_QUEUED_TURNS = 5
# The row also holds the conversation; a long document belongs in an attachment.
MAX_QUEUED_BYTES = 32 * 1024


class QueueRefused(Exception):
    """The request cannot wait: the queue is full, or it is too long."""


def add(service: ThreadService, thread_id: str, message: Dict[str, Any], config: Dict[str, Any]) -> Thread:
    entry = {
        "message": {"id": message["id"], "type": "human", "content": message["content"]},
        "config": config,
    }
    if len(json.dumps(entry, ensure_ascii=False).encode()) > MAX_QUEUED_BYTES:
        raise QueueRefused("예약하기에는 요청이 너무 깁니다. 파일로 첨부하거나 응답이 끝난 뒤 보내 주세요.")

    def change(thread: Thread) -> None:
        known = {q["message"]["id"] for q in thread.queued_turns} | {
            m.get("id") for m in thread.values.get("messages") or [] if isinstance(m, dict)
        }
        if message["id"] in known:
            return  # a retried request
        if len(thread.queued_turns) >= MAX_QUEUED_TURNS:
            raise QueueRefused(f"요청은 {MAX_QUEUED_TURNS}개까지 예약할 수 있습니다.")
        thread.queued_turns = [*thread.queued_turns, entry]

    return mutate_thread(service, thread_id, change)


def remove(service: ThreadService, thread_id: str, message_id: str) -> Thread:
    def change(thread: Thread) -> None:
        thread.queued_turns = without(thread.queued_turns, message_id)

    return mutate_thread(service, thread_id, change)


def without(entries: List[Dict[str, Any]], message_id: str) -> List[Dict[str, Any]]:
    return [entry for entry in entries if entry["message"]["id"] != message_id]


def save_question(service: ThreadService, thread_id: str, message: Dict[str, Any]) -> Thread:
    """Add a turn's question to the transcript, taking it off the queue if it
    waited there. One write, so it is never in both places or in neither."""
    def change(thread: Thread) -> None:
        stored = list(thread.values.get("messages") or [])
        if not any(isinstance(m, dict) and m.get("id") == message["id"] and m.get("type") == message["type"]
                   for m in stored):
            stored.append(message)
        thread.values["messages"] = stored
        if getattr(thread, "queued_turns", None):
            thread.queued_turns = without(thread.queued_turns, message["id"])

    return mutate_thread(service, thread_id, change)
