"""What any composer may put on a harness, checked server-side."""
import os
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import services.harness_service as hs  # noqa: E402
from core.auth import AuthUser  # noqa: E402
from models.harness import ComposeHarnessRequest  # noqa: E402

USER = AuthUser(sub="u1", username="u1", groups=["user"])
ADMIN = AuthUser(sub="a1", username="a1", groups=["admin"])
MINE = "arn:aws:bedrock-agentcore:us-west-2:1:gateway/kb-mine"
THEIRS = "arn:aws:bedrock-agentcore:us-west-2:1:gateway/kb-theirs"


def _svc(statuses=None, offered=(MINE,)):
    svc = hs.HarnessService.__new__(hs.HarnessService)
    svc.teams = None
    svc.allowed_gateway_arns = lambda user: list(offered)
    svc.registry = SimpleNamespace(
        get_record=lambda rid: SimpleNamespace(status=(statuses or {}).get(rid, "APPROVED")))
    return svc


def _req(**kw):
    return ComposeHarnessRequest(name="agent_x", **kw)


def test_a_user_attaches_only_gateways_they_were_offered():
    svc = _svc()
    svc._enforce_compose_limits(_req(gateway_arns=[MINE]), USER)
    with pytest.raises(ValueError):
        svc._enforce_compose_limits(_req(gateway_arns=[THEIRS]), USER)
    # An admin attaches any gateway, as before.
    svc._enforce_compose_limits(_req(gateway_arns=[THEIRS]), ADMIN)


def test_a_user_composes_only_from_approved_records(monkeypatch):
    monkeypatch.setattr(hs, "registry_enabled", lambda: True)
    svc = _svc(statuses={"r-draft": "DRAFT"})
    svc._enforce_compose_limits(_req(mcp_record_ids=["r-ok"]), USER)
    with pytest.raises(ValueError):
        svc._enforce_compose_limits(_req(mcp_record_ids=["r-draft"]), USER)
    with pytest.raises(ValueError):
        svc._enforce_compose_limits(_req(skill_record_ids=["r-draft"]), USER)
    svc._enforce_compose_limits(_req(mcp_record_ids=["r-draft"]), ADMIN)


def test_the_model_must_be_on_the_operators_list_for_everyone(monkeypatch):
    monkeypatch.setattr(hs, "ALLOWED_MODELS", ["model-a"])
    svc = _svc()
    svc._enforce_compose_limits(_req(model_id="model-a"), ADMIN)
    for caller in (USER, ADMIN):
        with pytest.raises(ValueError):
            svc._enforce_compose_limits(_req(model_id="model-b"), caller)
