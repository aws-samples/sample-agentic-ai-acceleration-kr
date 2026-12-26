import pytest

import gate_core as g
from samples import CONTEXT, HARNESS, _req, _row


def caller_of(request):
    return g.caller_of(request, CONTEXT.invoked_function_arn)


def test_the_runtime_sends_headers_and_the_harness_sends_baggage():
    c = caller_of(_req({"x-agent-session-scope": "S1", "X-PLATFORM-PASS": "K"}))
    assert (c.role_name, c.session_id, c.pass_key, c.harness_id, c.gateway_id) == ("bap-harness-dx", "S1", "K", "", "gw-abc123")
    c = caller_of(_req(HARNESS))
    assert (c.session_id, c.pass_key, c.harness_id) == ("S1", "K", "h-1")


def test_a_header_wins_over_baggage():
    c = caller_of(_req({"X-Agent-Session-Scope": "S1", "baggage": "session.id=OTHER,platform.pass=K"}))
    assert c.session_id == "S1"


def test_baggage_with_spaces_encoding_properties_and_equals():
    b = g.parse_baggage(" session.id = S1 ;prop=1, platform.pass=a%3Db , k=v=w ,,broken")
    assert b["session.id"] == "S1" and b["platform.pass"] == "a=b" and b["k"] == "v=w"


def test_baggage_naming_a_key_twice_keeps_the_first():
    assert g.parse_baggage("session.id=A,session.id=B")["session.id"] == "A"


def test_a_pass_that_matches_lets_the_call_through():
    assert g.judge(_row(), caller_of(_req(HARNESS)), "t___echo", 150) == ""


def test_each_mismatch_has_its_own_reason():
    c = caller_of(_req(HARNESS))
    assert g.judge(None, c, "t___echo", 150) == "no_pass"
    assert g.judge(_row(), caller_of(_req({"baggage": "platform.pass=K"})), "t___echo", 150) == "no_pass"
    assert g.judge(_row(), c, "t___echo", 200) == "expired"
    assert g.judge(_row(key_hash=g.key_hash("X")), c, "t___echo", 150) == "bad_key"
    assert g.judge(_row(principal_role="bap-agent-runtime"), c, "t___echo", 150) == "wrong_caller"
    assert g.judge(_row(agent={"kind": "harness", "id": "h-2"}), c, "t___echo", 150) == "wrong_caller"
    assert g.judge(_row(gateways=["gw-other"]), c, "t___echo", 150) == "gateway_not_allowed"
    assert g.judge(_row(), c, "t___secret", 150) == "tool_not_allowed"


def test_a_missing_key_is_a_bad_key_not_a_pass():
    assert g.judge(_row(), caller_of(_req({"baggage": "session.id=S1"})), "t___echo", 150) == "bad_key"


def test_harness_pass_requires_its_harness_id():
    caller = caller_of(_req({"baggage": "session.id=S1,platform.pass=K"}))
    assert g.judge(_row(), caller, "t___echo", 150) == "wrong_caller"


def test_role_must_be_present_and_in_the_platform_account():
    foreign = caller_of(_req(HARNESS, principal="arn:aws:sts::2:assumed-role/bap-harness-dx/session"))
    assert g.judge(_row(), foreign, "t___echo", 150) == "wrong_caller"
    missing = caller_of(_req(HARNESS, principal=""))
    assert g.judge(_row(principal_role=""), missing, "t___echo", 150) == "wrong_caller"


def test_only_a_tools_call_is_judged():
    assert g.tool_call(_req()) == "t___echo"
    assert g.tool_call(_req(body={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})) is None


def test_a_body_that_is_not_one_call_is_malformed():
    for body in ("{}", [{"method": "tools/call"}], {"method": "tools/call"}, {"method": "tools/call", "params": {"name": 3}}):
        with pytest.raises(g.MalformedCall):
            g.tool_call(_req(body=body))


def test_a_refusal_is_a_tool_error_the_person_can_read():
    out = g.deny_response(_req(), "tool_not_allowed")
    result = out["mcp"]["transformedGatewayResponse"]["body"]["result"]
    assert out["interceptorOutputVersion"] == "1.0" and result["isError"] is True
    assert result["content"][0]["text"].startswith("[identity-gate:tool_not_allowed] 권한 확인: ")
    assert out["mcp"]["transformedGatewayResponse"]["body"]["id"] == 7


def test_the_log_line_names_the_person_and_never_the_arguments_or_the_key():
    line = g.log_line("deny", "tool_not_allowed", "enforce", _row(), caller_of(_req(HARNESS)), "t___secret", "2026-12-13T00:00:00Z", "rid")
    assert line["sub"] == "u1" and line["teams"] == ["dx"] and line["agent_id"] == "h-1" and line["gateway"] == "gw-abc123"
    assert "hi" not in str(line) and "K" not in line.values() and "email" not in line


def test_a_refusal_without_a_pass_still_names_the_caller_and_session():
    line = g.log_line("deny", "no_pass", "enforce", None, caller_of(_req(HARNESS)), "t___echo", "t", "rid")
    assert line["sub"] == "" and line["caller_role"] == "bap-harness-dx" and line["session"] == "S1"


# --- final review -------------------------------------------------------------

def test_the_role_name_of_an_assumed_role_is_the_role_not_the_session():
    from samples import _req
    caller = caller_of(_req(principal="arn:aws:sts::1:assumed-role/bap-agent-runtime/some-session"))
    assert caller.role_name == "bap-agent-runtime"


def test_a_principal_that_is_not_a_role_has_no_role_name():
    from samples import _req
    for arn in ("arn:aws:iam::1:user/bap-agent-runtime", "arn:aws:iam::1:root", "bap-agent-runtime", None, 7):
        assert caller_of(_req(principal=arn)).role_name == "", arn
    assert caller_of(_req(principal="arn:aws:iam::1:role/bap/teams/bap-harness-dx")).role_name == "bap-harness-dx"


def test_tool_allowlist_is_scoped_to_its_gateway_and_fails_closed_on_old_passes():
    caller = caller_of(_req(HARNESS))
    row = _row(tool_grants={caller.gateway_id: ["t___echo"]})
    assert g.judge(row, caller, "t___echo", 150) == ""
    assert g.judge(row, caller, "t___new", 150) == "tool_not_allowed"
    assert g.judge(_row(tool_grants={caller.gateway_id: []}), caller, "t___echo", 150) == "tool_not_allowed"
    assert g.judge(_row(tool_grants={"other": []}), caller, "t___echo", 150) == ""
    del row["tool_grants"]
    assert g.judge(row, caller, "t___echo", 150) == "tool_not_allowed"


def test_write_tool_without_a_grant_is_grant_required():
    caller = caller_of(_req(HARNESS))
    row = _row(tool_grants={caller.gateway_id: ["t___read"]}, grant_required=["t___w"])
    assert g.judge(row, caller, "t___w", 150) == "grant_required"
    # A tool the pass does not flag as write-gated is a plain allow-list miss.
    assert g.judge(row, caller, "t___other", 150) == "tool_not_allowed"
    # A granted write tool is in the allow-list and passes.
    granted = _row(tool_grants={caller.gateway_id: ["t___read", "t___w"]}, grant_required=["t___w"])
    assert g.judge(granted, caller, "t___w", 150) == ""


def test_pass_without_the_field_judges_as_before():
    caller = caller_of(_req(HARNESS))
    assert g.judge(_row(tool_grants={caller.gateway_id: ["t___read"]}), caller, "t___w", 150) == "tool_not_allowed"


def test_a_grant_required_value_that_is_not_a_list_is_absent():
    caller = caller_of(_req(HARNESS))
    for bad in (None, "t___w", {"t___w": True}, 7):
        row = _row(tool_grants={caller.gateway_id: ["t___read"]}, grant_required=bad)
        assert g.judge(row, caller, "t___w", 150) == "tool_not_allowed", bad


def test_grant_required_has_its_own_sentence():
    assert "권한을 요청" in g.REASONS["grant_required"]
