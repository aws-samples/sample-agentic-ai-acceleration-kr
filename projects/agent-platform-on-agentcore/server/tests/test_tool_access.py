"""The per-tool decision behind the turn pass (services/tool_access.py): team
lists, recorded reasons for write tools, personal grants and the role ceiling."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.auth import AuthUser  # noqa: E402
from models.team import TeamConfig, ToolReason  # noqa: E402
from services.tool_access import AccessInputs, decide, role_may  # noqa: E402

DX_USER = AuthUser(sub="u1", username="u1", groups=["team:dx"])
DX_HR_USER = AuthUser(sub="u3", username="u3", groups=["team:dx", "team:hr"])
NOBODY = AuthUser(sub="u2", username="u2", groups=[])
ADMIN = AuthUser(sub="u9", username="root", groups=["admin"])
PLATFORM = "bap-agent-runtime"


def team(name, tools, reasons=(), role="", status="ready"):
    return TeamConfig(
        name=name, allowed_tools=list(tools), status=status,
        execution_role_arn=role,
        tool_reasons={t: ToolReason(reason="needed for the weekly close", by="admin", at="2026-12-19") for t in reasons},
    )


def inputs(teams=(), write=(), team_only=(), shared=(), conditioned=None, personal=None,
           policy_engine=False, platform_roles=(PLATFORM,), registry_target=""):
    return AccessInputs(
        teams=list(teams), write_tools=set(write), team_only_tools=set(team_only), shared=set(shared),
        conditioned=dict(conditioned or {}), personal=dict(personal or {}), policy_engine=policy_engine,
        platform_roles=set(platform_roles), registry_target=registry_target,
    )


# --- the order, one rule at a time ----------------------------------------------

def test_1_an_admin_may_call_anything():
    d = decide(ADMIN, PLATFORM, ["t___w"], inputs(write={"t___w"}, conditioned={"t___w": []}))
    assert d["t___w"].allowed is True and d["t___w"].basis == "admin"


def test_2_a_conditioned_tool_follows_its_own_team_list():
    i = inputs(teams=[team("hr", []), team("dx", ["t___cap"])], conditioned={"t___cap": ["hr"]}, shared={"t___cap"})
    hr = AuthUser(sub="h", username="h", groups=["team:hr"])
    assert decide(hr, PLATFORM, ["t___cap"], i)["t___cap"].basis == "conditioned"
    assert decide(hr, PLATFORM, ["t___cap"], i)["t___cap"].allowed is True
    assert decide(hr, PLATFORM, ["t___cap"], i)["t___cap"].team == "hr"
    # Listed by dx and shared: neither counts for a conditioned tool.
    d = decide(DX_USER, PLATFORM, ["t___cap"], i)["t___cap"]
    assert d.allowed is False and d.reason == "team"


def test_2_a_conditioned_decision_names_the_first_matching_team_by_name():
    i = inputs(teams=[team("hr", []), team("fin", []), team("ops", [])], conditioned={"t___cap": ["ops", "fin"]})
    both = AuthUser(sub="b", username="b", groups=["team:hr", "team:ops", "team:fin"])
    assert decide(both, PLATFORM, ["t___cap"], i)["t___cap"].team == "fin"


def test_2_a_conditioned_tool_needs_a_ready_team():
    i = inputs(teams=[team("hr", [], status="provisioning")], conditioned={"t___cap": ["hr"]})
    hr = AuthUser(sub="h", username="h", groups=["team:hr"])
    assert decide(hr, PLATFORM, ["t___cap"], i)["t___cap"].allowed is False


def test_3_a_shared_tool_is_open_to_everyone_even_when_it_is_a_write_tool():
    d = decide(NOBODY, PLATFORM, ["t___s"], inputs(shared={"t___s"}, write={"t___s"}))["t___s"]
    assert d.allowed is True and d.basis == "shared" and d.write is True


def test_4_a_team_tool_is_open_to_its_members_and_names_the_team():
    d = decide(DX_USER, PLATFORM, ["t___a"], inputs(teams=[team("dx", ["t___a"])]))["t___a"]
    assert (d.allowed, d.basis, d.team, d.write) == (True, "team", "dx", False)


def test_4_a_reasoned_write_tool_is_open_to_its_team_members():
    i = inputs(teams=[team("dx", ["t___w"], reasons=["t___w"])], write={"t___w"})
    d = decide(DX_USER, PLATFORM, ["t___w"], i)["t___w"]
    assert (d.allowed, d.basis, d.team, d.write) == (True, "team", "dx", True)


def test_4_a_team_that_is_not_ready_gives_nothing():
    d = decide(DX_USER, PLATFORM, ["t___a"], inputs(teams=[team("dx", ["t___a"], status="error")]))["t___a"]
    assert d.allowed is False and d.reason == "team"


def test_4_team_basis_is_not_narrowed_by_the_role_ceiling():
    # A team role whose own list lacks the tool still gets it through the person's team.
    i = inputs(teams=[team("dx", ["t___a"]), team("ops", [], role="arn:aws:iam::1:role/bap/teams/bap-harness-ops")],
               policy_engine=True)
    assert decide(DX_USER, "bap-harness-ops", ["t___a"], i)["t___a"].allowed is True


def test_5_a_personal_grant_opens_a_tool_and_carries_its_expiry():
    d = decide(NOBODY, PLATFORM, ["t___w"], inputs(write={"t___w"}, personal={"t___w": 5000}))["t___w"]
    assert (d.allowed, d.basis, d.expires_at, d.write) == (True, "personal", 5000, True)


def test_6_a_write_tool_without_any_basis_needs_a_grant_and_a_read_tool_is_a_team_matter():
    i = inputs(teams=[team("hr", ["t___r", "t___w"], reasons=["t___w"])], write={"t___w"})
    d = decide(NOBODY, PLATFORM, ["t___r", "t___w"], i)
    assert (d["t___w"].allowed, d["t___w"].reason, d["t___w"].write) == (False, "grant_required", True)
    assert (d["t___r"].allowed, d["t___r"].reason, d["t___r"].write) == (False, "team", False)


# --- the cases the review asks about ------------------------------------------

def test_write_tool_in_team_list_without_reason_needs_a_grant():
    d = decide(DX_USER, "bap-agent-runtime", ["t___w"], inputs(teams=[team("dx", ["t___w"])], write={"t___w"}))
    assert d["t___w"].allowed is False and d["t___w"].reason == "grant_required"


def test_one_reasoned_team_is_enough_for_a_person_in_two_teams():
    i = inputs(teams=[team("dx", ["t___w"]), team("hr", ["t___w"], reasons=["t___w"])], write={"t___w"})
    d = decide(DX_HR_USER, PLATFORM, ["t___w"], i)["t___w"]
    assert (d.allowed, d.basis, d.team) == (True, "team", "hr")


def test_personal_grant_opens_a_tool_no_team_lists_on_a_platform_agent():
    i = inputs(write={"t___w"}, personal={"t___w": 9999}, policy_engine=True, platform_roles={PLATFORM})
    d = decide(NOBODY, PLATFORM, ["t___w"], i)["t___w"]
    assert d.allowed is True and d.basis == "personal"


def test_personal_grant_does_not_cross_team_only_on_a_platform_agent():
    i = inputs(team_only={"t___salary"}, personal={"t___salary": 9999}, policy_engine=True,
               platform_roles={"bap-agent-runtime"})
    assert decide(NOBODY, "bap-agent-runtime", ["t___salary"], i)["t___salary"].allowed is False


def test_personal_grant_does_not_open_a_registry_tool_on_a_platform_agent():
    i = inputs(personal={"registry___search": 9999, "t___x": 9999}, policy_engine=True,
               platform_roles={PLATFORM}, registry_target="registry")
    d = decide(NOBODY, PLATFORM, ["registry___search", "t___x"], i)
    assert d["registry___search"].allowed is False and d["t___x"].allowed is True


def test_personal_grant_on_a_team_role_agent_stays_inside_that_team_policy():
    role = "arn:aws:iam::1:role/bap/teams/bap-harness-dx"
    i = inputs(teams=[team("dx", ["t___a", "*"], role=role), team("hr", ["t___b", "t___w"])],
               write={"t___w"}, shared={"t___s"},
               personal={"t___b": 9999, "t___w": 9999, "t___c": 9999}, policy_engine=True)
    d = decide(NOBODY, "bap-harness-dx", ["t___b", "t___w", "t___c"], i)
    assert d["t___b"].allowed is False and d["t___b"].reason == "team"
    assert d["t___w"].allowed is False and d["t___w"].reason == "grant_required"
    assert d["t___c"].allowed is False
    assert role_may(i, "bap-harness-dx", "t___a") and role_may(i, "bap-harness-dx", "t___s")
    assert not role_may(i, "bap-harness-dx", "*")
    # Inside the team role's own list, the personal grant does open the tool.
    i.personal["t___a"] = 9999
    assert decide(NOBODY, "bap-harness-dx", ["t___a"], i)["t___a"].basis == "personal"


def test_without_a_policy_engine_every_role_may():
    i = inputs(team_only={"t___salary"}, registry_target="registry", personal={"t___salary": 9999})
    assert role_may(i, "anything-at-all", "t___salary") and role_may(i, PLATFORM, "registry___x")
    assert decide(NOBODY, "anything-at-all", ["t___salary"], i)["t___salary"].allowed is True


def test_unknown_role_gets_no_personal_widening():
    i = inputs(write={"t___w"}, personal={"t___w": 9999, "t___r": 9999}, policy_engine=True)
    d = decide(NOBODY, "someone-elses-role", ["t___w", "t___r"], i)
    assert d["t___w"].allowed is False and d["t___w"].reason == "grant_required"
    assert d["t___r"].allowed is False and d["t___r"].reason == "team"
    assert role_may(i, "", "t___r") is False


def test_conditioned_tool_ignores_a_personal_grant():
    i = inputs(teams=[team("hr", [])], conditioned={"t___cap": ["hr"]}, personal={"t___cap": 9999})
    d = decide(NOBODY, PLATFORM, ["t___cap"], i)["t___cap"]
    assert d.allowed is False and d.reason == "team"


def test_every_requested_tool_gets_a_decision():
    assert set(decide(NOBODY, PLATFORM, ["a", "b", "a"], inputs())) == {"a", "b"}
