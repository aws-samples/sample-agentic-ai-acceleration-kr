"""A reopened conversation shows the apps its tool calls mounted.

The mount signal used to live only in the stream: a thread read back from storage
had the tool calls and no apps. The server now keeps each mount in
`values.mcpApps`, the shape the browser renders from.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from services.streaming_service import StreamingService  # noqa: E402

APP = {
    "toolCallId": "tool-1",
    "toolName": "drawio_create_diagram",
    "resourceUri": "ui://drawio/mcp-app.html",
    "recordId": "rec-1",
    "recordRevision": "v1",
    "executionRecordId": "rec-1",
    "executionRevision": "v1",
    "gatewayTarget": None,
    "serverToolName": "create_diagram",
    "messageId": "msg-1",
}


class Thread:
    def __init__(self):
        self.values = {"messages": [{"id": "1", "type": "human", "content": "그려줘"}]}


class Repo:
    def __init__(self):
        self.writes = 0

    def update(self, thread_id, thread):
        self.writes += 1


class Threads:
    def __init__(self, thread=None):
        self.thread = thread
        self.repository = Repo()

    def get_thread(self, thread_id):
        return self.thread


def service(threads):
    svc = StreamingService.__new__(StreamingService)
    svc.thread_service = threads
    return svc


def test_a_mounted_app_is_kept_with_the_thread():
    threads = Threads(Thread())

    service(threads)._remember_app("t", {**APP, "extra": "dropped"})

    assert threads.thread.values["mcpApps"] == [APP]
    assert threads.thread.values["messages"], "the transcript is left as it was"
    assert threads.repository.writes == 1


def test_a_repeated_signal_replaces_its_own_entry():
    threads = Threads(Thread())
    svc = service(threads)

    svc._remember_app("t", {**APP, "recordId": None})
    svc._remember_app("t", APP)
    svc._remember_app("t", {**APP, "toolCallId": "tool-2"})

    stored = threads.thread.values["mcpApps"]
    assert [a["toolCallId"] for a in stored] == ["tool-1", "tool-2"]
    assert stored[0]["recordId"] == "rec-1"


def test_a_signal_without_a_tool_call_is_not_stored():
    threads = Threads(Thread())

    service(threads)._remember_app("t", {"toolName": "x"})

    assert "mcpApps" not in threads.thread.values
    assert threads.repository.writes == 0


def test_a_failing_store_does_not_raise():
    class Broken(Threads):
        def get_thread(self, thread_id):
            raise RuntimeError("dynamodb is down")

    service(Broken())._remember_app("t", APP)


def test_a_missing_thread_is_ignored():
    service(Threads(None))._remember_app("t", APP)


def test_separate_messages_may_reuse_a_tool_call_id():
    threads = Threads(Thread())
    svc = service(threads)
    svc._remember_app("t", APP)
    svc._remember_app("t", {**APP, "messageId": "msg-2", "recordId": "second"})
    assert [a["recordId"] for a in threads.thread.values["mcpApps"]] == ["rec-1", "second"]
