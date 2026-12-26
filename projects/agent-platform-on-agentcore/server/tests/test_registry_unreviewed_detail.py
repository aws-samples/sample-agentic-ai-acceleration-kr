"""
What a member may read of a record nobody has approved, by every route to it.

Its descriptors can hold an endpoint, a prompt or a skill that review exists to
look at first. The list shows members a card; the detail gives them no more,
except to the person who registered it.
"""
import os
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import core.auth as auth  # noqa: E402
import routes.harness as harness_routes  # noqa: E402
import routes.registry as routes  # noqa: E402
import services.harness_service as hs  # noqa: E402
from models.harness import HarnessSummary  # noqa: E402
from models.registry import RegistryRecordDetail, RegistryRecordSummary  # noqa: E402

MEMBER = auth.AuthUser(sub="p1-m", username="m", email="Mina@example.com", role="user")
ADMIN = auth.AuthUser(sub="p1-a", username="a", email="admin@example.com", role="admin")
SECRET = "https://internal.example.com/mcp"


def record(status, **over):
    return RegistryRecordDetail(**{
        "record_id": "r1", "name": "도구", "status": status, "descriptors": {"mcp": {"url": SECRET}},
        "descriptor_content": SECRET, "harness_arn": "arn:h", "agent_runtime_arn": "arn:r",
        "custom_metadata": {"owner": "someone@example.com"}, **over})


@pytest.fixture
def stored(monkeypatch):
    box = {"latest": None, "approved": None}
    monkeypatch.setattr(routes, "_registry", lambda: SimpleNamespace(
        get_record=lambda _id: box["latest"].model_copy(deep=True), approved_revision=lambda _id: box["approved"]))
    monkeypatch.setattr(routes, "_can_see_detail", lambda *_: True)
    monkeypatch.setattr(routes, "is_default_record", lambda _detail: False)
    monkeypatch.setattr(routes, "_harness_service", SimpleNamespace(get_harness=harness))
    return box


# CREATING and an unknown status too: the rule is "reviewed", not a list of drafts.
@pytest.mark.parametrize("status", ["DRAFT", "PENDING_APPROVAL", "REJECTED", "CREATING", "DEPRECATED", None])
def test_a_member_gets_the_card_and_nothing_else(stored, status):
    stored["latest"] = record(status)
    seen = routes.get_record("r1", MEMBER)
    assert seen.name == "도구"
    assert SECRET not in seen.model_dump_json()
    assert (seen.harness_arn, seen.agent_runtime_arn) == (None, None), "its prompt is read through these"
    assert routes.list_skill_files("r1", MEMBER).files == []


def test_the_person_who_registered_it_and_an_admin_read_all_of_it(stored):
    stored["latest"] = record("DRAFT", custom_metadata={"owner": "mina@example.com"})
    assert SECRET in routes.get_record("r1", MEMBER).model_dump_json()
    stored["latest"] = record("DRAFT")
    assert SECRET in routes.get_record("r1", ADMIN).model_dump_json()


def test_a_published_revision_is_read_as_before(stored):
    stored["latest"], stored["approved"] = record("DRAFT", descriptors={"x": "new"}), record("APPROVED")
    assert SECRET in routes.get_record("r1", MEMBER).model_dump_json()
    stored["latest"] = record("APPROVED")
    assert SECRET in routes.get_record("r1", MEMBER).model_dump_json()


def test_only_an_approver_is_given_the_fingerprint(stored):
    stored["latest"] = record("APPROVED")
    assert routes.get_record("r1", MEMBER).review_digest is None
    assert routes.get_record("r1", ADMIN).review_digest


# --- the other ways to the same content ---------------------------------------

PROMPT = "사내 단가표를 읽고"


def summary(record_id, status, **over):
    return RegistryRecordSummary(**{
        "record_id": record_id, "name": record_id, "status": status, "harness_arn": f"arn:h/{record_id}",
        "agent_runtime_arn": f"arn:r/{record_id}", "custom_metadata": {"owner": "someone@example.com"}, **over})


def harness(record_id):
    return HarnessSummary(harness_id=record_id, harness_arn=f"arn:h/{record_id}", harness_name=record_id,
                          runtime_arn=f"arn:r/{record_id}", status="READY", system_prompt=PROMPT,
                          mcp_urls=[SECRET], tools=[{"name": SECRET}], confirm_tools=["pay"])


RECORDS = [summary("draft", "PENDING_APPROVAL"), summary("mine", "DRAFT", custom_metadata={"owner": "mina@example.com"}),
           summary("ok", "APPROVED")]
NAMES = ["draft", "mine", "ok", "unregistered"]


@pytest.fixture
def deployed(monkeypatch):
    registry = SimpleNamespace(list_records=lambda **_: list(RECORDS), agent_records=lambda: list(RECORDS),
                               published_summaries=lambda records: records)
    service = SimpleNamespace(registry=registry, get_harness=harness, list_harnesses=lambda: [harness(n) for n in NAMES],
                              visible_harnesses=lambda found, _user: found, visible_to=lambda *_: True)
    fallback = [summary(n, "APPROVED", custom_metadata=None).model_copy(update={"record_id": f"deployed:arn:h/{n}"})
                for n in NAMES]
    for module in (routes, harness_routes):
        monkeypatch.setattr(module, "registry_enabled", lambda: True)
    monkeypatch.setattr(routes, "_registry", lambda: registry)
    monkeypatch.setattr(routes, "_sync", lambda: SimpleNamespace(deployed_agent_records=lambda: fallback))
    monkeypatch.setattr(routes, "_visible", lambda records, _user: records)
    monkeypatch.setattr(routes, "_can_see_detail", lambda *_: True)
    monkeypatch.setattr(routes, "is_default_record", lambda _record: False)
    monkeypatch.setattr(routes, "mark_default", lambda records: records)
    monkeypatch.setattr(harness_routes, "_service", service)
    return registry


def test_the_list_gives_a_member_no_arn_of_an_unapproved_record(deployed):
    arns = lambda user: {r.record_id: r.harness_arn for r in routes.list_records(None, None, None, user)["records"]}  # noqa: E731
    assert arns(MEMBER) == {"draft": None, "mine": "arn:h/mine", "ok": "arn:h/ok"}
    assert arns(ADMIN)["draft"] == "arn:h/draft"


def test_a_harness_shows_its_prompt_only_once_its_record_is_approved(deployed):
    def reads(user):
        one = {n for n in NAMES if harness_routes.get_harness(n, user).system_prompt}
        listed = harness_routes.list_harnesses(user)["harnesses"]
        assert one == {h.harness_name for h in listed if h.system_prompt}, "the list and the detail agree"
        return one

    assert reads(MEMBER) == {"mine", "ok"}
    assert reads(ADMIN) == set(NAMES)
    held = harness_routes.get_harness("draft", MEMBER)
    assert SECRET not in held.model_dump_json() and held.confirm_tools is None
    assert (held.status, held.runtime_arn) == ("READY", "arn:r/draft"), "a composer still follows it to READY"


def test_a_deployed_id_is_not_a_way_around_the_review(deployed):
    arn = lambda n, user: routes._record_detail(f"deployed:arn:h/{n}", user).harness_arn  # noqa: E731
    assert [arn(n, MEMBER) for n in NAMES] == [None, "arn:h/mine", "arn:h/ok", None]
    assert arn("draft", ADMIN) == "arn:h/draft"


def test_the_binding_that_counts_is_the_approved_one(deployed):
    """An edit that points an approved record at another harness vouches for neither."""
    edited = summary("ok", "DRAFT", harness_arn="arn:h/draft", agent_runtime_arn="arn:r/draft", discoverable=True)
    deployed.agent_records = lambda: [edited]
    deployed.published_summaries = lambda _records: [summary("ok", "APPROVED")]
    assert harness_routes.get_harness("draft", MEMBER).system_prompt is None
    assert harness_routes.get_harness("ok", MEMBER).system_prompt == PROMPT


def test_an_unreadable_registry_hides_and_an_absent_one_does_not(deployed, monkeypatch):
    def down():
        raise RuntimeError("registry down")

    deployed.agent_records = down
    assert harness_routes.get_harness("ok", MEMBER).system_prompt is None
    monkeypatch.setattr(harness_routes, "registry_enabled", lambda: False)
    assert harness_routes.get_harness("draft", MEMBER).system_prompt == PROMPT


def test_the_compose_catalog_names_an_unapproved_server_without_its_address(monkeypatch):
    details = {status: record(status, record_id=status, descriptor_content={"url": SECRET})
               for status in ("DRAFT", "APPROVED")}
    monkeypatch.setattr(hs, "registry_enabled", lambda: True)
    monkeypatch.setattr(hs, "gateway_arn_of", lambda _content: "arn:gw")
    monkeypatch.setattr(hs, "_mcp_url", lambda content: content["url"])
    svc = hs.HarnessService.__new__(hs.HarnessService)
    svc.skills_bucket, svc.teams, svc.execution_role_arn = None, SimpleNamespace(enabled=False), "arn:role"
    svc.tool_approval = SimpleNamespace(configured=False)
    svc._list_llm_endpoints, svc._list_bucket_skills = lambda: [], lambda: []
    svc.registry = SimpleNamespace(
        list_records=lambda descriptor_type=None: list(details.values()) if descriptor_type == hs.DESCRIPTOR_MCP else [],
        record_details=lambda _summaries: details)
    rows = lambda user: {r.record_id: (r.composable, r.url, r.gateway_arn) for r in svc.catalog(user).mcp_servers}  # noqa: E731
    assert rows(MEMBER) == {"DRAFT": (True, None, None), "APPROVED": (True, SECRET, "arn:gw")}
    assert rows(ADMIN)["DRAFT"] == (True, SECRET, "arn:gw")
