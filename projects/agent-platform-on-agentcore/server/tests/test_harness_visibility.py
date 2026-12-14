"""What a non-admin is shown of, and may attach from, things that are not theirs.

Two paths used to go around the registry's rules:

- a bundle in the skills bucket could be attached by its S3 prefix whatever the
  state of the record made from it, and whichever team that record belonged to;
- the harness list and detail routes returned every team's harnesses — system
  prompt, gateway ARNs, MCP URLs — to any signed-in user.
"""
import os
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import services.harness_service as hs  # noqa: E402
from core.auth import AuthUser  # noqa: E402
from models.harness import ComposeHarnessRequest, HarnessSummary  # noqa: E402
from models.skill import DiscoveredSkill  # noqa: E402

BUCKET = "skills-bucket"
APPROVED = f"s3://{BUCKET}/skills/approved/"
PENDING = f"s3://{BUCKET}/skills/pending/"
HR_ONLY = f"s3://{BUCKET}/skills/hr-only/"
ORPHAN = f"s3://{BUCKET}/skills/no-record/"

FINANCE = AuthUser(sub="u1", username="u1", groups=["team:finance"])
ADMIN = AuthUser(sub="a1", username="a1", groups=["admin"])


def _record(record_id, uri, status="APPROVED", team=None):
    return SimpleNamespace(
        record_id=record_id, name=record_id, description="", status=status,
        custom_metadata={"team": team} if team else None,
        descriptor_content={"uri": uri},
    )


RECORDS = [
    _record("approved", APPROVED),
    _record("pending", PENDING, status="DRAFT"),
    _record("hr-only", HR_ONLY, team="hr"),
]


def _service(monkeypatch, *, registry=True, teams=True, records=RECORDS):
    monkeypatch.setattr(hs, "registry_enabled", lambda: registry)
    monkeypatch.setattr(hs, "skill_source_of", lambda content: {"uri": content["uri"]})
    svc = hs.HarnessService.__new__(hs.HarnessService)
    svc.skills_bucket = BUCKET
    svc.teams = SimpleNamespace(enabled=teams)
    svc.allowed_gateway_arns = None
    svc.registry = SimpleNamespace(
        list_records=lambda descriptor_type=None: (
            list(records) if descriptor_type == hs.DESCRIPTOR_AGENT_SKILLS else []
        ),
        record_details=lambda summaries: {s.record_id: s for s in summaries},
        get_record=lambda rid: next(r for r in records if r.record_id == rid),
    )
    return svc


def _req(*uris):
    return ComposeHarnessRequest(name="agent_x", skill_bucket_uris=list(uris))


# --- skill bundles by bucket prefix ------------------------------------------


def test_a_user_attaches_by_prefix_only_what_an_approved_visible_record_points_at(monkeypatch):
    svc = _service(monkeypatch)
    svc._enforce_compose_limits(_req(APPROVED), FINANCE)
    # The same bundle with or without the trailing slash.
    svc._enforce_compose_limits(_req(APPROVED.rstrip("/")), FINANCE)
    for refused in (PENDING, HR_ONLY, ORPHAN):
        with pytest.raises(ValueError):
            svc._enforce_compose_limits(_req(refused), FINANCE)


def test_an_admin_attaches_any_bundle_as_before(monkeypatch):
    svc = _service(monkeypatch)
    svc._enforce_compose_limits(_req(PENDING, HR_ONLY, ORPHAN), ADMIN)


def test_without_a_registry_the_bucket_is_the_skill_source(monkeypatch):
    svc = _service(monkeypatch, registry=False)
    svc._enforce_compose_limits(_req(ORPHAN), FINANCE)
    assert svc._bucket_skill_uris(FINANCE) is None


def test_a_registry_that_cannot_be_read_allows_nothing(monkeypatch):
    svc = _service(monkeypatch)

    def down(descriptor_type=None):
        raise RuntimeError("registry down")

    svc.registry.list_records = down
    with pytest.raises(ValueError):
        svc._enforce_compose_limits(_req(APPROVED), FINANCE)


def test_without_teams_another_teams_label_hides_nothing_but_approval_still_holds(monkeypatch):
    svc = _service(monkeypatch, teams=False)
    svc._enforce_compose_limits(_req(HR_ONLY), FINANCE)
    with pytest.raises(ValueError):
        svc._enforce_compose_limits(_req(PENDING), FINANCE)


def test_the_catalog_offers_a_user_only_what_they_could_attach(monkeypatch):
    svc = _service(monkeypatch)
    svc.execution_role_arn = "arn:aws:iam::1:role/harness"
    svc.tool_approval = SimpleNamespace(configured=False)
    svc._list_llm_endpoints = lambda: []
    svc._list_bucket_skills = lambda: [
        DiscoveredSkill(name=uri.rstrip("/").rsplit("/", 1)[-1], uri=uri)
        for uri in (APPROVED, PENDING, HR_ONLY, ORPHAN)
    ]

    mine = svc.catalog(caller=FINANCE)
    assert [s.uri for s in mine.bucket_skills] == [APPROVED]
    # Another team's record is not in the list at all; a pending one still is
    # (shown as not yet usable), as in the registry's own list.
    assert sorted(c.record_id for c in mine.skills) == ["approved", "pending"]

    everything = svc.catalog(caller=ADMIN)
    assert len(everything.bucket_skills) == 4
    assert len(everything.skills) == 3


# --- harness list and detail --------------------------------------------------


def _harness(name):
    return HarnessSummary(
        harness_id=name, harness_arn=f"arn:aws:bedrock-agentcore:us-east-1:1:harness/{name}",
        harness_name=name, system_prompt="secret",
    )


def _tagged(monkeypatch, tags, **kw):
    svc = _service(monkeypatch, **kw)
    svc.platform_of = lambda arn: hs.PLATFORM

    def team_tag_of(arn):
        team = tags[arn.rsplit("/", 1)[-1]]
        if isinstance(team, Exception):
            raise team
        return team

    svc.team_tag_of = team_tag_of
    return svc


def test_a_user_is_shown_their_teams_harnesses_and_the_shared_ones(monkeypatch):
    svc = _tagged(monkeypatch, {"fin": "finance", "hr": "hr", "shared": None})
    harnesses = [_harness("fin"), _harness("hr"), _harness("shared")]
    assert [h.harness_id for h in svc.visible_harnesses(harnesses, FINANCE)] == ["fin", "shared"]
    assert not svc.visible_to(_harness("hr"), FINANCE)
    assert len(svc.visible_harnesses(harnesses, ADMIN)) == 3


def test_a_harness_whose_team_cannot_be_read_is_hidden_from_users(monkeypatch):
    svc = _tagged(monkeypatch, {"unknown": RuntimeError("AccessDenied")})
    assert not svc.visible_to(_harness("unknown"), FINANCE)
    assert svc.visible_to(_harness("unknown"), ADMIN)


def test_a_deployment_without_teams_shows_its_own_harness_regardless_of_team(monkeypatch):
    svc = _tagged(monkeypatch, {"hr": "hr"}, teams=False)
    assert svc.visible_to(_harness("hr"), FINANCE)


@pytest.mark.parametrize("teams", [True, False])
def test_a_member_cannot_read_a_foreign_or_unattributed_harness(monkeypatch, teams):
    svc = _tagged(monkeypatch, {"shared": None}, teams=teams)
    for platform in ("other", None):
        svc.platform_of = lambda arn: platform
        assert not svc.visible_to(_harness("shared"), FINANCE)
        assert svc.visible_harnesses([_harness("shared")], FINANCE) == []
        assert svc.visible_to(_harness("shared"), ADMIN)


# --- the routes ---------------------------------------------------------------


def test_the_routes_hide_another_teams_harness(monkeypatch):
    from fastapi import HTTPException

    import routes.harness as routes

    svc = _tagged(monkeypatch, {"fin": "finance", "hr": "hr"})
    svc.list_harnesses = lambda: [_harness("fin"), _harness("hr")]
    svc.get_harness = _harness
    monkeypatch.setattr(routes, "_harness", lambda: svc)

    assert [h.harness_id for h in routes.list_harnesses(user=FINANCE)["harnesses"]] == ["fin"]
    assert routes.get_harness("fin", user=FINANCE).harness_id == "fin"
    with pytest.raises(HTTPException) as refused:
        routes.get_harness("hr", user=FINANCE)
    assert refused.value.status_code == 404
    assert routes.get_harness("hr", user=ADMIN).system_prompt == "secret"


def test_moving_a_record_between_listing_and_detail_hides_its_new_descriptor(monkeypatch):
    svc = _service(monkeypatch, records=[_record("skill", APPROVED)])
    svc.registry.record_details = lambda summaries: {"skill": _record("skill", HR_ONLY, team="hr")}
    assert svc._bucket_skill_uris(FINANCE) == set()


def test_bucket_attachment_normalizes_the_directory_boundary(monkeypatch):
    svc = _service(monkeypatch, registry=False)
    assert svc._resolve_bucket_skills([APPROVED.rstrip("/")]) == [{"s3": {"uri": APPROVED}}]
    with pytest.raises(ValueError):
        svc._resolve_bucket_skills([f"s3://{BUCKET}/skills/"])
