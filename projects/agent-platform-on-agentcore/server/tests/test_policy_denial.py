"""Telling a policy denial apart from an ordinary tool failure, and whose team a turn is."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from services.policy_denial import is_policy_denial, resolve_turn_team  # noqa: E402


def test_denials_are_recognised_in_text_and_structured_results():
    assert is_policy_denial("Error: tool call denied by policy (authorization_decision=DENY)")
    assert is_policy_denial({"error": "AccessDeniedException: not authorized by gateway policy"})
    assert is_policy_denial([{"text": "Policy engine returned DENY for bap-platform-tools___lookup_salary"}])
    # Live, 2026-10-10 (bap, ENFORCE): the harness tool result for approve_expense
    # amount=25000, and the gateway's own JSON-RPC error for a call with no permit.
    assert is_policy_denial("Tool execution failed: Tool Execution Denied: Tool call not allowed due to policy enforcement [No policy applies to the request (denied by default).]")
    assert is_policy_denial({"code": -32002, "message": "Tool Execution Denied: Tool call not allowed due to policy enforcement [No policy applies to the request (denied by default).]"})


def test_ordinary_failures_are_not_denials():
    assert not is_policy_denial({"error": "Cannot divide by zero."})
    assert not is_policy_denial("Unknown tool: foo")
    assert not is_policy_denial("The policy document was summarised")   # 'policy' alone is not enough
    assert not is_policy_denial(None)
    # "unauthorized" is a denial word; without a policy word it is an authn
    # failure, not a policy denial (the old "authoriz" marker matched it twice).
    assert not is_policy_denial("401 Unauthorized")
    assert not is_policy_denial({"error": "HTTP 401 Unauthorized: missing authorization header"})
    assert not is_policy_denial("Request forbidden: AccessDenied for s3:GetObject")


def test_turn_team_prefers_the_record_team_the_caller_belongs_to():
    assert resolve_turn_team(["hr", "finance"], "finance") == "finance"
    assert resolve_turn_team(["hr"], "finance") == "hr"        # not a member: their own team
    assert resolve_turn_team(["hr"], None) == "hr"
    assert resolve_turn_team([], "finance") is None             # admin / teamless: unattributed
    assert resolve_turn_team([], None) is None


DENIAL = "Tool execution failed: Tool Execution Denied: Tool call not allowed due to policy enforcement [No policy applies to the request (denied by default).]"


def test_undeclared_team_groups_are_not_attributed():
    # Final review M5: a `team:` group no team row declares got a TEAMS#
    # row that no panel renders, and the turn vanished from "unattributed" too.
    assert resolve_turn_team(["legacy", "hr"], None, {"hr", "finance"}) == "hr"
    assert resolve_turn_team(["legacy"], "legacy", {"hr"}) is None
    assert resolve_turn_team(["legacy"], None) == "legacy"   # no declared set: unchanged


def test_a_denial_streamed_over_several_deltas_is_recorded_once():
    # Final review I7: the harness adapter re-emits a tool result per delta with
    # the accumulated text and status="error", so once the prefix matched every
    # later delta of the same result counted the denial again.
    import asyncio

    from models.common import StreamRequest
    from services.streaming_service import StreamingService
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from test_failed_tool_calls_are_marked import STOP, TOOL_TURN, VALUES, ScriptedClient, StubThreadService

    class Usage:
        configured = True

        def __init__(self):
            self.denials = []

        def record_turn(self, **kwargs):
            pass

        def record_policy_denial(self, **kwargs):
            self.denials.append(kwargs)

    deltas = [DENIAL[:60] + DENIAL[60:i] for i in (100, 130, len(DENIAL))]
    events = TOOL_TURN + [
        {"event": {"toolResult": {"toolUseId": "tu-1", "result": text, "status": "error"}}}
        for text in deltas
    ] + [STOP]
    usage = Usage()
    client = ScriptedClient(events)
    service = StreamingService(thread_service=StubThreadService(), agentcore_client=client, usage_service=usage)
    service._get_agent_client = lambda config=None: client

    async def scenario():
        response = await service.stream_thread_execution("t-1", StreamRequest(values=VALUES))
        async for _ in response.body_iterator:
            pass

    asyncio.run(scenario())
    assert [is_policy_denial(t) for t in deltas] == [True, True, True]
    assert len(usage.denials) == 1 and usage.denials[0]["tool_name"] == "calculate"


# --- identity gate refusals --------------------------------------------------------

from services.policy_denial import identity_denial  # noqa: E402

GATE_TEXT = "[identity-gate:tool_not_allowed] 권한 확인: 이 사용자의 팀에 허용되지 않은 도구입니다."


def test_a_gate_refusal_is_recognised_by_its_tag():
    assert identity_denial(GATE_TEXT) == "tool_not_allowed"
    assert identity_denial({"content": [{"text": "[identity-gate:no_pass] 권한 확인: ..."}]}) == "no_pass"
    assert identity_denial([{"text": "Tool execution failed: " + GATE_TEXT}]) == "tool_not_allowed"


def test_a_missing_write_grant_is_recognised():
    text = "[identity-gate:grant_required] 권한 확인: 상태를 바꾸는 도구라 승인된 권한이 필요합니다."
    assert identity_denial(text) == "grant_required"


def test_a_cedar_refusal_and_an_ordinary_error_are_not_gate_refusals():
    assert identity_denial(DENIAL) is None
    assert identity_denial({"error": "Cannot divide by zero."}) is None
    assert identity_denial(None) is None and identity_denial("") is None
    # And the gate's own text is not mistaken for a Cedar denial.
    assert not is_policy_denial(GATE_TEXT)


def test_an_unknown_code_in_the_tag_is_not_trusted():
    assert identity_denial("[identity-gate:<script>] x") is None
    assert identity_denial("[identity-gate:made_up] x") is None


def _stream_denials(result, status="error"):
    import asyncio

    from models.common import StreamRequest
    from services.streaming_service import StreamingService
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from test_failed_tool_calls_are_marked import STOP, TOOL_TURN, VALUES, ScriptedClient, StubThreadService

    class Usage:
        configured = True

        def __init__(self):
            self.denials = []

        def record_turn(self, **kwargs):
            pass

        def record_policy_denial(self, **kwargs):
            self.denials.append(kwargs)

    events = TOOL_TURN + [
        {"event": {"toolResult": {"toolUseId": "tu-1", "result": result, "status": status}}},
        {"event": {"toolResult": {"toolUseId": "tu-1", "result": result, "status": status}}},
        STOP,
    ]
    usage = Usage()
    client = ScriptedClient(events)
    service = StreamingService(thread_service=StubThreadService(), agentcore_client=client, usage_service=usage)
    service._get_agent_client = lambda config=None: client

    async def scenario():
        response = await service.stream_thread_execution("t-1", StreamRequest(values=VALUES))
        async for _ in response.body_iterator:
            pass

    asyncio.run(scenario())
    return usage.denials


def test_a_gate_refusal_in_the_stream_is_recorded_once_with_its_reason():
    (denial,) = _stream_denials([{"text": GATE_TEXT}])
    assert (denial["kind"], denial["reason"], denial["tool_name"]) == ("identity", "tool_not_allowed", "calculate")


def test_a_gate_refusal_is_recorded_whatever_status_the_agent_gave_the_result():
    (denial,) = _stream_denials([{"text": GATE_TEXT}], status="success")
    assert denial["kind"] == "identity"


def test_a_cedar_refusal_is_still_recorded_as_a_policy_denial():
    (denial,) = _stream_denials(DENIAL)
    assert denial.get("kind", "policy") == "policy" and not denial.get("reason")


# --- deferred minors ----------------------------------------------------------

def test_a_tag_quoted_inside_other_text_is_not_a_refusal():
    """A web page or a document that mentions the tag is not the gate speaking."""
    page = "Docs: when refused, the tool returns\n[identity-gate:no_pass] 권한 확인: ... as its error."
    assert identity_denial(page) is None
    assert identity_denial({"content": [{"text": "검색 결과 1\n" + GATE_TEXT}]}) is None
    assert identity_denial("[identity-gate:no_pass] something else") is None
    # A short error prefix on the same line is still the gate.
    assert identity_denial("Error: " + GATE_TEXT) == "tool_not_allowed"
