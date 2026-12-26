"""A team's model list narrows the global allow-list; it never widens it."""
import os
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import core.config as cfg  # noqa: E402
from core.auth import AuthUser  # noqa: E402
from models.harness import ComposeHarnessRequest  # noqa: E402
from models.team import TeamConfigUpdate  # noqa: E402
from services.agent_access import AgentTargetMismatch, bind_execution  # noqa: E402
from services.harness_service import HarnessService  # noqa: E402
from services.team_service import TeamService  # noqa: E402
from team_table_stub import Table, seed  # noqa: E402

SONNET, OPUS, HAIKU = "global.sonnet", "global.opus", "global.haiku"
DEFAULT = SimpleNamespace(agent_runtime_arn="arn:aws:bedrock-agentcore:us-east-1:1:runtime/default", qualifier="DEFAULT")
ROLES = {"finance": "arn:aws:iam::1:role/f", "hr": "arn:aws:iam::1:role/h"}


@pytest.fixture
def teams():
    t = TeamService(seed(Table(), ROLES))
    t.put("finance", TeamConfigUpdate(allowed_models=[SONNET]))
    return t


@pytest.fixture(autouse=True)
def global_models(monkeypatch):
    monkeypatch.setattr(cfg, "ALLOWED_MODELS", [SONNET, OPUS])


def member(*names):
    return AuthUser(username="m", groups=[f"team:{n}" for n in names])


def override(model, caller, teams):
    """A model override on the default runtime (no record), the shape every
    agent's override takes now that basic chat is a record like the others."""
    return bind_execution({"model_id": model}, registry_service=None,
                          default_client=DEFAULT, caller=caller, team_service=teams)


def test_team_member_is_limited_to_the_team_list(teams):
    assert override(SONNET, member("finance"), teams)[0]["model_id"] == SONNET
    with pytest.raises(AgentTargetMismatch):
        override(OPUS, member("finance"), teams)


def test_the_global_list_is_a_ceiling_for_everyone_and_team_lists_only_narrow_it(teams):
    with pytest.raises(AgentTargetMismatch):
        override(HAIKU, member("finance"), teams)      # not globally allowed
    with pytest.raises(AgentTargetMismatch):
        override(HAIKU, AuthUser(username="a", groups=["admin"]), teams)   # admins too
    assert override(OPUS, AuthUser(username="a", groups=["admin"]), teams)[0]["model_id"] == OPUS
    assert override(OPUS, member(), teams)[0]["model_id"] == OPUS
    assert override(OPUS, member("hr"), teams)[0]["model_id"] == OPUS   # hr has no list → no limit


def test_harness_model_outside_the_team_list_is_refused(teams):
    class Control:
        def create_harness(self, **params):
            self.params = params
            return {"harness": {"harnessId": "h", "arn": "arn:h", "harnessName": params["harnessName"], "status": "CREATING"}}
    svc = HarnessService(registry=object(), region="us-east-1", execution_role_arn="arn:aws:iam::1:role/x")
    svc._control = Control()
    svc._resolve_mcp_tools = lambda ids, read_record=None: []
    svc._resolve_skills = lambda record_ids, paths, read_record=None: []
    svc.teams = teams
    with pytest.raises(ValueError):
        svc.create_harness(ComposeHarnessRequest(name="fin", team="finance", model_id=OPUS))
    svc.create_harness(ComposeHarnessRequest(name="fin", team="finance", model_id=SONNET))
    assert svc._control.params["model"]["bedrockModelConfig"]["modelId"] == SONNET


def test_a_legacy_pin_outside_the_team_list_is_dropped_not_refused(teams, monkeypatch):
    # A retired basic-chat thread pinned to a model the caller's team no longer
    # allows must still move onto the default agent (with the agent's default
    # model); refusing would leave the thread stuck on `__basic_chat__` forever.
    from services import agent_access
    record = SimpleNamespace(status="APPROVED", record_id="rec-default", name="bap_default",
                             agent_runtime_arn=DEFAULT.agent_runtime_arn, harness_arn=None, qualifier="DEFAULT")
    monkeypatch.setattr(agent_access, "default_record", lambda registry_service: record)
    registry = SimpleNamespace(chattable_record=lambda rid: record)
    thread = SimpleNamespace(agent_record_id="__basic_chat__", agent_target=None, basic_chat_model_id=OPUS, metadata=None)
    config, _ = bind_execution({}, existing_thread=thread, registry_service=registry, default_client=DEFAULT,
                               caller=member("finance"), team_service=teams)
    assert config["registry_record_id"] == "rec-default"
    assert not config.get("model_id") and config["adopted_model_id"] is None
    # An explicit choice of that same model is still refused like any override.
    with pytest.raises(AgentTargetMismatch):
        bind_execution({"model_id": OPUS}, existing_thread=SimpleNamespace(agent_record_id="__basic_chat__", agent_target=None, basic_chat_model_id=SONNET, metadata=None),
                       registry_service=registry, default_client=DEFAULT, caller=member("finance"), team_service=teams)


# ── allowed_tools: patterns vs gateway names (final review C1) ─────────────
from models.team import cedar_actions, harness_allowed_tools, is_tool_pattern  # noqa: E402


def test_tool_pattern_is_at_prefixed_or_star():
    assert is_tool_pattern("@builtin") and is_tool_pattern("@bap-platform-tools/approve_expense")
    assert is_tool_pattern("*")
    assert not is_tool_pattern("bap-platform-tools___calculate")


def test_cedar_actions_keep_only_gateway_names():
    tools = ["@builtin", "bap-platform-tools___calculate", "*", "web___search"]
    assert cedar_actions(tools) == ["bap-platform-tools___calculate", "web___search"]
    assert cedar_actions(["@builtin"]) == []


def test_harness_allowed_tools_rewrites_gateway_names_and_keeps_order():
    tools = ["@builtin", "bap-platform-tools___calculate", "@*/bap-platform-tools___calculate", "*"]
    assert harness_allowed_tools(tools) == ["@builtin", "@*/bap-platform-tools___calculate", "*"]


def test_reasoned_tools_keeps_reads_and_reasoned_writes():
    from models.team import TeamConfig, ToolReason, reasoned_tools
    team = TeamConfig(name="dx", allowed_tools=["t___read", "t___w1", "t___w2", "@builtin"],
                      tool_reasons={"t___w1": ToolReason(reason="분기 정산 티켓 생성")})
    assert reasoned_tools(team, {"t___w1", "t___w2"}) == ["t___read", "t___w1"]
