"""The built-in tools gateway runs the identity gate inside its own interceptor.

A gateway takes one REQUEST interceptor and this one already has the sandbox
labeller, so the labeller runs the gate first (infra/modules/identity_gate/lambda)
and only labels a call the gate let through.
"""
import io
import hashlib
import json
import os
import sys
import zipfile
from types import SimpleNamespace

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
GATE_DIR = os.path.join(os.path.dirname(ROOT), "modules", "identity_gate", "lambda")
sys.path.insert(0, ROOT)
sys.path.append(GATE_DIR)

import deploy  # noqa: E402
import gate_core  # noqa: E402
from interceptor import handler  # noqa: E402

CONTEXT = SimpleNamespace(invoked_function_arn="arn:aws:lambda:us-west-2:1:function:builtin")
PRINCIPAL = "arn:aws:iam::1:role/bap-agent-runtime"


def _event(tool="builtin-tools___execute_code", headers=None):
    return {"interceptorInputVersion": "1.0", "mcp": {"gatewayRequest": {
        "headers": {"Host": "gw-builtin.gateway.bedrock-agentcore.ap-northeast-1.amazonaws.com",
                    "X-Agent-Session-Scope": "S1", "X-Platform-Pass": "K", **(headers or {})},
        "context": {"identity": {"awsPrincipalArn": PRINCIPAL}},
        "body": {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                 "params": {"name": tool, "arguments": {"code": "1+1", "session": "someone-else"}}},
    }}}


def _row(**over):
    row = {"sub": "u1", "idp": "cognito", "teams": [], "admin": False, "key_hash": gate_core.key_hash("K"),
           "principal_role": "bap-agent-runtime", "agent": {"kind": "runtime", "id": "r-1"},
           "gateways": ["gw-builtin"], "tool_grants": {}, "denied_tools": [], "thread_id": "th", "turn_id": "tu",
           "issued_at": 0, "expires_at": 2**40}
    row.update(over)
    return row


@pytest.fixture
def gated(monkeypatch):
    def configure(mode, row):
        monkeypatch.setattr(handler, "_gate_settings", lambda: {"mode": mode, "pass_table": "t"} if mode else {})
        monkeypatch.setattr(handler, "_pass_reader", lambda settings: (lambda session_id: row))
        monkeypatch.setattr(handler, "_emit", lambda line: None)
    return configure


def test_the_gate_runs_before_the_sandbox_label_and_a_refusal_skips_it(gated):
    gated("enforce", None)
    out = handler.lambda_handler(_event(), CONTEXT)
    text = out["mcp"]["transformedGatewayResponse"]["body"]["result"]["content"][0]["text"]
    assert text.startswith("[identity-gate:no_pass]")
    assert "transformedGatewayRequest" not in out["mcp"]


def test_a_call_the_gate_lets_through_is_labelled_as_before(gated):
    gated("enforce", _row())
    out = handler.lambda_handler(_event(), CONTEXT)
    arguments = out["mcp"]["transformedGatewayRequest"]["body"]["params"]["arguments"]
    assert arguments["__session"].startswith("bap-agent-runtime-") and "session" not in arguments


def test_log_only_labels_the_call_even_without_a_pass(gated):
    gated("log_only", None)
    out = handler.lambda_handler(_event(), CONTEXT)
    assert "__session" in out["mcp"]["transformedGatewayRequest"]["body"]["params"]["arguments"]


def test_harness_sandboxes_are_scoped_to_the_session_checked_by_the_gate(gated):
    gated("enforce", _row(agent={"kind": "harness", "id": "h1"}))
    labels = []
    for session in ("conversation-one", "conversation-two"):
        event = _event()
        headers = event["mcp"]["gatewayRequest"]["headers"]
        del headers["X-Agent-Session-Scope"]
        headers["baggage"] = f"harness.id=h1,session.id={session},platform.pass=K"
        out = handler.lambda_handler(event, CONTEXT)
        label = out["mcp"]["transformedGatewayRequest"]["body"]["params"]["arguments"]["__session"]
        assert session in label
        labels.append(label)
    assert labels[0] != labels[1]


def test_with_the_gate_off_the_interceptor_behaves_as_before(gated, monkeypatch):
    gated(None, None)
    monkeypatch.setattr(handler, "_pass_reader", lambda settings: pytest.fail("the gate must not run"))
    out = handler.lambda_handler(_event(), CONTEXT)
    assert "__session" in out["mcp"]["transformedGatewayRequest"]["body"]["params"]["arguments"]


@pytest.mark.parametrize("mode", [None, "enforce"])
def test_a_screenshot_without_arguments_gets_the_harness_session_scope(gated, mode):
    gated(mode, _row(agent={"kind": "harness", "id": "h1"}))
    event = _event(tool="builtin-tools___browser_screenshot")
    request = event["mcp"]["gatewayRequest"]
    del request["headers"]["X-Agent-Session-Scope"]
    request["headers"]["baggage"] = "harness.id=h1,session.id=conversation"
    del request["body"]["params"]["arguments"]
    out = handler.lambda_handler(event, CONTEXT)
    args = out["mcp"]["transformedGatewayRequest"]["body"]["params"]["arguments"]
    assert args["__capture_scope"] == hashlib.sha256(b"conversation").hexdigest()
    assert "conversation" in args["__session"]


def test_a_gate_that_cannot_start_refuses_under_enforce_and_passes_under_log_only(gated, monkeypatch):
    def broken(settings):
        raise RuntimeError("no table")

    gated("enforce", None)
    monkeypatch.setattr(handler, "_pass_reader", broken)
    out = handler.lambda_handler(_event(), CONTEXT)
    assert "[identity-gate:error]" in json.dumps(out, ensure_ascii=False)
    gated("log_only", None)
    monkeypatch.setattr(handler, "_pass_reader", broken)
    assert "transformedGatewayRequest" in handler.lambda_handler(_event(), CONTEXT)["mcp"]


# --- deploy.py --------------------------------------------------------------------

def test_deploy_refuses_a_jwt_gateway_with_the_gate_on():
    for mode in ("log_only", "enforce"):
        with pytest.raises(SystemExit) as exc:
            deploy.gate_settings(mode, "bap-turn-passes", cognito=("pool", "client"), shared_sessions=False)
        assert "CUSTOM_JWT" in str(exc.value) and "--identity-gate-mode" in str(exc.value)
    assert deploy.gate_settings("off", "", cognito=("pool", "client"), shared_sessions=False) is None


def test_deploy_wants_the_pass_table_and_the_interceptor_with_the_gate_on():
    with pytest.raises(SystemExit) as exc:
        deploy.gate_settings("enforce", "", cognito=None, shared_sessions=False)
    assert "--pass-table" in str(exc.value)
    with pytest.raises(SystemExit) as exc:
        deploy.gate_settings("enforce", "bap-turn-passes", cognito=None, shared_sessions=True)
    assert "--shared-sessions" in str(exc.value)
    assert deploy.gate_settings("log_only", "bap-turn-passes", cognito=None, shared_sessions=False) == {
        "mode": "log_only", "pass_table": "bap-turn-passes"}


def test_the_interceptor_package_carries_the_gate_and_its_settings_only_when_on():
    names = lambda payload: set(zipfile.ZipFile(io.BytesIO(payload)).namelist())  # noqa: E731
    assert names(deploy.interceptor_package(None)) == {"handler.py"}
    payload = deploy.interceptor_package({"mode": "enforce", "pass_table": "bap-turn-passes"})
    assert names(payload) == {"handler.py", "gate.py", "gate_core.py", "gate_config.json"}
    settings = json.loads(zipfile.ZipFile(io.BytesIO(payload)).read("gate_config.json"))
    assert settings == {"mode": "enforce", "pass_table": "bap-turn-passes"}


def test_the_interceptor_role_reads_pass_rows_only():
    statements = deploy.pass_table_statements("arn:aws:dynamodb:ap-northeast-1:1:table/bap-turn-passes")
    assert [s["Action"] for s in statements] == [["dynamodb:GetItem"]]
    assert statements[0]["Condition"] == {"ForAllValues:StringLike": {"dynamodb:LeadingKeys": ["PASS#*"]}}


# --- final review -------------------------------------------------------------

def test_an_up_without_gate_flags_keeps_the_deployed_gate():
    deployed = {"mode": "enforce", "pass_table": "bap-turn-passes"}
    assert deploy.resolve_gate_args(None, "", deployed, "bap") == ("enforce", "bap-turn-passes")
    assert deploy.resolve_gate_args(None, "", {"mode": "log_only", "pass_table": "custom"}, "bap") == ("enforce", "custom")
    # An explicit value wins, and the table is kept when only the mode is given.
    assert deploy.resolve_gate_args("log_only", "", deployed, "bap") == ("log_only", "bap-turn-passes")
    assert deploy.resolve_gate_args("off", "", deployed, "bap") == ("off", "")
    assert deploy.resolve_gate_args(None, "", None, "bap") == ("enforce", "bap-turn-passes")
    assert deploy.resolve_gate_args("enforce", "other", None, "bap") == ("enforce", "other")


def test_the_deployed_gate_is_read_back_from_the_package():
    payload = deploy.interceptor_package({"mode": "enforce", "pass_table": "bap-turn-passes"})
    assert deploy.gate_in_package(payload) == {"mode": "enforce", "pass_table": "bap-turn-passes"}
    assert deploy.gate_in_package(deploy.interceptor_package(None)) is None
    with pytest.raises(SystemExit):
        deploy.gate_in_package(b"not a zip")
    with pytest.raises(SystemExit):
        deploy.gate_in_package(deploy.interceptor_package({"mode": None}))


def test_up_retains_an_existing_cedar_engine_unless_explicitly_detached(monkeypatch):
    from unittest.mock import Mock
    ctl = Mock()
    ctl.get_gateway.return_value = {"policyEngineConfiguration": {"arn": "test-engine", "mode": "LOG_ONLY"}}
    monkeypatch.setattr(deploy, "find_gateway", lambda ctl, name: {"gatewayId": "test-id"})
    assert deploy.selected_policy_engine(ctl, "test", None) == "test-engine"
    assert deploy.selected_policy_engine(ctl, "test", "") == ""


@pytest.mark.parametrize("value", ["{not json", "[]", "{}", '{"mode":"off"}'])
def test_a_broken_gate_config_refuses_under_no_mode_it_can_read_but_never_crashes(tmp_path, monkeypatch, value):
    bad = tmp_path / "gate_config.json"
    bad.write_text(value)
    monkeypatch.setattr(handler, "_GATE_CONFIG", str(bad))
    monkeypatch.setattr(handler, "_gate_cache", {})
    # Unreadable settings: the gate was meant to be on, so the call is refused.
    assert handler._gate_settings() == {"mode": "enforce", "pass_table": ""}
