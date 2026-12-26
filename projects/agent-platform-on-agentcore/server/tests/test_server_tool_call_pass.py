"""A tool call the server makes itself still names a person.

An MCP app button and the admin tool tester call a gateway signed as this
server. The gate there wants a pass like for any other call, so the server
writes a one-call pass for whoever clicked, sends its session and key as
headers, and removes it afterwards.
"""
import asyncio
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from core.auth import AuthUser  # noqa: E402
from mcp_core import app_session  # noqa: E402
from services.mcp_apps_service import McpAppsRelay  # noqa: E402
from services.turn_pass_service import PassUnavailable, TurnPassService  # noqa: E402
from test_turn_pass_service import FakePassRepository, Knowledge, Teams  # noqa: E402

USER = AuthUser(sub="u1", username="u1", groups=["team:dx"])
GATEWAY_URL = "https://gw-main.gateway.bedrock-agentcore.ap-northeast-1.amazonaws.com/mcp"
OTHER_URL = "https://mcp.example.com/mcp"
SERVER_ROLE = "arn:aws:iam::1:role/bap-server-task"


def service(repo=None, mode="enforce", knowledge=None):
    return TurnPassService(repository=repo if repo is not None else FakePassRepository(), mode=mode,
                           teams=Teams(), knowledge=knowledge, platform_gateway_ids=["gw-main"],
                           revocations=None, server_role=SERVER_ROLE, clock=lambda: 1_000)


def passes(repo):
    return [row for (pk, _), row in repo.rows.items() if pk.startswith("PASS#")]


def test_a_server_call_carries_a_pass_for_the_person_who_clicked():
    repo = FakePassRepository()
    with service(repo).server_call(USER, "gw-kb1") as headers:
        (row,) = passes(repo)
        assert row["sub"] == "u1" and row["principal_role"] == "bap-server-task"
        assert row["agent"] == {"kind": "server", "id": "server", "record_id": ""}
        assert row["gateways"] == ["gw-kb1"]
        session = headers["X-Agent-Session-Scope"]
        assert session.startswith("srv-") and row["pk"] == f"PASS#{session}"
        import hashlib
        assert row["key_hash"] == hashlib.sha256(headers["X-Platform-Pass"].encode()).hexdigest()
    assert repo.rows == {}  # the pass is gone and no key was kept for a one-call session


def test_the_pass_is_removed_when_the_call_fails():
    repo = FakePassRepository()
    with pytest.raises(RuntimeError):
        with service(repo).server_call(USER, "gw-main"):
            raise RuntimeError("tool failed")
    assert repo.rows == {}


def test_a_knowledge_gateway_the_person_cannot_read_is_not_in_the_server_pass():
    repo = FakePassRepository()
    knowledge = Knowledge(every={"gw-kb2"}, readable=set())
    with service(repo, knowledge=knowledge).server_call(USER, "gw-kb2"):
        assert passes(repo)[0]["gateways"] == []


def test_without_the_feature_the_call_has_no_extra_headers():
    repo = FakePassRepository()
    with service(repo, mode="off").server_call(USER, "gw-main") as headers:
        assert headers == {} and repo.rows == {}


def test_a_pass_that_cannot_be_written_stops_the_call_only_under_enforce():
    repo = FakePassRepository()
    repo.fail.add("put")
    with service(repo, mode="log_only").server_call(USER, "gw-main") as headers:
        assert headers == {}
    with pytest.raises(PassUnavailable):
        with service(repo, mode="enforce").server_call(USER, "gw-main"):
            pass


# --- the relay ------------------------------------------------------------------

class Relay(McpAppsRelay):
    def __init__(self, url, passes_service):
        super().__init__(registry=object())
        self.url, self.turn_pass_service, self.opened = url, passes_service, []

    def resolve_endpoint(self, record_id):
        return self.url

    def _session_call_tool(self, url, tool_name, arguments, headers=None):
        self.opened.append(headers)
        return {"ok": True}


def test_the_relay_sends_the_pass_headers_to_a_gateway():
    repo = FakePassRepository()
    relay = Relay(GATEWAY_URL, service(repo))
    relay.call_tool("r1", "t___echo", {}, user=USER)
    (headers,) = relay.opened
    assert set(headers) == {"X-Agent-Session-Scope", "X-Platform-Pass"}
    assert repo.rows == {}


def test_the_relay_sends_nothing_extra_to_an_endpoint_that_is_not_a_gateway():
    repo = FakePassRepository()
    relay = Relay(OTHER_URL, service(repo))
    relay.call_tool("r1", "echo", {}, user=USER)
    assert relay.opened == [None] and repo.rows == {}


def test_the_relay_requires_a_person_in_enforce_mode():
    relay = Relay(GATEWAY_URL, service())
    with pytest.raises(PassUnavailable):
        relay.call_tool("r1", "t___echo", {})
    relay.turn_pass_service = None
    relay.call_tool("r1", "t___echo", {}, user=USER)
    assert relay.opened == [None]


# --- the session ----------------------------------------------------------------

def test_the_session_sends_the_extra_headers_with_every_request():
    seen = {}

    class Client:
        def __init__(self, url, **kwargs):
            seen.update(url=url, **kwargs)

        async def __aenter__(self):
            raise RuntimeError("stop after connect")

        async def __aexit__(self, *exc):
            return False

    async def scenario(headers):
        with pytest.raises(RuntimeError):
            async with app_session._async_session(OTHER_URL, Client, None, headers=headers):
                pass

    asyncio.run(scenario({"X-Platform-Pass": "K"}))
    assert seen["headers"] == {"X-Platform-Pass": "K"}
    seen.clear()
    asyncio.run(scenario(None))
    assert "headers" not in seen
