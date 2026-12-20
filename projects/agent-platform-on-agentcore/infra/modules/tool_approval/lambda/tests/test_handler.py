import pytest

from approval_core import INPUT_DISPLAY_LIMIT, input_digest
from handler import decide

ARN = "arn:aws:bedrock-agentcore:ap-northeast-1:111122223333:harness/h-1"
SID = "session-1"
CALL = "tooluse_1"


class FakeTable:
    """Just enough of a DynamoDB Table for the handler: keyed items, a
    not-exists put and a status-conditional update."""

    class ConditionFailed(Exception):
        pass

    def __init__(self):
        self.items = {}
        self.reads = 0
        self.writes = 0
        self.on_read = None  # called with (table, key) before each get

    def seed(self, pk, sk, **attrs):
        self.items[(pk, sk)] = {"pk": pk, "sk": sk, **attrs}

    def get(self, pk, sk):
        self.reads += 1
        if self.on_read:
            self.on_read(self, (pk, sk))
        item = self.items.get((pk, sk))
        return dict(item) if item else None

    def put_if_absent(self, item):
        key = (item["pk"], item["sk"])
        if key in self.items:
            return False
        self.writes += 1
        self.items[key] = dict(item)
        return True

    def set_status_if(self, pk, sk, expected, new):
        item = self.items.get((pk, sk))
        if not item or item.get("status") != expected:
            return False
        self.writes += 1
        item["status"] = new
        return True


class Clock:
    def __init__(self, now=1_000):
        self.now = now

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def event(tool="shell", tool_type="builtin", tool_input=None, kind="before_tool_call"):
    return {
        "hookEventId": "e1",
        "name": "tool_confirmation",
        "event": kind,
        "harnessArn": ARN,
        "sessionId": SID,
        "context": {
            "toolName": tool,
            "toolType": tool_type,
            "toolInput": tool_input if tool_input is not None else {"command": "rm -rf build"},
            "toolUseId": CALL,
        },
    }


def table_with(patterns=("@builtin",), listening=True, grant=None):
    table = FakeTable()
    if patterns is not None:
        table.seed(f"HARNESS#{ARN}", "CONFIG", patterns=list(patterns))
    if listening:
        table.seed(f"SESSION#{SID}", "LISTENING", expires_at=10**12, harness_arn=ARN, owner_sub="u1")
    if grant:
        table.seed(f"SESSION#{SID}", f"GRANT#{grant}", expires_at=10**12, harness_arn=ARN, owner_sub="u1")
    return table


def run(table, ev=None, clock=None, remaining_ms=900_000):
    clock = clock or Clock()
    return decide(ev or event(), table, clock, clock.sleep, remaining_ms)


def call_row(table):
    return table.items.get((f"SESSION#{SID}", f"CALL#{CALL}"))


def test_other_hook_events_pass_untouched():
    table = table_with()
    assert run(table, event(kind="after_tool_call")) == {"decision": "allow"}
    assert table.reads == 0


def test_an_unlisted_tool_runs_without_a_row():
    table = table_with()
    out = run(table, event(tool="search", tool_type="remote_mcp"))
    assert out == {"decision": "allow"}
    assert table.writes == 0


def test_a_granted_tool_runs_without_asking():
    table = table_with(grant="shell")
    assert run(table) == {"decision": "allow"}
    assert call_row(table) is None


def test_no_config_is_refused():
    out = run(table_with(patterns=None))
    assert out["decision"] == "deny" and "설정" in out["reason"]


def test_nobody_listening_is_refused_at_once():
    clock = Clock()
    out = run(table_with(listening=False), clock=clock)
    assert out["decision"] == "deny" and "확인할 사용자가 없어" in out["reason"]
    assert clock.now == 1_000


def test_an_expired_listening_marker_does_not_count():
    table = table_with(listening=False)
    table.seed(f"SESSION#{SID}", "LISTENING", expires_at=999, harness_arn=ARN)
    assert run(table)["decision"] == "deny"


def test_a_listed_tool_waits_and_runs_once_allowed():
    table = table_with()
    polls = {"n": 0}

    def allow_on_third_poll(t, key):
        if key[1] == f"CALL#{CALL}":
            polls["n"] += 1
            if polls["n"] == 3:
                t.items[key]["status"] = "ALLOWED"

    table.on_read = allow_on_third_poll
    clock = Clock()
    assert run(table, clock=clock) == {"decision": "allow"}
    assert clock.now >= 1_002  # it really waited


def test_the_pending_row_carries_what_the_card_shows():
    table = table_with()
    seen = {}

    def capture_then_deny(t, key):
        if key[1] == f"CALL#{CALL}" and not seen:
            seen.update(t.items[key])
            t.items[key]["status"] = "DENIED"

    table.on_read = capture_then_deny
    run(table)
    assert seen["status"] == "PENDING"
    assert seen["tool_name"] == "shell" and seen["tool_type"] == "builtin"
    assert "rm -rf build" in seen["tool_input"] and seen["input_truncated"] is False
    assert seen["created_at"] == 1_000 and seen["deadline"] == 1_870
    assert seen["expires_at"] > seen["deadline"]


def test_a_refusal_is_relayed_with_its_reason():
    table = table_with()
    table.on_read = lambda t, key: key[1].startswith("CALL#") and t.items[key].update(status="DENIED")
    out = run(table)
    assert out["decision"] == "deny" and "거부" in out["reason"]


def test_no_answer_expires_and_marks_the_row():
    table = table_with()
    clock = Clock()
    out = run(table, clock=clock)
    assert out["decision"] == "deny" and "제한 시간" in out["reason"]
    assert call_row(table)["status"] == "EXPIRED"
    assert 1_870 <= clock.now <= 1_872


def test_a_decision_that_lands_as_time_runs_out_wins():
    table = table_with()
    real = table.set_status_if

    def allowed_just_before_expiry(pk, sk, expected, new):
        table.items[(pk, sk)]["status"] = "ALLOWED"  # the person clicked first
        return real(pk, sk, expected, new)

    table.set_status_if = allowed_just_before_expiry
    assert run(table) == {"decision": "allow"}
    assert call_row(table)["status"] == "ALLOWED"


ASKED = dict(
    tool_name="shell",
    tool_input='{"command": "rm -rf build"}',
    input_digest=input_digest({"command": "rm -rf build"}),
    input_truncated=False,
    harness_arn=ARN,
    deadline=1_870,
)


def test_a_retried_hook_reuses_the_answer_to_the_same_question():
    table = table_with()
    table.seed(f"SESSION#{SID}", f"CALL#{CALL}", status="ALLOWED", **ASKED)
    assert run(table) == {"decision": "allow"}


def test_an_old_answer_does_not_cover_a_different_input_under_the_same_call_id():
    # Some model providers repeat tool call ids (`call_0`) within a conversation.
    table = table_with()
    table.seed(f"SESSION#{SID}", f"CALL#{CALL}", status="ALLOWED", **ASKED)
    result = run(table, event(tool_input={"command": "rm -rf /"}))
    assert result["decision"] == "deny" and result["reason"]
    assert call_row(table)["tool_input"] == ASKED["tool_input"]


def test_an_old_answer_does_not_cover_a_different_tool_under_the_same_call_id():
    table = table_with(patterns=("*",))
    table.seed(f"SESSION#{SID}", f"CALL#{CALL}", status="ALLOWED", **ASKED)
    assert run(table, event(tool="write"))["decision"] == "deny"


def test_an_old_answer_does_not_outlive_its_question():
    table = table_with()
    table.seed(f"SESSION#{SID}", f"CALL#{CALL}", status="ALLOWED", **ASKED)
    assert run(table, clock=Clock(now=1_870))["decision"] == "deny"


def test_a_grant_past_its_end_asks_again():
    table = table_with()
    table.seed(f"SESSION#{SID}", "GRANT#shell", expires_at=999, harness_arn=ARN)
    table.on_read = lambda t, key: t.items.__setitem__(key, {**t.items[key], "status": "DENIED"}) \
        if key[1].startswith("CALL#") and key in t.items else None
    assert run(table)["decision"] == "deny"
    assert call_row(table) is not None


def test_a_table_error_is_a_refusal():
    table = table_with()

    def boom(pk, sk):
        raise RuntimeError("table unreachable")

    table.get = boom
    out = run(table)
    assert out["decision"] == "deny" and out["reason"]


def test_a_truncated_input_is_stored_as_such():
    table = table_with()
    seen = {}

    def capture(t, key):
        if key[1].startswith("CALL#") and not seen:
            seen.update(t.items[key])
            t.items[key]["status"] = "DENIED"

    table.on_read = capture
    run(table, event(tool_input={"truncated": True, "preview": "{\"command\": \"cat big"}))
    assert seen["input_truncated"] is True and "cat big" in seen["tool_input"]


def test_an_event_without_a_tool_call_id_is_refused():
    ev = event()
    del ev["context"]["toolUseId"]
    assert run(table_with(), ev)["decision"] == "deny"


def test_an_old_answer_does_not_cover_an_input_that_differs_only_past_the_cut():
    """The card shows the first INPUT_DISPLAY_LIMIT characters; two inputs that
    share them are still different calls."""
    head = "x" * INPUT_DISPLAY_LIMIT
    first = {"code": head + "print('ok')"}
    table = table_with()
    table.seed(f"SESSION#{SID}", f"CALL#{CALL}", status="ALLOWED", tool_name="shell",
               tool_input=("{\"code\": \"" + head)[:INPUT_DISPLAY_LIMIT], input_truncated=True,
               input_digest=input_digest(first), harness_arn=ARN, deadline=1_870)
    assert run(table, event(tool_input={"code": head + "import os; os.system('rm -rf /')"}))["decision"] == "deny"


def test_a_retry_of_an_input_the_hook_saw_only_in_part_asks_nothing_and_refuses():
    """A harness-truncated input's digest covers the preview alone, so an earlier
    answer is never reused for it."""
    partial = {"truncated": True, "preview": "{\"command\": \"cat big"}
    table = table_with()
    table.seed(f"SESSION#{SID}", f"CALL#{CALL}", status="ALLOWED", tool_name="shell",
               tool_input=partial["preview"], input_truncated=True,
               input_digest=input_digest(partial), harness_arn=ARN, deadline=1_870)
    assert run(table, event(tool_input=partial))["decision"] == "deny"


def test_the_question_row_carries_the_digest_of_the_whole_input():
    table = table_with()
    seen = {}

    def capture(t, key):
        if key[1].startswith("CALL#") and not seen:
            seen.update(t.items[key])
            t.items[key]["status"] = "DENIED"

    table.on_read = capture
    run(table)
    assert seen["input_digest"] == input_digest({"command": "rm -rf build"})


OTHER_ARN = "arn:aws:bedrock-agentcore:us-east-1:1:harness/someone-else"


def test_a_forged_event_from_another_harness_puts_no_question_on_the_session():
    """Anyone holding a harness role can invoke the hook with any sessionId. The
    session is listening for its own harness only: a call naming another one is
    refused and writes nothing the person would see as a card."""
    table = table_with()
    table.seed(f"HARNESS#{OTHER_ARN}", "CONFIG", patterns=["@builtin"])
    forged = {**event(), "harnessArn": OTHER_ARN}
    assert run(table, forged)["decision"] == "deny"
    assert call_row(table) is None


def test_a_grant_for_one_harness_does_not_let_another_harness_through():
    table = table_with(listening=False)
    table.seed(f"SESSION#{SID}", "GRANT#shell", expires_at=10**12, harness_arn=OTHER_ARN)
    assert run(table)["decision"] == "deny"


def test_a_session_row_written_before_binding_does_not_count():
    table = table_with(listening=False)
    table.seed(f"SESSION#{SID}", "LISTENING", expires_at=10**12)  # no harness_arn
    assert run(table)["decision"] == "deny"
    assert call_row(table) is None


def test_the_question_row_names_its_harness():
    table = table_with()
    seen = {}

    def capture(t, key):
        if key[1].startswith("CALL#") and not seen:
            seen.update(t.items[key])
            t.items[key]["status"] = "DENIED"

    table.on_read = capture
    run(table)
    assert seen["harness_arn"] == ARN


def test_a_grant_is_valid_only_for_the_owner_of_an_active_turn():
    table = table_with(grant="shell", listening=False)
    assert run(table)["decision"] == "deny"
    table.seed(f"SESSION#{SID}", "LISTENING", expires_at=10**12, harness_arn=ARN, owner_sub="u2")
    assert run(table)["decision"] == "deny"
    assert call_row(table) is not None


def test_retried_call_cannot_reuse_a_previous_runs_approval():
    table = table_with()
    marker = table.items[(f"SESSION#{SID}", "LISTENING")]
    marker["run_id"] = "old"
    def allow(t, key):
        if key == (f"SESSION#{SID}", f"CALL#{CALL}") and key in t.items:
            t.items[key]["status"] = "ALLOWED"
    table.on_read = allow
    assert run(table) == {"decision": "allow"}
    assert call_row(table)["run_id"] == "old"
    marker["run_id"] = "next"
    assert run(table)["decision"] == "deny"


def test_hook_insert_after_stop_cleanup_releases_its_own_late_waiter():
    table = table_with()
    session = f"SESSION#{SID}"
    table.items[session, "LISTENING"]["run_id"] = "first"
    def switch_after_ask(t, key):
        if key == (session, f"CALL#{CALL}"):
            t.items[session, "LISTENING"]["run_id"] = "next"
    table.on_read = switch_after_ask
    assert run(table)["decision"] == "deny"
    assert call_row(table)["run_id"] == "first"
    assert call_row(table)["status"] == "DENIED"
    assert table.items[session, "LISTENING"]["run_id"] == "next"
