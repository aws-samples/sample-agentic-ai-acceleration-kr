"""Who may touch the turn pass table.

A pass says "the server vouches that this person is in the chat". It is worth
that only while nothing an agent runs as can write one: not the runtime role,
not a harness role, not a team role. The gate Lambda itself only reads, and
only pass rows (the pass keys sit in the same table).
"""
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

INFRA = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "infra")


def _text(*parts):
    with open(os.path.join(INFRA, *parts), encoding="utf-8") as handle:
        return handle.read()


def _code(text):
    """Terraform without its comments."""
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))


def test_no_agent_role_can_touch_the_pass_table():
    for module in ("harness_role", "agent_runtime_role"):
        assert "dynamodb" not in _code(_text("modules", module, "main.tf")).lower(), module

    from services import team_provisioner

    source = open(team_provisioner.__file__, encoding="utf-8").read()
    assert "dynamodb:" not in source


def test_the_gate_lambda_reads_pass_rows_only():
    code = _code(_text("modules", "identity_gate", "main.tf"))
    actions = set(re.findall(r'"(dynamodb:[A-Za-z*]+)"', code))
    assert actions == {"dynamodb:GetItem", "dynamodb:LeadingKeys"}
    assert re.search(r'variable\s*=\s*"dynamodb:LeadingKeys"\s*values\s*=\s*\["PASS#\*"\]', code)


def test_the_server_reads_and_writes_passes_by_key_only():
    code = _code(_text("modules", "iam", "main.tf"))
    block = code[code.index('sid    = "TurnPasses"'):]
    block = block[:block.index("resources")]
    assert set(re.findall(r'"(dynamodb:[A-Za-z]+)"', block)) == {
        "dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem", "dynamodb:DeleteItem"}


def test_the_built_in_interceptor_gets_the_same_read_only_grant():
    sys.path.insert(0, os.path.join(INFRA, "builtin_tools_gateway"))
    import deploy

    statements = deploy.pass_table_statements("arn:table")
    assert json.dumps(statements).count("dynamodb:") == 2  # GetItem and the LeadingKeys condition


def test_the_server_cannot_take_the_gate_off_a_platform_gateway():
    """The server may update knowledge gateways (it attaches the gate to them),
    and they have no naming rule to scope the grant by. The gateways it must
    never rewrite or delete are named instead, in an explicit Deny."""
    code = _code(_text("modules", "iam", "main.tf"))
    guard = code[code.index('data "aws_iam_policy_document" "task_gateway_guard"'):]
    guard = guard[:guard.index("\n}\n")]
    assert 'effect    = "Deny"' in guard or 'effect = "Deny"' in guard
    for action in ("bedrock-agentcore:UpdateGateway", "bedrock-agentcore:DeleteGateway"):
        assert action in guard, action
    assert "var.gateway_arn" in guard and "var.protected_gateway_ids" in guard
    env = _code(_text("envs", "standalone", "main.tf"))
    assert "protected_gateway_ids" in env and "var.identity_gate_platform_gateway_ids" in env
