"""Serves browser screenshots back into a reopened chat.

The `browser_screenshot` tool runs in the built-in-tools gateway Lambda, not here:
it writes the PNG to its own bucket and returns a presigned URL in the tool result
(infra/builtin_tools_gateway/lambda/handler.py). That URL is what makes the image
appear the moment the tool call lands, but it lasts an hour, so a thread reopened
the next day would show a broken image — the same expiry problem the chart events
already document in EventFormatter.chart.

The fix is the key. The Lambda returns it as `s3_key` alongside the URL, the
stored tool call keeps it, and this service reads the object back on request.

That widens the window rather than removing it: the screenshot bucket expires
objects under `screenshots/` after 7 days (infra/builtin_tools_gateway/deploy.py,
"expire-screenshots"), so the honest guarantee is one hour without this and seven
days with it. Older than that is a 404 by design — screenshots are breadcrumbs,
and keeping them forever would be a storage bill for a debugging aid. A thread
that needs its images to outlive the week wants an artifact, not a screenshot.

Nothing here takes a key from the caller. The route addresses a screenshot by
(thread_id, tool_call_id) and the key is looked up in that thread's own stored
messages. The route verifies ownership and checks the capture's S3 prefix against
that thread's runtime session. Legacy captures without a conversation scope can
still be opened through their original signed URL until it expires.
"""
import hashlib
import json
import logging
import re
from typing import Any, Dict, List, Optional

import boto3
from botocore.exceptions import BotoCoreError, ClientError

from core.config import AWS_REGION, BROWSER_SCREENSHOT_BUCKET, BROWSER_SCREENSHOT_TOOLS

logger = logging.getLogger(__name__)

# The prefix the gateway Lambda writes under. Enforced on read so a malformed or
# tampered tool result cannot address an unrelated object in the same bucket.
SCREENSHOT_PREFIX = "screenshots/"

# The tools whose result may name an object under that prefix, by full stored name.
SCREENSHOT_TOOLS = frozenset(
    name.strip() for name in BROWSER_SCREENSHOT_TOOLS.split(",") if name.strip()
)


class ScreenshotsNotConfigured(Exception):
    """Raised when no screenshot bucket is set on the server."""


class ScreenshotNotFound(Exception):
    """Raised when a thread holds no such screenshot, or its object has gone."""


class ScreenshotUnavailable(Exception):
    """The configured storage could not complete the read."""


def screenshot_key(result: Any) -> Optional[str]:
    """The S3 key a `browser_screenshot` tool result points at, if any.

    The result reaches the server as the JSON string the gateway returned — a
    single plain object, not double-encoded, and complete by the time it is
    stored (HarnessEventAdapter accumulates the fragments a long presigned URL is
    split across). It is parsed defensively all the same: every other tool's
    result arrives through the same field, so most calls here are expected to
    return None rather than to fail.
    """
    if isinstance(result, list):
        # The runtime path: a Strands agent's result is relayed as the content
        # blocks it stored (agent-runtime/agents/base.py), so the gateway's JSON
        # sits inside a `text` or `json` block rather than being the result.
        for block in result:
            if not isinstance(block, dict):
                continue
            inner = block.get("text") if isinstance(block.get("text"), str) else block.get("json")
            key = screenshot_key(inner) if inner is not None else None
            if key:
                return key
        return None
    if isinstance(result, str):
        try:
            result = json.loads(result)
        except (ValueError, TypeError):
            return None
    if not isinstance(result, dict):
        return None

    key = result.get("s3_key")
    if not isinstance(key, str) or not key.startswith(SCREENSHOT_PREFIX):
        return None
    # A traversal cannot escape an S3 prefix the way it can a filesystem path,
    # but the key is echoed into logs and errors, so refuse the odd shapes.
    if ".." in key:
        return None
    return key


def _is_screenshot_tool(name: Any) -> bool:
    """Whether a stored tool call is the built-in-tools gateway's screenshot tool.

    Every tool's result is stored in the same field, and any of them can return
    JSON with an `s3_key` in it — an MCP server someone registered, say, and it
    can call its tool `browser_screenshot` as well. Reading the key from those
    would let the thread's owner fetch whatever object the tool named, so the
    whole name is matched against BROWSER_SCREENSHOT_TOOLS: the gateway target
    the bridge Lambda is deployed under and the tool, exactly as the gateway
    joins them.
    """
    return isinstance(name, str) and name in SCREENSHOT_TOOLS


def find_screenshot_key(
    messages: List[Dict[str, Any]], tool_call_id: str
) -> Optional[str]:
    """Walk a thread's stored messages for one tool call's screenshot key.

    Newest first: a tool call id is unique in practice, but a thread reloaded and
    re-run could repeat one, and the recent screenshot is the one being asked for.
    """
    for message in reversed(messages or []):
        # Only what the agent produced. A user message is stored as the browser
        # sent it, so a `tool_calls` entry on one is the caller's own text and
        # must not be able to name an object in the screenshot bucket.
        if not isinstance(message, dict) or message.get("type") != "ai":
            continue
        for call in message.get("tool_calls") or []:
            if (
                isinstance(call, dict)
                and call.get("id") == tool_call_id
                and _is_screenshot_tool(call.get("name"))
            ):
                key = screenshot_key(call.get("result"))
                if key:
                    return key
    return None


def _belongs_to_session(key: str, session_id: str) -> bool:
    """Check the capture's gateway-assigned scope, including older UUID threads."""
    digest = hashlib.sha256(session_id.encode()).hexdigest()
    if re.fullmatch(rf"screenshots/by-session/{digest}/[0-9a-f]{{32}}\.png", key):
        return True
    # Older scoped captures embed the first 24 characters of the thread UUID
    # and the first 8 of its digest in the gateway label. An unscoped label
    # carries no conversation identity and is usable only via its signed URL.
    if not re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}", session_id):
        return False
    return bool(re.fullmatch(
        rf"screenshots/[A-Za-z0-9_-]+-{session_id[:24]}-{digest[:8]}/[0-9]+\.png", key
    ))


class BrowserScreenshotService:
    def __init__(self, bucket: Optional[str] = None, region: Optional[str] = None):
        self.bucket = bucket if bucket is not None else BROWSER_SCREENSHOT_BUCKET
        self.region = region or AWS_REGION
        self._s3 = None

    @property
    def s3(self):
        if self._s3 is None:
            self._s3 = boto3.client("s3", region_name=self.region)
        return self._s3

    @property
    def buckets(self) -> List[str]:
        """Every screenshot bucket, in the order they are tried.

        A comma-separated setting, because a stack can run more than one
        built-in-tools gateway (one for harnesses and one for the runtime, on the
        Tokyo stack) and each writes to its own bucket. The stored key does not
        say which, so each is asked in turn.
        """
        return [name.strip() for name in (self.bucket or "").split(",") if name.strip()]

    @property
    def enabled(self) -> bool:
        return bool(self.buckets)

    def fetch(self, messages: List[Dict[str, Any]], tool_call_id: str, session_id: str) -> bytes:
        """The PNG one tool call captured, read out of the screenshot bucket."""
        if not self.enabled:
            raise ScreenshotsNotConfigured(
                "Browser screenshot storage is not configured on the server. Set "
                "BROWSER_SCREENSHOT_BUCKET to the bucket the built-in-tools "
                "gateway writes to."
            )

        key = find_screenshot_key(messages, tool_call_id)
        if not key or not _belongs_to_session(key, session_id):
            raise ScreenshotNotFound(
                f"No browser screenshot stored for tool call {tool_call_id}"
            )

        unavailable = False
        for bucket in self.buckets:
            try:
                return self.s3.get_object(Bucket=bucket, Key=key)["Body"].read()
            except ClientError as exc:
                code = exc.response.get("Error", {}).get("Code")
                # The reader has GetObject only. S3 may return AccessDenied
                # for a missing key when the role has no ListBucket grant.
                if code in {"NoSuchKey", "NotFound", "404", "AccessDenied", "403"}:
                    continue
                logger.warning("Screenshot bucket %s returned %s", bucket, code)
            except BotoCoreError as exc:
                logger.warning("Screenshot read in %s failed (%s)", bucket, type(exc).__name__)
            unavailable = True

        if unavailable:
            raise ScreenshotUnavailable("스크린샷 저장소를 일시적으로 읽을 수 없습니다.")
        raise ScreenshotNotFound("Screenshot is no longer available")
