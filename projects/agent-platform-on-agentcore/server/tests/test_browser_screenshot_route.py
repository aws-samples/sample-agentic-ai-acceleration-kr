"""Serving a browser screenshot back into a reopened thread.

The presigned URL the gateway Lambda returns lasts an hour, so a stored transcript
needs the S3 key instead — see services/browser_screenshot_service.py. What is
pinned here is the lookup: the key comes out of the thread's *own* stored messages
and never off the wire, which is what makes thread ownership a sufficient check.

The tool-result fixtures are the real wire shape, copied from an actual
InvokeHarness run against test_builtin_harness_agent: one plain JSON string, not
double-encoded, carrying both `url` and `s3_key`. A hand-rounded fixture would not
have caught that the gateway splits a long result across deltas, which is the bug
next door in [[project-harness-tool-result-deltas]].
"""
import hashlib
import json
import os
import sys

import pytest
from botocore.exceptions import ClientError
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import core.auth as auth  # noqa: E402
import routes.threads as thread_routes  # noqa: E402
from models.thread import Thread  # noqa: E402
from services.browser_screenshot_service import (  # noqa: E402
    BrowserScreenshotService,
    ScreenshotNotFound,
    ScreenshotsNotConfigured,
    find_screenshot_key,
    screenshot_key,
)

OWNER = auth.AuthUser(sub="sub-owner", username="owner", groups=["user"])
OTHER = auth.AuthUser(sub="sub-other", username="other", groups=["user"])

THREAD_ID = "c6ccde33-40cd-4ab8-869e-b49b91b2c080"
SCOPE = hashlib.sha256(THREAD_ID.encode()).hexdigest()
TOOL_CALL_ID = "tooluse_aRu1v9NS2gKk8vLJu3oerb"
KEY = f"screenshots/by-session/{SCOPE}/ab4d87f4cb86454eb6a68522124e50e9.png"
PNG = b"\x89PNG\r\n\x1a\nfake"

# Exactly what arrives as `result` on the stored tool call. The presigned URL is
# abbreviated; everything else is verbatim.
WIRE_RESULT = json.dumps(
    {
        "session": "bap-harnes-80fd020a",
        "status": "SUCCESS",
        "bytes": 280,
        "url": "https://bap-builtin-tools-123456789012.s3.amazonaws.com/"
        f"{KEY}?AWSAccessKeyId=ASIA5JMSTZPLTHVQDNBK&Signature=abc&Expires=1786688206",
        "expires_in_seconds": 3600,
        "s3_key": KEY,
    }
)


def _messages(result=WIRE_RESULT, tool_call_id=TOOL_CALL_ID):
    return [
        {"id": "m1", "type": "human", "content": "screenshot the page"},
        {
            "id": "m2",
            "type": "ai",
            "content": "Here it is.",
            "tool_calls": [
                {
                    "id": tool_call_id,
                    "name": "builtin-tools___browser_screenshot",
                    "args": {},
                    "status": "completed",
                    "result": result,
                }
            ],
        },
    ]


# --- key lookup ---------------------------------------------------------------


def test_the_key_is_read_off_the_real_wire_shape():
    assert screenshot_key(WIRE_RESULT) == KEY


def test_a_runtime_result_wrapped_in_content_blocks_yields_the_key():
    # A Strands runtime relays the content blocks it stored (agent-runtime/
    # agents/base.py), so the gateway's JSON sits inside a text block of a list.
    assert screenshot_key([{"text": WIRE_RESULT}]) == KEY
    assert screenshot_key([{"json": json.loads(WIRE_RESULT)}]) == KEY
    assert screenshot_key([{"text": "Navigated."}]) is None
    assert screenshot_key([WIRE_RESULT]) is None


def test_a_result_that_is_already_a_dict_works_too():
    """Not every producer stringifies: the persistence loop stores what it got."""
    assert screenshot_key(json.loads(WIRE_RESULT)) == KEY


@pytest.mark.parametrize(
    "result",
    [
        # Every other tool's result comes through the same field.
        "3 rows",
        '{"session":"s","status":"SUCCESS","bytes":280}',  # pre-s3_key Lambda
        '{"error":"screenshot failed"}',
        json.dumps({"s3_key": 42}),
        None,
        {},
    ],
    ids=["plain-text", "no-s3_key", "error", "non-string-key", "none", "empty"],
)
def test_anything_that_is_not_a_screenshot_yields_no_key(result):
    assert screenshot_key(result) is None


@pytest.mark.parametrize(
    "key",
    [
        "attachments/t-other/att1.png",
        "screenshots/../attachments/t-other/att1.png",
        "/etc/passwd",
    ],
    ids=["other-prefix", "traversal", "absolute"],
)
def test_a_key_outside_the_screenshot_prefix_is_refused(key):
    """The bucket holds only screenshots today, but the prefix is the contract:
    a tampered or buggy tool result must not become a general S3 reader."""
    assert screenshot_key(json.dumps({"s3_key": key})) is None


def test_the_newest_matching_tool_call_wins():
    """A re-run thread can repeat a tool call id; the recent capture is meant."""
    older = _messages(result=json.dumps({"s3_key": "screenshots/s/1.png"}))
    newer = _messages(result=json.dumps({"s3_key": "screenshots/s/2.png"}))

    assert find_screenshot_key(older + newer, TOOL_CALL_ID) == "screenshots/s/2.png"


@pytest.mark.parametrize(
    "name",
    [
        "my-server___fetch_page",
        "notes___save",
        "",
        None,
        "browser_screenshot_evil",
        # Another server can call its tool `browser_screenshot` too.
        "my-server___browser_screenshot",
        "browser_screenshot",
        "x___builtin-tools___browser_screenshot",
    ],
)
def test_a_key_in_another_tools_result_is_not_read(name):
    # Any tool can return JSON with an `s3_key` in it. Only the screenshot tool's
    # result may name an object in the screenshot bucket.
    messages = _messages()
    messages[1]["tool_calls"][0]["name"] = name
    assert find_screenshot_key(messages, TOOL_CALL_ID) is None


def test_an_unknown_tool_call_id_yields_no_key():
    assert find_screenshot_key(_messages(), "tooluse_nope") is None


# --- service ------------------------------------------------------------------


class StubS3:
    def __init__(self, objects):
        self.objects = objects
        self.gets = []

    def get_object(self, Bucket, Key):
        self.gets.append((Bucket, Key))
        if Key not in self.objects:
            raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        return {"Body": _Body(self.objects[Key])}


class _Body:
    def __init__(self, data):
        self.data = data

    def read(self):
        return self.data


def _service(objects=None, bucket="shots-bucket"):
    service = BrowserScreenshotService(bucket=bucket, region="us-east-1")
    service._s3 = StubS3(objects if objects is not None else {KEY: PNG})
    return service


def test_the_service_reads_the_object_the_stored_key_names():
    service = _service()

    assert service.fetch(_messages(), TOOL_CALL_ID, THREAD_ID) == PNG
    assert service.s3.gets == [("shots-bucket", KEY)]


def test_an_unconfigured_bucket_raises_rather_than_guessing():
    service = BrowserScreenshotService(bucket="", region="us-east-1")

    with pytest.raises(ScreenshotsNotConfigured):
        service.fetch(_messages(), TOOL_CALL_ID, THREAD_ID)


def test_a_vanished_object_is_not_found_rather_than_a_crash():
    """Lifecycle rules reach these objects, so a gone screenshot is ordinary."""
    service = _service(objects={})

    with pytest.raises(ScreenshotNotFound):
        service.fetch(_messages(), TOOL_CALL_ID, THREAD_ID)


def test_another_session_does_not_trigger_an_s3_read():
    service = _service()
    with pytest.raises(ScreenshotNotFound):
        service.fetch(_messages(), TOOL_CALL_ID, "another-session")
    assert not service.s3.gets


def test_a_legacy_capture_requires_the_conversations_scope():
    key = f"screenshots/bap-runtime-{THREAD_ID[:24]}-{SCOPE[:8]}/1786684605893.png"
    service = _service({key: PNG})
    assert service.fetch(_messages(result={"s3_key": key}), TOOL_CALL_ID, THREAD_ID) == PNG
    with pytest.raises(ScreenshotNotFound):
        service.fetch(_messages(result={"s3_key": "screenshots/bap-runtime/1786684605893.png"}), TOOL_CALL_ID, THREAD_ID)


class StubBuckets:
    """An S3 where each bucket holds its own objects."""

    def __init__(self, buckets):
        self.buckets = buckets
        self.gets = []

    def get_object(self, Bucket, Key):
        self.gets.append((Bucket, Key))
        if Key not in self.buckets.get(Bucket, {}):
            raise ClientError({"Error": {"Code": "AccessDenied"}}, "GetObject")
        return {"Body": _Body(self.buckets[Bucket][Key])}


def test_a_screenshot_in_a_second_gateways_bucket_is_found():
    """A stack can run more than one built-in-tools gateway, each with a bucket.

    The Tokyo stack does (one gateway for harnesses, one for the runtime), and the
    server knew only the first: a runtime screenshot rendered from its presigned
    URL for an hour and was a 404 ever after. The setting takes a comma-separated
    list and the key is looked for in each.
    """
    service = BrowserScreenshotService(bucket="harness-shots, runtime-shots", region="us-east-1")
    service._s3 = StubBuckets({"harness-shots": {}, "runtime-shots": {KEY: PNG}})

    assert service.fetch(_messages(), TOOL_CALL_ID, THREAD_ID) == PNG
    assert service.s3.gets == [("harness-shots", KEY), ("runtime-shots", KEY)]


def test_a_screenshot_in_no_configured_bucket_is_not_found():
    service = BrowserScreenshotService(bucket="harness-shots,runtime-shots", region="us-east-1")
    service._s3 = StubBuckets({})

    with pytest.raises(ScreenshotNotFound):
        service.fetch(_messages(), TOOL_CALL_ID, THREAD_ID)


# --- route --------------------------------------------------------------------


class StubThreadService:
    def require_owned(self, thread_id, sub, is_admin=False):
        from services.thread_service import ThreadForbidden, ThreadNotFound

        if thread_id != THREAD_ID:
            raise ThreadNotFound(f"Thread {thread_id} not found")
        if sub != OWNER.sub and not is_admin:
            raise ThreadForbidden("Not your thread")
        return Thread(
            thread_id=THREAD_ID,
            created_at="2026-08-01T00:00:00",
            updated_at="2026-08-01T00:00:00",
            values={"messages": _messages()},
            metadata={},
            owner_sub=OWNER.sub,
        )


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setattr(thread_routes, "thread_service", StubThreadService())
    monkeypatch.setattr(thread_routes, "browser_screenshot_service", _service())

    application = FastAPI()
    application.include_router(thread_routes.router)
    return application


def _get(app, user, tool_call_id=TOOL_CALL_ID, thread_id=THREAD_ID):
    app.dependency_overrides[auth.current_user] = lambda: user
    client = TestClient(app, raise_server_exceptions=False)
    return client.get(f"/threads/{thread_id}/browser-screenshots/{tool_call_id}")


def test_the_owner_gets_the_png_inline(app):
    response = _get(app, OWNER)

    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "image/png"
    assert response.content == PNG
    # Inline in a chat bubble, never a download: a filename of
    # "1786684605893.png" helps nobody.
    assert "content-disposition" not in response.headers


def test_another_user_is_403(app):
    assert _get(app, OTHER).status_code == 403


def test_a_storage_outage_is_retryable(app, monkeypatch):
    def unavailable(**kwargs):
        raise ClientError({"Error": {"Code": "SlowDown"}}, "GetObject")

    monkeypatch.setattr(thread_routes.browser_screenshot_service.s3, "get_object", unavailable)
    assert _get(app, OWNER).status_code == 503


def test_a_tool_call_with_no_screenshot_is_404(app):
    assert _get(app, OWNER, tool_call_id="tooluse_nope").status_code == 404


def test_an_unconfigured_server_is_503(app, monkeypatch):
    monkeypatch.setattr(
        thread_routes,
        "browser_screenshot_service",
        BrowserScreenshotService(bucket="", region="us-east-1"),
    )

    assert _get(app, OWNER).status_code == 503
