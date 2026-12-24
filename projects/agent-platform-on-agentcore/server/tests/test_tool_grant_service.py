import pytest

from core.auth import AuthUser
from models.tool_grant import ToolGrant
from services.gateway_tool_catalog import CatalogUnavailable, GatewayToolCatalog
from services.tool_grant_service import GrantConflict, GrantInvalid, GrantNotFound, ToolGrantService
from team_table_stub import Table

DAY = 86400
TOOL = "t___w"
USER = AuthUser(sub="u1", username="kim", email="kim@example.com", role="user")
OTHER = AuthUser(sub="u2", username="lee", role="user")
ADMIN = AuthUser(sub="a1", username="root", role="admin")
ADMIN2 = AuthUser(sub="a2", username="root2", role="admin")
REASON = "분기 정산 티켓 생성 필요"


class Clock:
    def __init__(self, now=1000):
        self.now = now

    def __call__(self):
        return self.now


def make(table=None, clock=None, names=("t___w", "t___shared", "t___cond", "t___x")):
    table = table if table is not None else Table()
    clock = clock or Clock()
    catalog = GatewayToolCatalog(fetch=lambda: list(names))
    svc = ToolGrantService(table, catalog, shared_actions=["t___shared"], conditioned_actions=["t___cond"],
                           clock=clock)
    return svc, table, clock


@pytest.fixture
def svc():
    return make()[0]


def test_grant_is_inactive_at_the_instant_it_expires():
    g = ToolGrant(sub="u1", tool="t___w", status="active", reason="r" * 10, expires_at=1000)
    assert g.is_active(999) is True and g.is_active(1000) is False


def test_grant_without_expiry_or_not_active_is_inactive():
    assert ToolGrant(sub="u", tool="t", status="active", reason="r", expires_at=None).is_active(0) is False
    assert ToolGrant(sub="u", tool="t", status="revoked", reason="r", expires_at=10**9).is_active(0) is False


def test_request_stores_a_requested_row_under_the_person_prefix():
    s, table, _ = make()
    g = s.request(USER, TOOL, f"  {REASON}  ", 7, thread_id="th", record_id="rec")
    row = table.items[("GRANT", "u1#t___w")]
    assert g.status == "requested" and row["status"] == "requested"
    assert row["reason"] == REASON  # stripped
    assert row["requested_by"] == "u1" and row["requested_days"] == 7
    assert row["thread_id"] == "th" and row["record_id"] == "rec"
    assert row["requested_at"].startswith("1970-01-01T00:16:40")
    assert "purge_at" not in row and "expires_at" not in row


def test_request_by_admin_is_refused(svc):
    with pytest.raises(GrantInvalid):
        svc.request(ADMIN, TOOL, REASON, 7)


@pytest.mark.parametrize("tool", ["t___nope", "t___shared", "t___cond"])
def test_request_for_unknown_shared_or_conditioned_tool_is_refused(svc, tool):
    with pytest.raises(GrantInvalid):
        svc.request(USER, tool, REASON, 7)


def test_request_reason_must_be_ten_characters_after_trimming(svc):
    with pytest.raises(GrantInvalid):
        svc.request(USER, TOOL, "  123456789  ", 7)
    svc.request(USER, TOOL, "  1234567890  ", 7)


def test_request_days_must_be_within_one_and_the_cap(svc):
    for days in (0, -1, 91):
        with pytest.raises(GrantInvalid):
            svc.request(USER, TOOL, REASON, days)
    svc.request(USER, TOOL, REASON, 90)
    svc.cancel(USER, TOOL)
    svc.request(USER, TOOL, REASON, 1)


def test_days_above_the_cap_are_refused_on_approve_and_grant(svc):
    svc.request(USER, TOOL, REASON, 7)
    with pytest.raises(GrantInvalid):
        svc.approve(ADMIN, "u1", TOOL, 91)
    assert svc.approve(ADMIN, "u1", TOOL, 90).status == "active"
    with pytest.raises(GrantInvalid):
        svc.grant(ADMIN, "u2", TOOL, REASON, 91)
    with pytest.raises(GrantInvalid):
        svc.grant(ADMIN, "u2", TOOL, REASON, 0)
    assert svc.grant(ADMIN, "u2", TOOL, REASON, 90).status == "active"


def test_approve_with_zero_days_is_refused(svc):
    svc.request(USER, TOOL, REASON, 7)
    with pytest.raises(GrantInvalid):
        svc.approve(ADMIN, "u1", TOOL, 0)


def test_request_conflicts_with_a_pending_request(svc):
    svc.request(USER, TOOL, REASON, 7)
    with pytest.raises(GrantConflict):
        svc.request(USER, TOOL, REASON, 7)


def test_request_conflicts_with_a_live_grant_but_not_an_expired_one():
    s, _, clock = make()
    s.request(USER, TOOL, REASON, 1)
    s.approve(ADMIN, "u1", TOOL, 1)
    with pytest.raises(GrantConflict):
        s.request(USER, TOOL, REASON, 7)
    clock.now = 1000 + DAY  # the exact expiry instant: no longer valid
    assert s.request(USER, TOOL, REASON, 7).status == "requested"


def test_expired_grant_can_be_requested_again_and_resets_the_row():
    s, table, clock = make()
    s.request(USER, TOOL, REASON, 1)
    s.approve(ADMIN, "u1", TOOL, 1, note="ok")
    clock.now += 2 * DAY
    g = s.request(USER, TOOL, REASON, 3)
    row = table.items[("GRANT", "u1#t___w")]
    assert g.status == "requested" and row["status"] == "requested"
    assert "expires_at" not in row and "purge_at" not in row and not row.get("decided_by")


@pytest.mark.parametrize("finish", ["reject", "revoke"])
def test_rejected_or_revoked_row_is_overwritten_by_a_new_request(finish):
    s, _, _ = make()
    s.request(USER, TOOL, REASON, 7)
    if finish == "reject":
        s.reject(ADMIN, "u1", TOOL)
    else:
        s.approve(ADMIN, "u1", TOOL, 7)
        s.revoke(ADMIN, "u1", TOOL)
    assert s.request(USER, TOOL, REASON, 7).status == "requested"


def test_approve_sets_expiry_and_purge():
    s, table, _ = make()
    s.request(USER, TOOL, REASON, 7)
    g = s.approve(ADMIN, "u1", TOOL, 7, note="좋아요")
    assert g.status == "active"
    assert g.expires_at == 1000 + 7 * DAY and g.purge_at == g.expires_at + 30 * DAY
    row = table.items[("GRANT", "u1#t___w")]
    assert row["decided_by"] == "a1" and row["decision_note"] == "좋아요" and row["decided_at"]
    assert row["requested_by"] == "u1" and row["reason"] == REASON  # request fields survive


def test_approve_may_pick_fewer_days_than_requested():
    s, _, _ = make()
    s.request(USER, TOOL, REASON, 30)
    assert s.approve(ADMIN, "u1", TOOL, 5).expires_at == 1000 + 5 * DAY


def test_approve_requires_a_requested_row(svc):
    with pytest.raises(GrantNotFound):
        svc.approve(ADMIN, "u1", TOOL, 7)
    svc.request(USER, TOOL, REASON, 7)
    svc.approve(ADMIN, "u1", TOOL, 7)
    with pytest.raises(GrantConflict):
        svc.approve(ADMIN, "u1", TOOL, 7)


def test_requester_cannot_approve_their_own_request(svc):
    # An admin cannot request, so this is a row whose requested_by is the admin (stale / hand-written).
    svc._repo.put_item("GRANT", "a1#t___w", {"sub": "a1", "tool": TOOL, "status": "requested",
                                           "reason": REASON, "requested_by": "a1"})
    with pytest.raises(GrantInvalid):
        svc.approve(ADMIN, "a1", TOOL, 7)
    svc._repo.put_item("GRANT", "u1#t___w", {"sub": "u1", "tool": TOOL, "status": "requested",
                                           "reason": REASON, "requested_by": "a1"})
    with pytest.raises(GrantInvalid):  # admin who filed it, for someone else
        svc.approve(ADMIN, "u1", TOOL, 7)
    assert svc.approve(ADMIN2, "u1", TOOL, 7).status == "active"


def test_reject_sets_purge_thirty_days_out_and_keeps_no_expiry():
    s, table, _ = make()
    s.request(USER, TOOL, REASON, 7)
    g = s.reject(ADMIN, "u1", TOOL, note="no")
    row = table.items[("GRANT", "u1#t___w")]
    assert g.status == "rejected" and row["purge_at"] == 1000 + 30 * DAY
    assert row["decided_by"] == "a1" and row["decision_note"] == "no" and "expires_at" not in row


def test_reject_needs_a_requested_row(svc):
    with pytest.raises(GrantNotFound):
        svc.reject(ADMIN, "u1", TOOL)
    svc.grant(ADMIN, "u1", TOOL, REASON, 7)
    with pytest.raises(GrantConflict):
        svc.reject(ADMIN, "u1", TOOL)


def test_revoke_only_applies_to_active_rows():
    s, table, clock = make()
    with pytest.raises(GrantNotFound):
        s.revoke(ADMIN, "u1", TOOL)
    s.request(USER, TOOL, REASON, 7)
    with pytest.raises(GrantConflict):
        s.revoke(ADMIN, "u1", TOOL)
    s.approve(ADMIN, "u1", TOOL, 7)
    clock.now = 2000
    g = s.revoke(ADMIN, "u1", TOOL, note="끝")
    row = table.items[("GRANT", "u1#t___w")]
    assert g.status == "revoked" and row["purge_at"] == 2000 + 30 * DAY and row["decision_note"] == "끝"
    assert s.active_tools("u1") == set()


def test_cancel_deletes_only_the_callers_requested_row():
    s, table, _ = make()
    with pytest.raises(GrantNotFound):
        s.cancel(USER, TOOL)
    s.request(USER, TOOL, REASON, 7)
    s.request(OTHER, TOOL, REASON, 7)
    s.cancel(USER, TOOL)
    assert ("GRANT", "u1#t___w") not in table.items and ("GRANT", "u2#t___w") in table.items
    s.grant(ADMIN, "u1", TOOL, REASON, 7)
    with pytest.raises(GrantConflict):
        s.cancel(USER, TOOL)
    assert ("GRANT", "u1#t___w") in table.items


def test_direct_grant_writes_an_active_row():
    s, table, _ = make()
    g = s.grant(ADMIN, "u1", TOOL, f" {REASON} ", 7)
    row = table.items[("GRANT", "u1#t___w")]
    assert g.status == "active" and row["requested_by"] == "a1" and row["decided_by"] == "a1"
    assert row["reason"] == REASON
    assert row["expires_at"] == 1000 + 7 * DAY and row["purge_at"] == row["expires_at"] + 30 * DAY
    assert s.active_tools("u1") == {TOOL}


def test_direct_grant_rules(svc):
    with pytest.raises(GrantInvalid):
        svc.grant(ADMIN, "a1", TOOL, REASON, 7)  # to oneself
    with pytest.raises(GrantInvalid):
        svc.grant(ADMIN, "u1", TOOL, "short", 7)
    for tool in ("t___nope", "t___shared", "t___cond"):
        with pytest.raises(GrantInvalid):
            svc.grant(ADMIN, "u1", tool, REASON, 7)
    svc.grant(ADMIN, "u1", TOOL, REASON, 7)
    with pytest.raises(GrantConflict):
        svc.grant(ADMIN, "u1", TOOL, REASON, 7)


def test_direct_grant_replaces_a_pending_request(svc):
    svc.request(USER, TOOL, REASON, 7)
    assert svc.grant(ADMIN, "u1", TOOL, REASON, 7).status == "active"


def test_active_tools_ignores_expired_revoked_and_requested():
    s, _, clock = make()
    s.grant(ADMIN, "u1", "t___w", REASON, 1)   # will expire
    s.grant(ADMIN, "u1", "t___x", REASON, 5)   # stays
    s.grant(ADMIN, "u2", "t___w", REASON, 5)   # someone else's
    assert s.active_tools("u1") == {"t___w", "t___x"}
    clock.now = 1000 + DAY
    assert s.active_tools("u1") == {"t___x"}
    s.revoke(ADMIN, "u1", "t___x")
    assert s.active_tools("u1") == set()
    s.request(USER, "t___x", REASON, 5)
    assert s.active_tools("u1") == set()
    assert s.active_tools("u2") == {"t___w"}


def test_active_tools_does_not_leak_between_people_with_a_shared_id_prefix():
    s, _, _ = make()
    s.grant(ADMIN, "u1", TOOL, REASON, 5)
    assert s.active_tools("u") == set()


def test_active_tools_raises_when_the_table_is_down():
    s, table, _ = make()
    s.grant(ADMIN, "u1", TOOL, REASON, 5)
    table.fail = True
    with pytest.raises(RuntimeError):
        s.active_tools("u1")


def test_request_fails_when_the_catalog_is_unavailable():
    def boom():
        raise RuntimeError("down")
    svc = ToolGrantService(Table(), GatewayToolCatalog(fetch=boom), shared_actions=[], conditioned_actions=[])
    with pytest.raises(CatalogUnavailable):
        svc.request(USER, TOOL, REASON, 7)


def test_list_for_and_list_all():
    s, _, _ = make()
    s.grant(ADMIN, "u1", "t___w", REASON, 5)
    s.request(OTHER, "t___w", REASON, 5)
    assert [(g.sub, g.tool) for g in s.list_for("u1")] == [("u1", "t___w")]
    assert {(g.sub, g.status) for g in s.list_all()} == {("u1", "active"), ("u2", "requested")}
    assert [g.sub for g in s.list_all("requested")] == ["u2"]


def test_delete_for_removes_every_row_of_that_person_only():
    s, table, _ = make()
    s.grant(ADMIN, "u1", "t___w", REASON, 5)
    s.grant(ADMIN, "u1", "t___x", REASON, 5)
    s.grant(ADMIN, "u2", "t___w", REASON, 5)
    s.delete_for("u1")
    assert set(table.items) == {("GRANT", "u2#t___w")}


def test_approve_losing_the_write_race_to_cancel_and_rerequest_conflicts(monkeypatch):
    s, table, _ = make()
    original = s.request(USER, TOOL, REASON, 7)
    compare = table.compare_item

    def race(pk, sk, expected, item):
        monkeypatch.setattr(table, "compare_item", compare)
        s.cancel(USER, TOOL)
        s.request(USER, TOOL, REASON, 7)
        return compare(pk, sk, expected, item)

    monkeypatch.setattr(table, "compare_item", race)
    with pytest.raises(GrantConflict):
        s.approve(ADMIN, USER.sub, TOOL, 7, expected=(original.request_id, original.version))
    [latest] = s.list_for(USER.sub)
    assert latest.status == "requested" and latest.request_id != original.request_id
    assert table.list_reads[-1] is True


def test_existing_unversioned_request_upgrades_on_first_decision(svc):
    svc._repo.put_item("GRANT", "u1#t___w", {"sub": "u1", "tool": TOOL, "status": "requested", "reason": REASON})
    approved = svc.approve(ADMIN, USER.sub, TOOL, 3, expected=("", 0))
    assert approved.request_id and approved.version == 1
    with pytest.raises(GrantConflict):
        svc.revoke(ADMIN, USER.sub, TOOL, expected=("", 0))
