"""An app can receive call data only through a verified source binding."""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from models.common import StreamRequest  # noqa: E402
from models.registry import RegistryRecordDetail  # noqa: E402
from services.mcp_apps_service import McpAppsRelay  # noqa: E402
from services.streaming_service import StreamingService  # noqa: E402

APP_URI = "ui://platform-status/app.html"


class StubTool:
    def __init__(self, name, resource_uri=None):
        self.name = name
        self.meta = (
            {"ui": {"resourceUri": resource_uri, "visibility": ["model", "app"]}}
            if resource_uri
            else None
        )


class StubRegistry:
    def __init__(self, endpoints):
        self.records = {
            rid: RegistryRecordDetail(record_id=rid, name=rid, descriptor_type="MCP", status="APPROVED",
                                      version="1", descriptor_content={"server": {"url": url}})
            for rid, url in endpoints.items()
        }

    def list_records(self, descriptor_type=None, record_type=None):
        return [] if record_type else list(self.records.values())

    def get_record(self, rid):
        return self.records[rid]


SOURCE = "https://mcp.example/source"


def test_same_name_and_resource_on_another_endpoint_cannot_win(monkeypatch):
    registry = StubRegistry({"other": "https://other.example", "apps": SOURCE})
    relay = McpAppsRelay(registry)
    calls = []
    monkeypatch.setattr(relay, "_session_list_tools", lambda url: calls.append(url) or [StubTool("draw", APP_URI)])
    app = relay.app_for_source(SOURCE, "draw", resource_uri=APP_URI)
    assert app["recordId"] == "apps" and app["recordRevision"]
    assert relay.app_for_source(SOURCE, "draw", resource_uri="ui://another") is None
    assert relay.app_for_source("https://unregistered.example", "draw") is None
    assert calls == [SOURCE]
    # A cached hit cannot override ambiguity introduced by a new record.
    registry.records["other"].descriptor_content["server"]["url"] = SOURCE
    assert relay.app_for_source(SOURCE, "draw") is None


def test_discovery_retries_after_expiry_or_revision_change(monkeypatch):
    import services.mcp_apps_service as module

    clock = [1.]
    registry = StubRegistry({"apps": SOURCE})
    relay = McpAppsRelay(registry)
    attempts = []

    def list_tools(url):
        attempts.append(url)
        if len(attempts) < 3:
            raise TimeoutError()
        return [StubTool("draw", APP_URI)]

    monkeypatch.setattr(module.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(relay, "_session_list_tools", list_tools)
    assert relay.app_for_source(SOURCE, "draw") is None
    assert relay.app_for_source(SOURCE, "draw") is None
    assert len(attempts) == 1
    clock[0] += 11
    assert relay.app_for_source(SOURCE, "draw") is None
    assert len(attempts) == 2
    registry.records["apps"].version = "2"
    assert relay.app_for_source(SOURCE, "draw")["recordId"] == "apps"


# ── 스트림 보강 ──────────────────────────────────────────────────────────────

VALUES = {"messages": [{"id": "1", "type": "human", "content": "상태 보여줘"}]}


class StubThread:
    def __init__(self):
        self.values = dict(VALUES)
        self.updated_at = ""


class StubRepo:
    def update(self, thread_id, thread):
        return thread


class StubThreadService:
    def __init__(self):
        self.repository = StubRepo()

    def get_or_create_thread(
        self,
        thread_id,
        owner_sub="",
        initial_values=None,
        agent_record_id="",
        agent_name="", **_kwargs):
        return StubThread()

    def get_thread(self, thread_id):
        return StubThread()

    def update_thread_status(self, thread_id, status):
        pass


class ScriptedClient:
    def __init__(self, events):
        self.events = events

    async def execute_stream(self, thread_id, values, config=None, actor_id=None):
        for event in self.events:
            yield event


class StubResolver:
    def __init__(self, record_id):
        self._record_id = record_id
        self.calls = []

    def app_for_source(self, endpoint, name, *, resource_uri):
        self.calls.append((endpoint, name, resource_uri))
        if self._record_id:
            return {"recordId": self._record_id, "recordRevision": "v1", "serverToolName": name, "resourceUri": resource_uri}


def streamed_app_events(events, resolver):
    threads = StubThreadService()
    client = ScriptedClient(events)
    service = StreamingService(
        thread_service=threads, agentcore_client=client, mcp_apps_relay=resolver
    )
    service._get_agent_client = lambda config=None: client

    seen = []

    async def scenario():
        response = await service.stream_thread_execution(
            "t-1", StreamRequest(values=VALUES)
        )
        async for chunk in response.body_iterator:
            if "mcpApp" in chunk:
                seen.append(chunk)

    asyncio.run(scenario())
    return seen


def app_event(**overrides):
    payload = {
        "toolCallId": "tool-1",
        "sourceEndpoint": SOURCE,
        "toolName": "platform-status-app___get_platform_status",
        "resourceUri": APP_URI,
        "messageId": None,
    }
    payload.update(overrides)
    return {"event": {"mcpApp": payload}}


def test_stream_fills_in_the_serving_record_id():
    resolver = StubResolver("apps")

    seen = streamed_app_events([app_event()], resolver)

    assert len(seen) == 1
    assert '"recordId": "apps"' in seen[0]
    assert resolver.calls == [(SOURCE, "platform-status-app___get_platform_status", APP_URI)]
    assert '"recordRevision": "v1"' in seen[0] and "sourceEndpoint" not in seen[0]


def test_a_legacy_record_or_uri_alone_cannot_mount():
    resolver = StubResolver("apps")
    seen = streamed_app_events([app_event(sourceEndpoint=None, recordId="old", recordRevision="unverified")], resolver)
    assert len(seen) == 1
    assert "recordId" not in seen[0] and "recordRevision" not in seen[0]
    assert resolver.calls == []


def test_an_unresolvable_app_still_reaches_the_browser():
    """앱을 못 찾아도 이벤트를 삼키지 않는다.

    삼키면 UI에는 아무 일도 없었던 것처럼 보인다. 이벤트를 보내면 McpAppView가
    릴레이 오류를 카드에 표시하므로 사용자와 로그 양쪽에 원인이 남는다.
    """
    seen = streamed_app_events([app_event()], StubResolver(None))

    assert len(seen) == 1
    assert "mcpApp" in seen[0]


def test_a_failing_resolver_does_not_break_the_stream():
    """탐색은 네트워크를 탄다. 그것이 대화 전체를 죽이면 안 된다."""

    class Exploding:
        def app_for_source(self, *args, **kwargs):
            raise RuntimeError("registry down")

    seen = streamed_app_events([app_event()], Exploding())

    assert len(seen) == 1
