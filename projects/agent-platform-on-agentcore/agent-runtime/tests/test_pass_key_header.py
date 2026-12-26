"""The runtime presents the session's pass key to the gateway.

The platform server writes a pass for the person in the chat and sends the
session's pass key in the payload; the gate on the gateway refuses a tool call
that does not carry it (infra/modules/identity_gate). Like the session scope,
the key rides as a header on every MCP request of the connection.
"""
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest

GW = "https://abc.gateway.bedrock-agentcore.us-east-1.amazonaws.com"


def _client_kwargs(monkeypatch, endpoint=GW, **kwargs):
    """What load_tools_from_mcp hands streamablehttp_client."""
    import auth.access_token as at
    from strands.tools.mcp import MCPClient

    captured = {}

    def stop_after_init(self, client_factory):
        captured["factory"] = client_factory
        raise RuntimeError("stop after init")

    monkeypatch.setattr(MCPClient, "__init__", stop_after_init)
    monkeypatch.setattr(at, "sigv4_httpx_client_factory", lambda endpoint: None)
    with pytest.raises(RuntimeError):
        at.load_tools_from_mcp(f"{endpoint}/mcp", **kwargs)
    seen = {}
    monkeypatch.setattr(at, "streamablehttp_client", lambda **kw: seen.update(kw))
    captured["factory"]()
    return seen


def test_the_pass_key_rides_on_every_gateway_request(monkeypatch):
    seen = _client_kwargs(monkeypatch, session_scope="S1", pass_key="K")
    assert seen["headers"] == {"X-Agent-Session-Scope": "S1", "X-Platform-Pass": "K"}


def test_no_pass_key_sends_no_pass_header(monkeypatch):
    assert _client_kwargs(monkeypatch, session_scope="S1")["headers"] == {"X-Agent-Session-Scope": "S1"}
    assert "headers" not in _client_kwargs(monkeypatch)


def _manager():
    from core.agent_manager import AgentManager

    manager = AgentManager(SimpleNamespace(agent_module="default"), SimpleNamespace(pass_key=None))
    builds = []

    def initialize(**kwargs):
        builds.append(kwargs.get("pass_key"))
        manager.runner = object()
        manager.session_scope = kwargs.get("session_scope")
        manager.actor_id = kwargs.get("actor_id")
        manager.model_id = kwargs.get("model_id")
        manager.pass_key = kwargs.get("pass_key")
        return True

    manager.initialize = initialize
    return manager, builds


def test_a_changed_pass_key_rebuilds_the_runner():
    manager, builds = _manager()
    manager.ensure_initialized(session_scope="S1", pass_key="A")
    manager.ensure_initialized(session_scope="S1", pass_key="B")
    assert builds == ["A", "B"]


def test_the_same_pass_key_keeps_the_runner():
    manager, builds = _manager()
    manager.ensure_initialized(session_scope="S1", pass_key="A")
    manager.ensure_initialized(session_scope="S1", pass_key="A")
    assert builds == ["A"]


def test_the_manager_hands_the_key_to_the_tool_loader(monkeypatch):
    """Builders call `mcp_manager.load_tools(session_scope=...)`; the key reaches
    the connection without every builder having to pass it along."""
    import core.mcp_manager as mm

    seen = {}

    def fake_load(endpoint, session_scope=None, pass_key=None):
        seen.update(scope=session_scope, key=pass_key)
        return [], None

    monkeypatch.setattr(mm.access_token, "load_tools_from_mcp", fake_load)
    manager = mm.MCPServerManager(SimpleNamespace(mcp_server_url=GW))
    manager.pass_key = "K"
    manager.load_tools(session_scope="S1")
    assert seen == {"scope": "S1", "key": "K"}


def test_the_pass_key_is_never_logged(monkeypatch, caplog):
    import core.mcp_manager as mm

    caplog.set_level(logging.DEBUG)
    manager, _ = _manager()
    manager.ensure_initialized(session_scope="S1", pass_key="SECRET-A")
    manager.ensure_initialized(session_scope="S1", pass_key="SECRET-B")

    def failing_load(endpoint, session_scope=None, pass_key=None):
        raise RuntimeError("gateway down")

    monkeypatch.setattr(mm.access_token, "load_tools_from_mcp", failing_load)
    monkeypatch.setenv("MCP_TOOLS_ATTEMPTS", "1")
    mcp = mm.MCPServerManager(SimpleNamespace(mcp_server_url=GW))
    mcp.pass_key = "SECRET-B"
    mcp.load_tools(session_scope="S1")
    assert "SECRET" not in caplog.text and "reinitializing" in caplog.text


def test_the_entrypoint_takes_the_key_from_the_payload_and_does_not_log_the_payload():
    source = (Path(__file__).resolve().parents[1] / "main.py").read_text(encoding="utf-8")
    assert 'pass_key=payload.get("pass_key")' in source
    assert "{payload}" not in source and "payload)" not in source.replace('payload.get("ping")', "")


@pytest.mark.parametrize("endpoint", ["https://mcp.example.test", f"http://{GW[8:]}",
                                      f"https://example.test/{GW[8:]}", f"{GW}.example.test"])
def test_only_a_gateway_receives_a_platform_pass(monkeypatch, endpoint):
    from auth.sigv4 import gateway_region

    assert gateway_region(endpoint) is None
    assert "X-Platform-Pass" not in _client_kwargs(monkeypatch, endpoint=endpoint, session_scope="S1",
                                                  pass_key="test")["headers"]
