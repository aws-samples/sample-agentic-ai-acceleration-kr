"""InvokeHarness source evidence and the registry record must agree."""
from types import SimpleNamespace

from agents.harness_event_adapter import HarnessEventAdapter
from services.mcp_apps_service import McpAppsRelay
from test_mcp_app_record_resolution import APP_URI, SOURCE, StubRegistry, StubTool


def tool(name, url):
    return {"type": "remote_mcp", "name": name, "config": {"remoteMcp": {"url": url}}}


def test_harness_names_its_own_attachment():
    adapter = HarnessEventAdapter(app_tools=[tool("left", SOURCE), tool("right", "https://other.example")])
    invoke = {"name": "draw", "toolUseId": "c", "type": "mcp_tool_use", "serverName": "left"}
    events = adapter.adapt({"contentBlockStart": {"start": {"toolUse": invoke}}})
    use = events[-1]["event"]["contentBlockStart"]["start"]["toolUse"]
    assert use["mcpSource"]["endpoint"] == SOURCE
    del invoke["serverName"]
    assert adapter._mcp_source(invoke) == {}
    assert adapter._mcp_source({**invoke, "serverName": "missing"}) == {}


def test_qualified_name_only_resolves_within_the_executing_endpoint(monkeypatch):
    relay = McpAppsRelay(StubRegistry({"actual": SOURCE, "other": "https://other.example"}))
    monkeypatch.setattr(relay, "_session_list_tools", lambda _: [StubTool("draw", APP_URI), StubTool("plain")])
    assert relay.app_for_source(SOURCE, "actual_draw", server_name="actual")["recordId"] == "actual"
    assert relay.app_for_source(SOURCE, "other_draw", server_name="actual") is None
    assert relay.app_for_source(SOURCE, "plain", server_name="actual") is None


def test_gateway_source_selects_only_its_configured_target(monkeypatch):
    import services.mcp_apps_service as module
    gateway = "https://gateway-1.gateway.bedrock-agentcore.us-east-1.amazonaws.com/mcp"
    registry = StubRegistry({"actual": SOURCE, "other": "https://other.example", "gateway": gateway})
    relay = McpAppsRelay(registry)
    monkeypatch.setattr(relay, "_session_list_tools", lambda _: [StubTool("draw", APP_URI)])
    monkeypatch.setattr(module, "HarnessService", lambda region: SimpleNamespace(
        gateway_target_endpoints=lambda gateway, only_target: {"right": SOURCE} if gateway == "gateway-1" else {}))
    binding = relay.app_for_source(gateway, "right___draw")
    assert binding["recordId"] == "actual" and binding["executionRecordId"] == "gateway"
    assert binding["gatewayTarget"] == "right" and binding["serverToolName"] == "draw"
    assert binding["executionRevision"] == module.app_record_revision(registry.records["gateway"])
    registry.records.pop("gateway")
    assert relay.app_for_source(gateway, "right___draw") is None
    assert relay.app_for_source(gateway, "left___draw") is None
    assert relay.app_for_source(gateway, "draw") is None


def test_generic_harness_tool_uses_only_unique_pinned_direct_catalogs(monkeypatch):
    peer = "https://peer.example/mcp"
    tools = [tool("drawio", SOURCE), tool("sketch", peer)]
    use = {"name": "drawio_create_diagram", "type": "tool_use", "toolUseId": "call"}
    source = HarnessEventAdapter(app_tools=tools)._mcp_source(use)["mcpSource"]
    assert source == {"server": "drawio", "endpoint": SOURCE, "peerEndpoints": [peer]}
    catalog = {SOURCE: [StubTool("create_diagram", APP_URI)], peer: [StubTool("create_view")]}
    relay = McpAppsRelay(StubRegistry({"diagram": SOURCE, "peer": peer}))
    monkeypatch.setattr(relay, "_session_list_tools", catalog.__getitem__)

    def resolve():
        relay._catalogs.clear()
        return relay.app_for_source(source["endpoint"], use["name"], server_name=source["server"],
                                    pinned_peers=source["peerEndpoints"])

    assert resolve()["recordId"] == "diagram"
    catalog[peer].append(StubTool(use["name"]))
    assert resolve() is None
    catalog[peer] = []
    assert resolve() is None
    for third in [tool("drawio_create", peer + "/other"), {"name": "custom", "type": "inline_function"}]:
        assert HarnessEventAdapter(app_tools=[*tools, third])._mcp_source(use) == {}


def test_generic_direct_app_with_managed_code_interpreter_still_requires_unambiguous_provenance(monkeypatch):
    managed = {"type": "agentcore_code_interpreter", "name": "agentcore_code_interpreter"}
    peer = "https://second.example/mcp"
    use = {"name": "drawio_draw", "type": "tool_use"}
    direct = tool("drawio", SOURCE)
    adapter = HarnessEventAdapter(app_tools=[direct, tool("peer", peer), managed])
    source = adapter._mcp_source(use)["mcpSource"]
    assert source == {"server": "drawio", "endpoint": SOURCE, "peerEndpoints": [peer]}
    relay = McpAppsRelay(StubRegistry({"drawio": SOURCE, "peer": peer}))
    catalog = {SOURCE: [StubTool("draw", APP_URI)], peer: [StubTool("other")]}
    monkeypatch.setattr(relay, "_session_list_tools", catalog.__getitem__)

    def resolve():
        return relay.app_for_source(SOURCE, use["name"], server_name="drawio", pinned_peers=[peer])

    assert resolve()["resourceUri"] == APP_URI
    relay._catalogs.clear()
    catalog[peer] = [StubTool("drawio_draw", APP_URI)]
    assert resolve() is None
    for other in [{**managed, "name": "drawio"}, {**managed, "config": {"unknown": {}}},
                  {"type": "agentcore_browser", "name": "browser"}]:
        assert HarnessEventAdapter(app_tools=[direct, other])._mcp_source(use) == {}

    for alias, name in [("code", "code_interpreter"), ("code", "code_interpreter_run"),
                        ("agentcore", "agentcore_code_interpreter")]:
        adapter = HarnessEventAdapter(app_tools=[tool(alias, SOURCE), managed])
        assert adapter._mcp_source({**use, "name": name}) == {}
