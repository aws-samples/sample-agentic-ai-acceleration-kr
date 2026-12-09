"""Harness model calls carry the guardrail when one is configured."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import config as cfg  # noqa: E402
from models import harness as h  # noqa: E402
from services.team_provisioner import role_policy_document  # noqa: E402

ARN = "arn:aws:bedrock:us-west-2:111122223333:guardrail/abc"


def test_no_guardrail_configured_leaves_the_model_block_alone(monkeypatch):
    monkeypatch.setattr(cfg, "HARNESS_GUARDRAIL_ID", "")
    assert "guardrailConfig" not in (h.harness_model_config("amazon.nova-micro-v1:0").get("additionalParams") or {})
    stored = {"modelId": "amazon.nova-micro-v1:0"}
    assert h.stored_model_override(stored) is None
    assert all(s["Sid"] != "ApplyGuardrail" for s in role_policy_document(["*"], "b")["Statement"])


def test_a_configured_guardrail_rides_on_every_model_block(monkeypatch):
    monkeypatch.setattr(cfg, "HARNESS_GUARDRAIL_ID", ARN)
    monkeypatch.setattr(cfg, "HARNESS_GUARDRAIL_VERSION", "3")
    block = h.harness_model_config("amazon.nova-micro-v1:0")
    assert block["additionalParams"]["guardrailConfig"] == {
        "guardrailIdentifier": ARN, "guardrailVersion": "3", "trace": "enabled"}
    # Next to the thinking setting, not instead of it.
    both = h.harness_model_config("global.anthropic.claude-sonnet-5-5")["additionalParams"]
    assert "guardrailConfig" in both and "additionalModelRequestFields" in both


def test_a_harness_composed_before_the_guardrail_gets_it_as_an_override(monkeypatch):
    monkeypatch.setattr(cfg, "HARNESS_GUARDRAIL_ID", ARN)
    stored = {"modelId": "amazon.nova-micro-v1:0", "maxTokens": 100}
    override = h.stored_model_override(stored)
    assert override["additionalParams"]["guardrailConfig"]["guardrailIdentifier"] == ARN
    assert override["maxTokens"] == 100 and "additionalParams" not in stored
    # Already there: nothing to send.
    assert h.stored_model_override(override) is None


def test_a_team_role_may_apply_the_configured_guardrail(monkeypatch):
    monkeypatch.setattr(cfg, "HARNESS_GUARDRAIL_ID", ARN)
    statement = next(s for s in role_policy_document(["*"], "b")["Statement"] if s["Sid"] == "ApplyGuardrail")
    assert ARN in statement["Resource"]
    assert "arn:aws:bedrock:*:111122223333:guardrail-profile/*" in statement["Resource"]


def test_the_team_role_can_delete_memory_events_for_guardrail_redaction():
    """A blocked turn is redacted in memory by delete-then-create; without the
    delete the message stays and blocks every later turn of the thread."""
    memory = next(s for s in role_policy_document(["*"], "b")["Statement"] if s["Sid"] == "AgentCoreMemory")
    assert "bedrock-agentcore:DeleteEvent" in memory["Action"]
