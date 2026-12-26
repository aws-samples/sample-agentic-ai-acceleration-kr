"""The pass the server writes for a running turn: who is in the chat and what
that person may reach (services/turn_pass_service.py). The gate Lambda reads it
for every Gateway tool call (infra/modules/identity_gate)."""
import hashlib
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.auth import AuthUser  # noqa: E402
from models.team import TeamConfig  # noqa: E402
from services.token_revocation import RevocationUnavailable  # noqa: E402
from services.turn_pass_service import (  # noqa: E402
    PASS_TTL_SECONDS,
    PassUnavailable,
    TurnPassService,
    role_name,
    team_only_tools,
)

DX_USER = AuthUser(sub="u1", username="u1", groups=["team:dx"], provider="cognito", token_issued_at=900)
NOBODY = AuthUser(sub="u2", username="u2", groups=[])
ADMIN = AuthUser(sub="u9", username="root", groups=["admin"])
SID = "session-1"
HARNESS = {"kind": "harness", "id": "h-1", "record_id": "r1"}


class FakePassRepository:
    def __init__(self):
        self.rows = {}
        self.fail = set()

    def _maybe_fail(self, op):
        if op in self.fail:
            raise RuntimeError(f"{op} failed")

    def get(self, pk, sk):
        self._maybe_fail("get")
        row = self.rows.get((pk, sk))
        return dict(row) if row else None

    def issue_if_idle(self, item):
        self._maybe_fail("put")
        key = (item["pk"], item["sk"])
        if key in self.rows and self.rows[key]["expires_at"] > item["issued_at"]:
            return False
        self.rows[key] = dict(item)
        return True

    def session_key(self, session_id, candidate, now, expires_at):
        pk = (f"KEY#{session_id}", "KEY")
        if pk not in self.rows or self.rows[pk]["expires_at"] <= now:
            self.rows[pk] = {"key": candidate}
        row = self.rows[pk]
        row["expires_at"] = expires_at
        return row["key"]

    def delete_if(self, pk, sk, attr, value):
        self._maybe_fail("delete_if")
        row = self.rows.get((pk, sk))
        if not row or row.get(attr) != value:
            return False
        del self.rows[(pk, sk)]
        return True

    def renew_if(self, session_id, turn_id, now, expires_at, gateways, denied_tools, tool_grants, grant_required):
        self._maybe_fail("renew_if")
        row = self.rows.get((f"PASS#{session_id}", "PASS"))
        if not row or row["turn_id"] != turn_id or row["expires_at"] <= now:
            return False
        row.update(expires_at=expires_at, gateways=gateways, denied_tools=denied_tools, tool_grants=tool_grants,
                   grant_required=grant_required)
        return True


class Teams:
    def __init__(self, *teams):
        self._teams = list(teams)

    def list_for_authorization(self):
        return list(self._teams)


class Knowledge:
    def __init__(self, every=(), readable=()):
        self.every, self.readable = set(every), set(readable)

    def gateway_access(self, user):
        return set(self.every), set(self.readable)


class Revocations:
    def __init__(self, revoked=False, error=None):
        self.is_revoked, self.error, self.asked = revoked, error, []

    def revoked(self, sub, issued_at, *, fail_closed=False):
        self.asked.append((sub, issued_at, fail_closed))
        if self.error:
            raise self.error
        return self.is_revoked


class Clock:
    def __init__(self):
        self.now = 1_000

    def __call__(self):
        return self.now


def team(name, tools):
    return TeamConfig(name=name, allowed_tools=tools)


def service(repo=None, mode="enforce", teams=(), knowledge=None, platform=("gw-main",), revocations=None, clock=None, **options):
    return TurnPassService(
        repository=repo if repo is not None else FakePassRepository(), mode=mode, teams=Teams(*teams),
        knowledge=knowledge, platform_gateway_ids=list(platform), revocations=revocations, clock=clock or Clock(), managed_gateway="gw-main", **options,
    )


def issue(svc, user=DX_USER, turn="t1", attached=(), role="arn:aws:iam::1:role/bap/teams/bap-harness-dx",
          agent=HARNESS):
    return svc.issue(session_id=SID, user=user, agent=agent, principal_role=role,
                     attached_gateway_ids=list(attached), thread_id="th", turn_id=turn)


TEAMS = (team("dx", ["t___a"]), team("hr", ["t___b"]))


def test_a_tool_a_team_listed_is_denied_to_people_outside_that_team():
    assert service(teams=TEAMS).rights(DX_USER, [])[1] == ["t___b"]


def test_an_admin_and_a_deployment_without_teams_deny_nothing():
    assert service(teams=TEAMS).rights(ADMIN, [])[1] == []
    assert service().rights(DX_USER, [])[1] == []


def test_a_person_in_no_team_is_denied_every_team_only_tool():
    assert service(teams=TEAMS).rights(NOBODY, [])[1] == ["t___a", "t___b"]


def test_a_tool_two_teams_listed_is_open_to_members_of_either():
    teams = (team("dx", ["t___a"]), team("hr", ["t___a", "t___b"]))
    assert service(teams=teams).rights(DX_USER, [])[1] == ["t___b"]


def test_harness_patterns_are_not_team_only_tools():
    assert team_only_tools([team("dx", ["@*/t___a", "*", "t___c", ""])]) == {"t___c": {"dx"}}


def test_the_platform_gateway_and_attached_gateways_are_allowed():
    assert service().rights(DX_USER, ["gw-builtin"])[0] == ["gw-builtin", "gw-main"]


def test_a_knowledge_gateway_the_person_cannot_read_is_left_out():
    svc = service(knowledge=Knowledge(every={"gw-kb1", "gw-kb2"}, readable={"gw-kb1"}))
    assert svc.rights(DX_USER, ["gw-kb1", "gw-kb2", "gw-x"])[0] == ["gw-kb1", "gw-main", "gw-x"]


def test_a_gateway_that_is_not_attached_is_not_allowed():
    svc = service(knowledge=Knowledge(every={"gw-kb1"}, readable={"gw-kb1"}))
    assert svc.rights(DX_USER, [])[0] == ["gw-main"]


def test_an_attached_gateway_arn_counts_as_its_id():
    arn = "arn:aws:bedrock-agentcore:ap-northeast-1:1:gateway/gw-builtin"
    assert service().rights(DX_USER, [arn])[0] == ["gw-builtin", "gw-main"]


def test_issuing_writes_a_pass_with_the_hash_and_never_the_key():
    repo = FakePassRepository()
    key = issue(service(repo, teams=TEAMS))
    row = repo.rows[(f"PASS#{SID}", "PASS")]
    assert row["key_hash"] == hashlib.sha256(key.encode()).hexdigest()
    assert key not in [v for v in row.values() if isinstance(v, str)]
    assert row["expires_at"] == 1_000 + PASS_TTL_SECONDS == 1_060 and row["issued_at"] == 1_000
    assert row["principal_role"] == "bap-harness-dx"
    assert (row["sub"], row["idp"], row["teams"], row["admin"]) == ("u1", "cognito", ["dx"], False)
    assert row["agent"] == HARNESS and row["thread_id"] == "th" and row["turn_id"] == "t1"
    assert row["gateways"] == ["gw-main"] and row["denied_tools"] == ["t___b"]


def test_the_key_of_a_session_is_the_same_on_the_next_turn():
    svc = service()
    runtime = {"kind": "runtime", "id": "r-1", "record_id": ""}
    first = issue(svc, turn="t1", agent=runtime)
    svc.revoke(SID, "t1")
    assert first == issue(svc, turn="t2", agent=runtime) == svc.pass_key(SID)
    assert len(svc.pass_key(SID)) >= 32 and svc.pass_key("other") != svc.pass_key(SID)


def test_a_failed_write_is_PassUnavailable():
    repo = FakePassRepository()
    repo.fail.add("put")
    with pytest.raises(PassUnavailable):
        issue(service(repo))


def test_a_concurrent_key_rotation_uses_the_winning_key():
    from unittest.mock import Mock
    from botocore.exceptions import ClientError
    from repositories.pass_repository import PassRepository

    repo = object.__new__(PassRepository)
    repo.table = Mock()
    conflict = ClientError({"Error": {"Code": "ConditionalCheckFailedException"}}, "UpdateItem")
    repo.table.update_item.side_effect = [conflict, {"Attributes": {"key": "winning-key"}}]
    repo.table.put_item.side_effect = conflict
    assert repo.session_key(SID, "candidate", 120, 180) == "winning-key"
    for call in repo.table.update_item.call_args_list:
        assert "expires_at > :now" in call.kwargs["ConditionExpression"]
        assert call.kwargs["ExpressionAttributeValues"][":now"] == 120
    assert "expires_at <= :now" in repo.table.put_item.call_args.kwargs["ConditionExpression"]


def test_renewing_extends_the_pass_by_sixty_seconds():
    repo, clock = FakePassRepository(), Clock()
    svc = service(repo, clock=clock, revocations=Revocations())
    issue(svc)
    clock.now = 1_020
    assert svc.renew(SID, "t1") is True
    assert repo.rows[(f"PASS#{SID}", "PASS")]["expires_at"] == 1_080


def test_renewing_a_blocked_person_removes_the_pass_and_says_so():
    repo, revocations = FakePassRepository(), Revocations()
    svc = service(repo, revocations=revocations)
    issue(svc)
    revocations.is_revoked = True
    assert svc.renew(SID, "t1") is False
    assert (f"PASS#{SID}", "PASS") not in repo.rows
    assert revocations.asked[-1] == ("u1", DX_USER.token_issued_at, True)


def test_pass_deadlines_follow_the_login_credential():
    repo, clock = FakePassRepository(), Clock()
    svc = service(repo, clock=clock)
    user = DX_USER.model_copy(update={"token_expires_at": 1030})
    issue(svc, user=user)
    assert repo.rows[(f"PASS#{SID}", "PASS")]["expires_at"] == 1030
    clock.now = 1020
    assert svc.renew(SID, "t1")
    assert repo.rows[(f"PASS#{SID}", "PASS")]["expires_at"] == 1030
    clock.now = 1030
    assert not svc.renew(SID, "t1")
    with pytest.raises(PassUnavailable):
        issue(svc, user=user)


def test_renewal_cannot_revive_a_pass_waiting_for_dynamodb_ttl_deletion():
    repo, clock = FakePassRepository(), Clock()
    svc = service(repo, clock=clock)
    issue(svc)
    clock.now += PASS_TTL_SECONDS
    assert not svc.renew(SID, "t1")


def test_one_failed_renewal_write_is_not_a_block():
    repo = FakePassRepository()
    svc = service(repo, revocations=Revocations())
    issue(svc)
    repo.fail.add("renew_if")
    assert svc.renew(SID, "t1") is True


def test_an_unreadable_block_list_leaves_the_previous_expiry_in_place():
    repo = FakePassRepository()
    revocations, clock = Revocations(), Clock()
    svc = service(repo, revocations=revocations, clock=clock)
    issue(svc)
    clock.now += 20
    revocations.error = RevocationUnavailable("u1")
    assert svc.renew(SID, "t1") is True
    assert repo.rows[(f"PASS#{SID}", "PASS")]["expires_at"] == 1060


def test_revoking_an_old_turn_leaves_the_new_pass():
    repo = FakePassRepository()
    svc = service(repo)
    issue(svc, turn="t1")
    with pytest.raises(PassUnavailable):
        issue(svc, turn="t2")
    svc._clock.now += PASS_TTL_SECONDS
    issue(svc, turn="t2")
    svc.revoke(SID, "t1")
    assert repo.rows[(f"PASS#{SID}", "PASS")]["turn_id"] == "t2"
    svc.revoke(SID, "t2")
    assert (f"PASS#{SID}", "PASS") not in repo.rows


def test_revoking_never_raises():
    repo = FakePassRepository()
    svc = service(repo)
    issue(svc)
    repo.fail.add("delete_if")
    svc.revoke(SID, "t1")


def test_enforcement_with_missing_storage_refuses_pass_issuance():
    assert service(mode="off").configured is False
    broken = TurnPassService(repository=None, mode="enforce", teams=None, knowledge=None,
                             platform_gateway_ids=[], revocations=None)
    assert broken.configured and broken.enforcing
    with pytest.raises(PassUnavailable):
        issue(broken)
    with pytest.raises(ValueError):
        service(mode="invalid")
    assert service(mode="log_only").configured is True and service(mode="log_only").enforcing is False
    assert service(mode="enforce").enforcing is True


def test_a_role_name_is_what_follows_the_last_slash():
    assert role_name("arn:aws:iam::1:role/bap/teams/bap-harness-dx") == "bap-harness-dx"
    assert role_name("bap-agent-runtime") == "bap-agent-runtime" and role_name("") == ""


# --- final review -------------------------------------------------------------

def test_platform_gateways_are_the_tool_gateway_and_the_listed_ones():
    from services.turn_pass_service import platform_gateways
    assert platform_gateways("gw-tools", " bap-builtin-tools-abc , arn:aws:bedrock-agentcore:r:1:gateway/gw-x,,gw-tools") == [
        "gw-tools", "bap-builtin-tools-abc", "gw-x"]
    assert platform_gateways("", "") == []


def test_renewal_stops_if_the_existing_pass_was_removed():
    repo = FakePassRepository()
    svc = service(repo)
    issue(svc, turn="t1")
    del repo.rows[("PASS#" + SID, "PASS")]          # lapsed and swept while renewals failed
    assert svc.renew(SID, "t1") is False
    assert ("PASS#" + SID, "PASS") not in repo.rows


def test_a_renewal_never_overwrites_the_pass_of_the_next_turn():
    repo = FakePassRepository()
    svc = service(repo)
    issue(svc, turn="t1")
    with pytest.raises(PassUnavailable):
        issue(svc, turn="t2")
    svc._clock.now += PASS_TTL_SECONDS
    issue(svc, turn="t2")
    assert svc.renew(SID, "t1") is False
    assert repo.rows[("PASS#" + SID, "PASS")]["turn_id"] == "t2"


def test_a_revoked_turn_is_not_written_again():
    repo = FakePassRepository()
    svc = service(repo)
    issue(svc, turn="t1")
    svc.revoke(SID, "t1")
    assert svc.renew(SID, "t1") is False
    assert ("PASS#" + SID, "PASS") not in repo.rows


def test_platform_listing_cannot_override_knowledge_access():
    svc = service(platform=("gw-private",), knowledge=Knowledge(every={"gw-private"}))
    assert svc.rights(DX_USER, [])[0] == []


def test_renewal_narrows_rights_after_a_policy_change():
    kb = Knowledge(every={"gw-kb"}, readable={"gw-kb"})
    svc = service(knowledge=kb)
    issue(svc, attached=["gw-kb"])
    kb.readable.clear()
    svc.teams._teams.append(team("hr", ["target___salary"]))
    assert svc.renew(SID, "t1")
    row = svc.repository.rows[(f"PASS#{SID}", "PASS")]
    assert row["gateways"] == ["gw-main"]
    assert row["denied_tools"] == ["target___salary"]


def test_each_harness_invocation_uses_a_fresh_unstored_key():
    svc = service()
    previous = issue(svc, turn="t1")
    svc.revoke(SID, "t1")
    assert issue(svc, turn="t2") != previous
    assert (f"KEY#{SID}", "KEY") not in svc.repository.rows


def test_last_team_removal_closes_the_tool_even_for_its_previous_owner():
    svc = service(teams=TEAMS, shared_actions=["t___public"])
    issue(svc, attached=["gw-builtin"])
    row = svc.repository.rows[(f"PASS#{SID}", "PASS")]
    assert row["tool_grants"] == {"gw-main": ["t___a", "t___public"]}
    svc.teams._teams.clear()
    assert svc.renew(SID, "t1")
    assert row["tool_grants"] == {"gw-main": ["t___public"]}
    svc.revoke(SID, "t1")
    issue(svc, user=NOBODY, turn="t2")
    assert svc.repository.rows[(f"PASS#{SID}", "PASS")]["tool_grants"] == row["tool_grants"]


def test_conditioned_action_only_granted_to_configured_teams_even_with_stale_grants():
    svc = service(teams=(team("dx", ["t___cap", "*"]), team("hr", [])), shared_actions=["t___cap"],
                  conditioned_teams={"t___cap": ["hr"]})
    assert svc.rights(DX_USER, [])[2] == {"gw-main": []}
    hr = AuthUser(sub="hr", username="member", groups=["team:hr"])
    assert svc.rights(hr, [])[2] == {"gw-main": ["t___cap"]}
    assert svc.rights(ADMIN, [])[2] == {}


@pytest.mark.parametrize("status", ["error", "deleting", "provisioning"])
def test_unready_team_cannot_grant_its_tools(status):
    pending = TeamConfig(name="dx", status=status, allowed_tools=["t___edit"])
    svc = service(teams=[pending], conditioned_teams={"t___cap": ["dx"]})
    assert svc.rights(DX_USER, [])[2] == {"gw-main": []}


# --- write tools and personal grants (services/tool_access.py) -------------------

from models.team import ToolReason  # noqa: E402
from models.tool_grant import ToolGrant  # noqa: E402
from services.tool_attribute_service import ToolAttributes, ToolAttributesUnavailable  # noqa: E402
from services.turn_pass_service import Rights  # noqa: E402


class Attributes:
    def __init__(self, marks=None, error=None):
        self.marks, self.error = dict(marks or {}), error

    def all(self, fresh=False):
        if self.error:
            raise self.error
        return {t: ToolAttributes(write=w, team_only=o) for t, (w, o) in self.marks.items()}


class Grants:
    def __init__(self, rows=(), error=None):
        self.rows, self.error = list(rows), error

    def list_for(self, sub):
        if self.error:
            raise self.error
        return [g for g in self.rows if g.sub == sub]


def grant(tool, expires_at, sub="u1", status="active"):
    return ToolGrant(sub=sub, tool=tool, status=status, reason="needed for the weekly close", expires_at=expires_at)


def _old_rights(svc, user, attached):
    """What `rights()` returned before write tools and personal grants existed."""
    gateways, denied, grants, _ = svc.rights(user, attached)
    return gateways, denied, grants


def test_rights_unchanged_when_no_attributes_and_no_grants():
    hr = AuthUser(sub="hr", username="member", groups=["team:hr"])
    teams = (team("dx", ["t___a", "t___cap", "*"]), team("hr", ["t___b"]),
             TeamConfig(name="ops", status="error", allowed_tools=["t___c"]))
    options = dict(teams=teams, shared_actions=["t___public"], conditioned_teams={"t___cap": ["hr"]})
    for svc in (service(**options), service(**options, tool_attributes=Attributes(), tool_grants=Grants())):
        assert _old_rights(svc, DX_USER, []) == (["gw-main"], ["t___b", "t___c"], {"gw-main": ["t___a", "t___public"]})
        assert _old_rights(svc, hr, []) == (["gw-main"], ["t___a", "t___c", "t___cap"],
                                            {"gw-main": ["t___b", "t___cap", "t___public"]})
        assert _old_rights(svc, NOBODY, ["gw-x"]) == (["gw-main", "gw-x"], ["t___a", "t___b", "t___c", "t___cap"],
                                                      {"gw-main": ["t___public"]})
        assert _old_rights(svc, ADMIN, []) == (["gw-main"], [], {})
        assert svc.rights(DX_USER, []).grant_required == [] and svc.rights(ADMIN, []).grant_required == []
        assert service(**options, platform=()).rights(DX_USER, []) == Rights([], ["t___b", "t___c"], {}, [])
    assert isinstance(service().rights(DX_USER, []), Rights)


def test_pass_row_carries_grant_required():
    svc = service(teams=(team("dx", ["t___w", "t___r"]),), tool_attributes=Attributes({"t___w": (True, False)}))
    repo = svc.repository
    issue(svc)
    row = repo.rows[(f"PASS#{SID}", "PASS")]
    assert row["tool_grants"] == {"gw-main": ["t___r"]}
    assert row["grant_required"] == ["t___w"]


def test_a_reasoned_team_write_tool_is_in_the_pass():
    dx = team("dx", ["t___w"]).model_copy(update={"tool_reasons": {"t___w": ToolReason(reason="weekly close runs")}})
    svc = service(teams=(dx,), tool_attributes=Attributes({"t___w": (True, False)}))
    assert svc.rights(DX_USER, []).grants == {"gw-main": ["t___w"]}
    assert svc.rights(DX_USER, []).grant_required == []


def test_grant_expiring_mid_turn_leaves_the_pass_on_renew():
    repo, clock = FakePassRepository(), Clock()
    svc = service(repo, clock=clock, tool_attributes=Attributes({"t___w": (True, False)}),
                  tool_grants=Grants([grant("t___w", 1010), grant("t___w", 99999, sub="u2")]))
    issue(svc, role="bap-agent-runtime")
    row = repo.rows[(f"PASS#{SID}", "PASS")]
    assert row["tool_grants"] == {"gw-main": ["t___w"]} and row["grant_required"] == []
    clock.now = 1010   # invalid at the expiry instant itself
    assert svc.renew(SID, "t1") is True
    assert row["tool_grants"] == {"gw-main": []} and row["grant_required"] == ["t___w"]


def test_a_personal_grant_is_capped_by_the_agent_role():
    svc = service(teams=(team("dx", ["t___a"]).model_copy(update={"execution_role_arn": "arn:aws:iam::1:role/bap/teams/bap-harness-dx"}),),
                  tool_attributes=Attributes({"t___salary": (False, True)}),
                  tool_grants=Grants([grant("t___salary", 99999, sub="u2"), grant("t___x", 99999, sub="u2")]),
                  policy_engine=True, platform_roles=["bap-agent-runtime"])
    assert svc.rights(NOBODY, [], principal_role="bap-agent-runtime").grants == {"gw-main": ["t___x"]}
    assert svc.rights(NOBODY, [], principal_role="bap-harness-dx").grants == {"gw-main": []}
    repo = svc.repository
    issue(svc, user=NOBODY, role="arn:aws:iam::1:role/bap-agent-runtime")
    assert repo.rows[(f"PASS#{SID}", "PASS")]["tool_grants"] == {"gw-main": ["t___x"]}


def test_grant_required_lists_only_tools_a_grant_could_open_for_the_role():
    svc = service(tool_attributes=Attributes({"t___w": (True, False), "t___wt": (True, True)}),
                  tool_grants=Grants(), policy_engine=True, platform_roles=["bap-agent-runtime"])
    # t___wt is team-only: a grant cannot open it on a platform agent, so it stays a plain denial.
    assert svc.rights(NOBODY, [], principal_role="bap-agent-runtime").grant_required == ["t___w"]
    assert svc.rights(NOBODY, [], principal_role="bap-agent-runtime").grants == {"gw-main": []}
    # A role no team owns and that is not a platform role may call nothing.
    assert svc.rights(NOBODY, [], principal_role="someone-else").grant_required == []


def test_policy_engine_without_platform_roles_warns_once_at_startup(caplog):
    with caplog.at_level("WARNING"):
        service(tool_grants=Grants(), policy_engine=True, platform_roles=())
    assert caplog.text.count("PLATFORM_ROLE_NAMES") == 1
    caplog.clear()
    with caplog.at_level("WARNING"):
        service(tool_grants=Grants(), policy_engine=True, platform_roles=["bap-agent-runtime"])
        service(tool_grants=Grants(), policy_engine=False, platform_roles=())
    assert "PLATFORM_ROLE_NAMES" not in caplog.text


def test_inactive_grants_open_nothing():
    rows = [grant("t___a", 99999, sub="u2", status="requested"), grant("t___b", 99999, sub="u2", status="revoked"),
            grant("t___c", 1000, sub="u2")]
    svc = service(tool_grants=Grants(rows))
    assert svc.access_inputs(NOBODY).personal == {}
    assert svc.rights(NOBODY, []).grants == {"gw-main": []}


def test_grant_store_down_issues_with_team_rights_only(caplog):
    svc = service(teams=TEAMS, tool_grants=Grants([grant("t___b", 99999)], error=RuntimeError("dynamodb down")))
    repo = svc.repository
    with caplog.at_level("WARNING"):
        issue(svc)
    assert repo.rows[(f"PASS#{SID}", "PASS")]["tool_grants"] == {"gw-main": ["t___a"]}
    assert "personal tool grants" in caplog.text


def test_attributes_never_read_refuses_the_turn():
    svc = service(teams=TEAMS, tool_attributes=Attributes(error=ToolAttributesUnavailable("never read")))
    with pytest.raises(ToolAttributesUnavailable):
        svc.rights(DX_USER, [])
    with pytest.raises(PassUnavailable):
        issue(svc)
    assert (f"PASS#{SID}", "PASS") not in svc.repository.rows


def test_renew_keeps_the_pass_when_attributes_fail():
    repo, clock = FakePassRepository(), Clock()
    attributes = Attributes()
    svc = service(repo, clock=clock, teams=TEAMS, tool_attributes=attributes)
    issue(svc)
    row = dict(repo.rows[(f"PASS#{SID}", "PASS")])
    attributes.error = ToolAttributesUnavailable("gone")
    clock.now = 1_020
    assert svc.renew(SID, "t1") is True
    assert repo.rows[(f"PASS#{SID}", "PASS")] == row


def test_renew_recomputes_with_the_role_the_turn_started_with():
    repo, clock = FakePassRepository(), Clock()
    grants = Grants()
    svc = service(repo, clock=clock, tool_grants=grants, policy_engine=True, platform_roles=["bap-agent-runtime"])
    issue(svc, user=NOBODY, role="arn:aws:iam::1:role/bap-agent-runtime")
    grants.rows.append(grant("t___x", 99999, sub="u2"))
    clock.now = 1_020
    assert svc.renew(SID, "t1") is True
    assert repo.rows[(f"PASS#{SID}", "PASS")]["tool_grants"] == {"gw-main": ["t___x"]}


def test_the_pass_repository_renews_grant_required():
    from unittest.mock import Mock
    from repositories.pass_repository import PassRepository

    repo = object.__new__(PassRepository)
    repo.table = Mock()
    assert repo.renew_if(SID, "t1", 100, 160, ["gw"], [], {"gw": []}, ["t___w"]) is True
    call = repo.table.update_item.call_args.kwargs
    assert "grant_required = :r" in call["UpdateExpression"]
    assert call["ExpressionAttributeValues"][":r"] == ["t___w"]
