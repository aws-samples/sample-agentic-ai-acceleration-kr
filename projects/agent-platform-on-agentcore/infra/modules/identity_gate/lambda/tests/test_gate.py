from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import gate
import gate_core
from samples import CONTEXT, HARNESS, _req, _row

spec = spec_from_file_location("identity_gate_handler", Path(gate.__file__).with_name("handler.py"))
handler = module_from_spec(spec)
spec.loader.exec_module(handler)


def _event(req):
    return {"interceptorInputVersion": "1.0", "mcp": {"gatewayRequest": req}}


def _run(event_req, row, mode="enforce", service=frozenset(), raises=False):
    lines = []

    def get_pass(session_id):
        if raises:
            raise RuntimeError("table down")
        return row

    out = gate.check(_event(event_req), get_pass, 150, mode, service, lines.append, function_arn=CONTEXT.invoked_function_arn)
    return out, lines


def test_an_allowed_call_passes_and_is_logged_with_the_person():
    out, lines = _run(_req(HARNESS), _row())
    assert out is None and lines[0]["decision"] == "allow" and lines[0]["sub"] == "u1"


def test_enforce_refuses_and_log_only_lets_through_but_says_what_enforce_would_do():
    out, lines = _run(_req(HARNESS), None)
    assert out["mcp"]["transformedGatewayResponse"]["body"]["result"]["isError"] and lines[0]["decision"] == "deny"
    out, lines = _run(_req(HARNESS), None, mode="log_only")
    assert out is None and lines[0]["decision"] == "would_deny" and lines[0]["reason"] == "no_pass"


def test_a_failed_lookup_refuses_under_enforce_and_passes_under_log_only():
    out, lines = _run(_req(HARNESS), None, raises=True)
    assert out is not None and lines[0]["reason"] == "error"
    out, lines = _run(_req(HARNESS), None, mode="log_only", raises=True)
    assert out is None and lines[0]["decision"] == "would_deny"


def test_a_body_that_is_not_one_call_is_refused_under_enforce():
    out, lines = _run(_req(HARNESS, body=[{"method": "tools/call"}]), _row())
    assert out is not None and lines[0]["reason"] == "error"


def test_other_mcp_methods_pass_without_a_log_line():
    out, lines = _run(_req(HARNESS, body={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}), None)
    assert out is None and lines == []


def test_a_listed_service_role_passes_without_a_pass():
    out, lines = _run(_req(HARNESS), None, service=frozenset({"bap-harness-dx"}))
    assert out is None and lines[0]["decision"] == "service"


def test_service_exemption_is_scoped_to_the_gate_account():
    out, lines = _run(_req(principal="arn:aws:iam::2:role/job"), None, service=frozenset({"job"}))
    assert out is not None and lines[0]["decision"] == "deny"


def test_the_pass_is_looked_up_by_the_session_of_the_call():
    asked = []
    gate.check(_event(_req(HARNESS)), lambda s: asked.append(s) or _row(), 150, "enforce", frozenset(), lambda _l: None, function_arn=CONTEXT.invoked_function_arn)
    assert asked == ["S1"]


def test_a_call_without_a_session_is_refused_without_a_lookup():
    asked = []
    out = gate.check(_event(_req()), lambda s: asked.append(s), 150, "enforce", frozenset(), lambda _l: None, function_arn=CONTEXT.invoked_function_arn)
    assert out is not None and asked == []


def test_the_handler_passes_the_request_through_when_allowed(monkeypatch):
    monkeypatch.setenv("GATE_MODE", "enforce")
    monkeypatch.setattr(handler, "_reader", lambda session_id: _row(expires_at=2**40))
    monkeypatch.setattr(handler, "_emit", lambda line: None)
    req = _req(HARNESS)
    out = handler.lambda_handler(_event(req), CONTEXT)
    assert out == gate_core.pass_response(req)
    assert out["mcp"]["transformedGatewayRequest"]["body"] == req["body"]


def test_the_handler_refuses_a_call_when_it_has_no_table_under_enforce(monkeypatch):
    monkeypatch.setenv("GATE_MODE", "enforce")
    monkeypatch.delenv("PASS_TABLE", raising=False)
    monkeypatch.setattr(handler, "_reader", None)
    monkeypatch.setattr(handler, "_emit", lambda line: None)
    out = handler.lambda_handler(_event(_req(HARNESS)), CONTEXT)
    text = out["mcp"]["transformedGatewayResponse"]["body"]["result"]["content"][0]["text"]
    assert text.startswith("[identity-gate:error]")


def test_the_handler_lets_everything_through_under_log_only_even_without_a_table(monkeypatch):
    monkeypatch.setenv("GATE_MODE", "log_only")
    monkeypatch.delenv("PASS_TABLE", raising=False)
    monkeypatch.setattr(handler, "_reader", None)
    monkeypatch.setattr(handler, "_emit", lambda line: None)
    req = _req(HARNESS)
    assert handler.lambda_handler(_event(req), CONTEXT) == gate_core.pass_response(req)


def test_an_unknown_mode_is_enforced(monkeypatch):
    monkeypatch.setenv("GATE_MODE", "whatever")
    monkeypatch.setattr(handler, "_reader", lambda session_id: None)
    monkeypatch.setattr(handler, "_emit", lambda line: None)
    out = handler.lambda_handler(_event(_req(HARNESS)), CONTEXT)
    assert "transformedGatewayResponse" in out["mcp"]


# --- final review -------------------------------------------------------------

def test_an_event_without_a_gateway_request_is_refused_under_enforce():
    lines = []
    out = gate.check({"interceptorInputVersion": "2.0", "mcp": {}}, lambda s: _row(), 150, "enforce",
                     frozenset(), lines.append, function_arn=CONTEXT.invoked_function_arn)
    assert out is not None and lines[0]["reason"] == "error"


def test_a_post_without_a_body_is_refused_under_enforce_and_passes_under_log_only():
    req = _req(HARNESS)
    req["body"] = None
    req["httpMethod"] = "POST"
    out, lines = _run(req, _row())
    assert out is not None and lines[0]["reason"] == "error"
    out, lines = _run(req, _row(), mode="log_only")
    assert out is None and lines[0]["decision"] == "would_deny"


def test_a_get_without_a_body_is_not_a_tool_call():
    req = _req(HARNESS)
    req["body"] = None
    req["httpMethod"] = "GET"
    out, lines = _run(req, None)
    assert out is None and lines == []


def test_the_pass_read_fits_inside_the_function_timeout(monkeypatch):
    import boto3
    seen = {}

    class Resource:
        def Table(self, name):
            return object()

    monkeypatch.setattr(boto3, "resource", lambda service, config=None: seen.update(config=config) or Resource())
    gate.table_reader("t")
    config = seen["config"]
    worst = (config.connect_timeout + config.read_timeout) * config.retries["total_max_attempts"]
    # main.tf gives the function 5 seconds; a timeout is a failed call even in log_only.
    assert worst <= 3
