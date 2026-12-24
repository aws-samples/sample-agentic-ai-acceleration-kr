"""Tool confirmation: the server's side of the table it shares with the hook
Lambda (infra/modules/tool_approval/lambda/handler.py writes the question,
this service writes the answer)."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from services.tool_approval_service import (  # noqa: E402
    AlreadyDecided,
    NoSuchCall,
    ToolApprovalService,
)

ARN = "arn:aws:bedrock-agentcore:ap-northeast-1:111122223333:harness/h-1"
HOOK = "arn:aws:lambda:ap-northeast-1:111122223333:function:bap-tool-approval-hook"
SID = "session-1"


class FakeApprovalRepository:
    """ApprovalRepository's operations over a dict, conditions included."""

    def __init__(self):
        self.rows = {}
        self.calls = 0

    def get(self, pk, sk):
        self.calls += 1
        row = self.rows.get((pk, sk))
        return dict(row) if row else None

    def put(self, item):
        self.calls += 1
        self.rows[(item["pk"], item["sk"])] = dict(item)

    put_listener = put

    def delete(self, pk, sk, *, run_id=None):
        self.calls += 1
        if run_id is None or self.rows.get((pk, sk), {}).get("run_id") == run_id:
            self.rows.pop((pk, sk), None)

    def query(self, pk, sk_prefix, status=None):
        self.calls += 1
        found = [dict(r) for (p, s), r in sorted(self.rows.items())
                 if p == pk and s.startswith(sk_prefix) and (status is None or r.get("status") == status)]
        self.fetched = getattr(self, "fetched", 0) + len(found)
        return found

    def set_status_if(self, pk, sk, expected, new, extra=None, *, run_id=None, legacy=False):
        self.calls += 1
        row = self.rows.get((pk, sk))
        if not row or row.get("status") != expected:
            return False
        if run_id and row.get("run_id") != run_id and not (legacy and "run_id" not in row):
            return False
        row["status"] = new
        row.update(extra or {})
        return True


class Clock:
    def __init__(self):
        self.now = 1_000

    def __call__(self):
        return self.now


def service(repo=None, hook=HOOK, clock=None):
    return ToolApprovalService(repository=repo if repo is not None else FakeApprovalRepository(),
                               lambda_arn=hook, clock=clock or Clock())


def ask(repo, call="tooluse_1", tool="shell", status="PENDING", **extra):
    """What the hook Lambda writes when a marked tool is about to run."""
    repo.rows[(f"SESSION#{SID}", f"CALL#{call}")] = {
        "pk": f"SESSION#{SID}", "sk": f"CALL#{call}", "status": status, "tool_name": tool,
        "tool_type": "builtin", "tool_input": '{"command": "rm -rf build"}', "input_truncated": False,
        "created_at": 1_000, "deadline": 1_870, "expires_at": 90_000, "harness_arn": ARN,
        # What the turn's stream sets once it has seen this tool call (verify()).
        "verified": True, "owner_sub": "user-1", "run_id": "run", **extra,
    }


def test_it_is_off_without_a_table_or_a_hook():
    assert not ToolApprovalService(repository=None, lambda_arn=HOOK).configured
    assert not ToolApprovalService(repository=FakeApprovalRepository(), lambda_arn="").configured
    assert service().configured


def test_an_unconfigured_service_has_no_patterns_and_no_questions():
    off = ToolApprovalService(repository=None, lambda_arn="")
    assert off.patterns(ARN) == []
    assert off.pending(SID, ARN) == []
    off.listen(SID, ARN, owner_sub="user-1", run_id="run")
    off.stop_listening(SID, run_id="run")
    off.deny_all_pending(SID, run_id="run")


def test_patterns_round_trip_per_harness():
    svc = service()
    assert svc.patterns(ARN) == []
    svc.set_patterns(ARN, ["@builtin", "@*/platform-tools___send_mail"])
    assert svc.patterns(ARN) == ["@builtin", "@*/platform-tools___send_mail"]
    assert svc.patterns(ARN + "-other") == []
    svc.clear_patterns(ARN)
    assert svc.patterns(ARN) == []


def test_listening_is_a_marker_that_lapses():
    repo, clock = FakeApprovalRepository(), Clock()
    svc = service(repo, clock=clock)
    svc.listen(SID, ARN, owner_sub="user-1", run_id="run", ttl_seconds=60)
    assert repo.rows[(f"SESSION#{SID}", "LISTENING")]["expires_at"] == 1_060
    assert repo.rows[(f"SESSION#{SID}", "LISTENING")]["harness_arn"] == ARN
    svc.stop_listening(SID, run_id="run")
    assert (f"SESSION#{SID}", "LISTENING") not in repo.rows


def test_a_pending_question_is_what_the_card_needs():
    repo = FakeApprovalRepository()
    ask(repo)
    ask(repo, call="tooluse_old", status="DENIED")
    assert service(repo).pending(SID, ARN) == [{
        "toolCallId": "tooluse_1", "toolName": "shell", "toolType": "builtin",
        "input": '{"command": "rm -rf build"}', "inputTruncated": False, "expiresAt": 1_870,
    }]


def test_a_question_past_its_deadline_is_no_longer_pending():
    repo, clock = FakeApprovalRepository(), Clock()
    ask(repo)
    clock.now = 1_870
    assert service(repo, clock=clock).pending(SID, ARN) == []


def test_allowing_once_answers_only_this_call():
    repo = FakeApprovalRepository()
    ask(repo)
    svc = service(repo)
    assert svc.outcome(SID, "tooluse_1") is None
    assert svc.decide(SID, "tooluse_1", "allow_once", "user-1") == "allowed"
    assert svc.outcome(SID, "tooluse_1") == "allowed"
    row = repo.rows[(f"SESSION#{SID}", "CALL#tooluse_1")]
    assert row["status"] == "ALLOWED" and row["decided_by"] == "user-1"
    assert (f"SESSION#{SID}", "GRANT#shell") not in repo.rows


def test_allowing_for_the_conversation_also_leaves_a_grant():
    repo = FakeApprovalRepository()
    ask(repo)
    svc = service(repo)
    assert svc.decide(SID, "tooluse_1", "allow_for_thread", "user-1") == "allowed_for_thread"
    assert svc.outcome(SID, "tooluse_1") == "allowed_for_thread"
    grant = repo.rows[(f"SESSION#{SID}", "GRANT#shell")]
    assert grant["harness_arn"] == ARN
    assert grant["expires_at"] > 1_000


def test_denying_is_recorded():
    repo = FakeApprovalRepository()
    ask(repo)
    svc = service(repo)
    assert svc.decide(SID, "tooluse_1", "deny", "user-1") == "denied"
    assert svc.outcome(SID, "tooluse_1") == "denied"


def test_a_second_decision_is_refused_and_changes_nothing():
    repo = FakeApprovalRepository()
    ask(repo)
    svc = service(repo)
    svc.decide(SID, "tooluse_1", "deny", "user-1")
    with pytest.raises(AlreadyDecided):
        svc.decide(SID, "tooluse_1", "allow_for_thread", "user-1")
    assert svc.outcome(SID, "tooluse_1") == "denied"
    assert (f"SESSION#{SID}", "GRANT#shell") not in repo.rows


def test_an_expired_question_cannot_be_answered():
    repo = FakeApprovalRepository()
    ask(repo, status="EXPIRED")
    svc = service(repo)
    assert svc.outcome(SID, "tooluse_1") == "expired"
    with pytest.raises(AlreadyDecided):
        svc.decide(SID, "tooluse_1", "allow_once", "user-1")


def test_a_question_nobody_asked_cannot_be_answered():
    with pytest.raises(NoSuchCall):
        service().decide(SID, "tooluse_nope", "allow_once", "user-1")
    assert service().outcome(SID, "tooluse_nope") is None


def test_an_unknown_decision_is_rejected_before_any_write():
    repo = FakeApprovalRepository()
    ask(repo)
    with pytest.raises(ValueError):
        service(repo).decide(SID, "tooluse_1", "maybe", "user-1")
    assert repo.rows[(f"SESSION#{SID}", "CALL#tooluse_1")]["status"] == "PENDING"


def test_the_tool_of_a_question_can_be_looked_up():
    repo = FakeApprovalRepository()
    ask(repo, tool="write")
    assert service(repo).tool_of(SID, "tooluse_1") == "write"
    assert service(repo).tool_of(SID, "tooluse_nope") is None


def test_stop_refuses_every_open_question_and_leaves_answers_alone():
    repo = FakeApprovalRepository()
    ask(repo, call="a")
    ask(repo, call="b", status="ALLOWED", scope="once")
    svc = service(repo)
    svc.deny_all_pending(SID, run_id="run")
    assert svc.outcome(SID, "a") == "denied"
    assert svc.outcome(SID, "b") == "allowed"


def test_open_questions_can_be_lapsed_when_the_turn_runs_out_of_time():
    repo = FakeApprovalRepository()
    ask(repo, call="a")
    ask(repo, call="b", status="ALLOWED", scope="once")
    svc = service(repo)
    svc.expire_pending(SID, run_id="run")
    assert svc.outcome(SID, "a") == "expired"
    assert svc.outcome(SID, "b") == "allowed"
    ToolApprovalService(repository=None, lambda_arn="").expire_pending(SID, run_id="run")


def test_the_table_client_gives_up_quickly():
    # A turn polls this table every second; the default (60 s reads, 10 tries)
    # would hold a poll for minutes when the table is unreachable.
    from repositories.approval_repository import ApprovalRepository
    config = ApprovalRepository("approvals", region_name="us-east-1").table.meta.client.meta.config
    assert config.connect_timeout <= 2 and config.read_timeout <= 2
    assert config.retries["total_max_attempts"] <= 2


def test_an_answer_after_the_deadline_runs_nothing_so_it_is_not_taken():
    # The hook has stopped waiting (or died): storing "allowed" — and a grant —
    # for a call that will never run would misreport what happened.
    repo, clock = FakeApprovalRepository(), Clock()
    ask(repo)
    clock.now = 1_870
    svc = service(repo, clock=clock)
    with pytest.raises(AlreadyDecided):
        svc.decide(SID, "tooluse_1", "allow_for_thread", "user-1")
    assert repo.rows[(f"SESSION#{SID}", "CALL#tooluse_1")]["status"] == "EXPIRED"
    assert (f"SESSION#{SID}", "GRANT#shell") not in repo.rows
    assert svc.outcome(SID, "tooluse_1") == "expired"


def test_looking_for_open_questions_does_not_fetch_the_ones_already_answered():
    # A long conversation holds every past question with its (up to 32 KB)
    # input; a turn looks once a second.
    repo = FakeApprovalRepository()
    for n in range(5):
        ask(repo, call=f"old_{n}", status="ALLOWED")
    ask(repo, call="open_1")
    svc = service(repo)
    repo.fetched = 0
    assert [c["toolCallId"] for c in svc.pending(SID, ARN)] == ["open_1"]
    assert repo.fetched == 1


def _wire(repository):
    """The parameters a repository sends, with DynamoDB stubbed out (the
    stubber answers before a request is built, so these are pre-wire values)."""
    from botocore.stub import Stubber
    client = repository.table.meta.client
    sent = []
    client.meta.events.register("provide-client-params.dynamodb", lambda params, **_: sent.append(dict(params)))
    stubber = Stubber(client)
    stubber.activate()
    return stubber, sent


@pytest.fixture
def real_repository(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test")
    from repositories.approval_repository import ApprovalRepository
    return ApprovalRepository("approvals", region_name="us-east-1")


def test_the_real_status_write_is_conditional_on_the_status_it_replaces(real_repository):
    stubber, sent = _wire(real_repository)
    stubber.add_response("update_item", {})
    assert real_repository.set_status_if("SESSION#s", "CALL#c", "PENDING", "ALLOWED", {"scope": "once"}) is True
    body = sent[0]
    assert body["ConditionExpression"] == "#s = :expected"
    assert body["ExpressionAttributeNames"]["#s"] == "status"
    assert body["ExpressionAttributeValues"][":expected"] == "PENDING"
    assert body["ExpressionAttributeValues"][":new"] == "ALLOWED"
    assert "scope" in body["ExpressionAttributeNames"].values()
    assert body["Key"] == {"pk": "SESSION#s", "sk": "CALL#c"}


def test_the_real_status_write_reports_a_lost_race_as_false(real_repository):
    stubber, _ = _wire(real_repository)
    stubber.add_client_error("update_item", "ConditionalCheckFailedException")
    assert real_repository.set_status_if("SESSION#s", "CALL#c", "PENDING", "DENIED") is False


def test_the_real_status_write_does_not_hide_other_failures(real_repository):
    from botocore.exceptions import ClientError
    stubber, _ = _wire(real_repository)
    stubber.add_client_error("update_item", "ProvisionedThroughputExceededException")
    with pytest.raises(ClientError):
        real_repository.set_status_if("SESSION#s", "CALL#c", "PENDING", "DENIED")


def test_the_real_query_for_open_questions_filters_in_the_table(real_repository):
    stubber, sent = _wire(real_repository)
    stubber.add_response("query", {"Items": []})
    assert real_repository.query("SESSION#s", "CALL#", status="PENDING") == []
    assert sent[0]["ConsistentRead"] is True
    from boto3.dynamodb.conditions import Attr
    assert sent[0]["FilterExpression"] == Attr("status").eq("PENDING")


def test_a_question_from_another_harness_is_not_shown_on_this_turn():
    """The hook binds each question to its harness; a row naming another one
    (or none, from before binding) never becomes a card on this conversation."""
    repo = FakeApprovalRepository()
    ask(repo, call="forged", harness_arn=ARN + "-other")
    ask(repo, call="unbound", harness_arn="")
    ask(repo, call="tooluse_1")
    assert [c["toolCallId"] for c in service(repo).pending(SID, ARN)] == ["tooluse_1"]


# --- only a question the turn's stream announced counts ---------------------------
#
# The hook Lambda can be invoked by whoever holds a harness role, with any
# sessionId. So a question row alone proves nothing: the server shows it, and
# takes an answer to it, only after the turn's own stream carried a tool call
# with that id (verify()).

def test_a_question_the_stream_has_not_announced_is_not_pending():
    repo = FakeApprovalRepository()
    ask(repo, call="forged", verified=False)
    svc = service(repo)
    assert svc.pending(SID, ARN) == []
    assert [c["toolCallId"] for c in svc.pending(SID, ARN, verified_only=False)] == ["forged"]


def test_verifying_marks_the_open_question():
    repo = FakeApprovalRepository()
    ask(repo, verified=False)
    svc = service(repo)
    assert svc.verify(SID, "tooluse_1", "user-1", run_id="run") is True
    assert repo.rows[(f"SESSION#{SID}", "CALL#tooluse_1")]["verified"] is True
    assert [c["toolCallId"] for c in svc.pending(SID, ARN)] == ["tooluse_1"]


def test_verifying_never_creates_or_reopens_a_question():
    repo = FakeApprovalRepository()
    ask(repo, call="done", status="DENIED", verified=False)
    svc = service(repo)
    assert svc.verify(SID, "never_asked", "user-1", run_id="run") is False
    assert svc.verify(SID, "done", "user-1", run_id="run") is False
    assert (f"SESSION#{SID}", "CALL#never_asked") not in repo.rows
    assert repo.rows[(f"SESSION#{SID}", "CALL#done")]["status"] == "DENIED"


def test_an_answer_to_an_unannounced_question_is_refused_as_unknown():
    repo = FakeApprovalRepository()
    ask(repo, call="forged", verified=False)
    with pytest.raises(NoSuchCall):
        service(repo).decide(SID, "forged", "allow_once", "user-1")
    assert repo.rows[(f"SESSION#{SID}", "CALL#forged")]["status"] == "PENDING"


def test_stopping_the_turn_still_closes_an_unverified_question():
    repo = FakeApprovalRepository()
    ask(repo, call="forged", verified=False)
    service(repo).deny_all_pending(SID, run_id="run")
    assert repo.rows[(f"SESSION#{SID}", "CALL#forged")]["status"] == "DENIED"


def test_a_verified_question_accepts_only_the_owner_whose_turn_verified_it():
    repo = FakeApprovalRepository()
    ask(repo)
    with pytest.raises(NoSuchCall):
        service(repo).decide(SID, "tooluse_1", "allow_for_thread", "new-owner")
    assert (f"SESSION#{SID}", "GRANT#shell") not in repo.rows


def test_delayed_listener_cleanup_and_old_stream_verification_spare_next_run():
    repo = FakeApprovalRepository()
    svc = service(repo)
    svc.listen(SID, ARN, owner_sub="owner", run_id="next")
    svc.stop_listening(SID, run_id="old")
    assert repo.get(f"SESSION#{SID}", "LISTENING")["run_id"] == "next"
    ask(repo, run_id="next", verified=False)
    assert not svc.verify(SID, "tooluse_1", "owner", run_id="old")
    assert svc.pending(SID, ARN, verified_only=False, run_id="old") == []
    assert svc.verify(SID, "tooluse_1", "owner", run_id="next")
