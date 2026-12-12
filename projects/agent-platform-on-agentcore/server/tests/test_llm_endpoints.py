"""LLM endpoints: harnesses that call a LiteLLM proxy or an LLM gateway.

What has to hold:
- an endpoint is stored as a `<platform>-llm-*` credential provider whose tags
  carry the URL, and only providers with our tags are read back as endpoints;
- a composed harness gets `liteLlmModelConfig`/`openAiModelConfig` with the URL
  and key ARN of the *registered* endpoint — the request names it, never a URL;
- the block passes botocore's own validation (the field names are the API's);
- Bedrock-only settings (guardrail, preserved thinking, ALLOWED_MODELS, a team's
  model list) do not leak into an endpoint harness, and a non-admin is held to
  the models the endpoint lists;
- team roles can read these keys and no other.
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.auth import AuthUser  # noqa: E402
from models.harness import (  # noqa: E402
    ComposeHarnessRequest,
    UpdateHarnessRequest,
    endpoint_model_block,
    model_block_parts,
)
from models.llm_endpoint import CreateLlmEndpointRequest  # noqa: E402
from services import harness_service as hs  # noqa: E402
from services.harness_service import HarnessService, _to_harness_summary  # noqa: E402
from services.llm_endpoint_service import LlmEndpointNotFound, LlmEndpointService  # noqa: E402
from services.team_provisioner import role_policy_document  # noqa: E402

REGION = "ap-northeast-1"
VAULT = f"arn:aws:bedrock-agentcore:{REGION}:111122223333:token-vault/default/apikeycredentialprovider"


class FakeControl:
    """Credential providers + harness calls, in memory."""

    def __init__(self):
        self.providers = {}  # name -> (arn, tags)
        self.created = []
        self.deleted = []
        self.harness_params = None
        self.update_params = None

    # credential providers
    def create_api_key_credential_provider(self, name, apiKey, tags):
        arn = f"{VAULT}/{name}"
        self.providers[name] = (arn, dict(tags))
        self.created.append((name, apiKey, dict(tags)))
        return {"credentialProviderArn": arn, "name": name}

    def list_api_key_credential_providers(self, **_):
        return {
            "credentialProviders": [
                {"name": n, "credentialProviderArn": arn} for n, (arn, _) in self.providers.items()
            ]
        }

    def list_tags_for_resource(self, resourceArn):
        for arn, tags in self.providers.values():
            if arn == resourceArn:
                return {"tags": tags}
        return {"tags": {}}

    def delete_api_key_credential_provider(self, name):
        self.deleted.append(name)
        self.providers.pop(name, None)

    # harness
    def create_harness(self, **params):
        self.harness_params = params
        return {"harness": {"harnessId": "h-1", "arn": "arn:h/h-1", "harnessName": params["harnessName"],
                            "status": "CREATING", "model": params["model"]}}

    def update_harness(self, **params):
        self.update_params = params
        return {"harness": {"harnessId": params["harnessId"], "arn": "arn:h", "harnessName": "x",
                            "status": "UPDATING", "model": params.get("model")}}


def endpoint_request(**kw):
    body = dict(name="corp-gw", provider="litellm", api_base="https://llm.example.com/v1",
                api_key="sk-test", models=["openai/gpt-x"])
    body.update(kw)
    return CreateLlmEndpointRequest(**body)


@pytest.fixture
def control():
    return FakeControl()


@pytest.fixture
def endpoints(control):
    return LlmEndpointService(region=REGION, platform="bap", control=control)


class NoRecords:
    def get_record(self, record_id):
        raise AssertionError(f"no record was requested: {record_id}")


@pytest.fixture
def service(control, endpoints, monkeypatch):
    # No registry: nothing to publish to, so compose returns right after create.
    monkeypatch.setattr(hs, "registry_enabled", lambda: False)
    svc = HarnessService(registry=NoRecords(), region=REGION, execution_role_arn="arn:aws:iam::1:role/h")
    svc._control = control
    svc.llm_endpoints = endpoints
    return svc


ADMIN = AuthUser(sub="a", username="a", email="a@example.com", role="admin")
MEMBER = AuthUser(sub="m", username="m", email="m@example.com", role="user")


# ── registration ───────────────────────────────────────────────────────────
def test_an_endpoint_is_a_prefixed_provider_whose_tags_carry_the_url(endpoints, control):
    created = endpoints.create(endpoint_request())
    name, key, tags = control.created[0]
    assert name == "bap-llm-corp-gw"
    assert key == "sk-test"
    assert tags == {"Platform": "bap", "Purpose": "llm-endpoint", "Provider": "litellm",
                    "ApiBase": "https://llm.example.com/v1", "Models": "openai/gpt-x"}
    assert created.credential_provider_arn == f"{VAULT}/bap-llm-corp-gw"
    assert [e.name for e in endpoints.list(fresh=True)] == ["corp-gw"]


def test_openai_endpoints_default_to_chat_completions(endpoints, control):
    endpoints.create(endpoint_request(provider="openai"))
    assert control.created[0][2]["ApiFormat"] == "chat_completions"


def test_providers_without_our_tags_are_not_endpoints(endpoints, control):
    control.providers["bap-llm-handmade"] = (f"{VAULT}/bap-llm-handmade", {"Platform": "bap"})
    control.providers["tavily"] = (f"{VAULT}/tavily", {"Platform": "bap", "Purpose": "llm-endpoint",
                                                       "Provider": "litellm", "ApiBase": "https://x"})
    assert endpoints.list(fresh=True) == []
    with pytest.raises(LlmEndpointNotFound):
        endpoints.delete("handmade")
    assert control.deleted == []


@pytest.mark.parametrize("url", [
    "ftp://llm.example.com", "https://llm.example.com/v1?key=1", "llm.example.com", "https://a b",
])
def test_urls_a_tag_cannot_hold_are_refused(url):
    with pytest.raises(ValueError):
        endpoint_request(api_base=url)


def test_names_are_slugs():
    with pytest.raises(ValueError):
        endpoint_request(name="Corp GW")
    assert endpoint_request(name="  Corp-GW ").name == "corp-gw"


# ── model blocks ───────────────────────────────────────────────────────────
def test_blocks_pass_botocore_validation():
    from botocore.session import get_session
    from botocore.validate import ParamValidator

    model = get_session().get_service_model("bedrock-agentcore-control")
    shape = model.operation_model("CreateHarness").input_shape.members["model"]
    for provider in ("litellm", "openai"):
        block = endpoint_model_block(provider, "openai/gpt-x", "https://llm.example.com/v1",
                                     f"{VAULT}/bap-llm-corp-gw", api_format="chat_completions")
        report = ParamValidator().validate(block, shape)
        assert not report.has_errors(), report.generate_report()


def test_litellm_block_has_no_api_format_and_keeps_the_cap():
    block = endpoint_model_block("litellm", "openai/gpt-x", "https://x", "arn", api_format="responses")
    assert block == {"liteLlmModelConfig": {"modelId": "openai/gpt-x", "apiBase": "https://x",
                                            "apiKeyArn": "arn", "maxTokens": 64000}}


def test_summary_reads_the_provider_and_endpoint_back():
    summary = _to_harness_summary({"harnessId": "h", "model": endpoint_model_block(
        "openai", "gpt-x", "https://x", f"{VAULT}/bap-llm-corp-gw", max_tokens=1000)})
    assert (summary.model_provider, summary.model_endpoint, summary.model_id, summary.max_tokens) == (
        "openai", "corp-gw", "gpt-x", 1000)
    bedrock = _to_harness_summary({"harnessId": "h", "model": {"bedrockModelConfig": {"modelId": "m"}}})
    assert (bedrock.model_provider, bedrock.model_endpoint) == ("bedrock", None)
    assert model_block_parts(None) == ("bedrock", {})


# ── compose ────────────────────────────────────────────────────────────────
def test_compose_uses_the_registered_url_and_key(service, endpoints, control):
    endpoints.create(endpoint_request())
    service.compose_and_register(ComposeHarnessRequest(
        name="writer", model_endpoint="corp-gw", model_id="openai/gpt-x"), caller=ADMIN)
    config = control.harness_params["model"]["liteLlmModelConfig"]
    assert config["apiBase"] == "https://llm.example.com/v1"
    assert config["apiKeyArn"] == f"{VAULT}/bap-llm-corp-gw"
    # Bedrock-only parameters stay out of a provider's passthrough.
    assert "additionalParams" not in config
    assert "bedrockModelConfig" not in control.harness_params["model"]


def test_an_unknown_endpoint_is_a_400_not_a_bedrock_fallback(service, control):
    with pytest.raises(ValueError):
        service.compose_and_register(ComposeHarnessRequest(
            name="writer", model_endpoint="nope", model_id="m"), caller=ADMIN)
    assert control.harness_params is None


def test_an_endpoint_harness_needs_a_model_id(service, endpoints):
    endpoints.create(endpoint_request())
    with pytest.raises(ValueError):
        service.create_harness(ComposeHarnessRequest(name="writer", model_endpoint="corp-gw"))


def test_an_endpoint_without_a_model_list_is_admin_only(service, endpoints, control):
    endpoints.create(endpoint_request(models=[]))
    with pytest.raises(ValueError):
        service.compose_and_register(ComposeHarnessRequest(
            name="writer", model_endpoint="corp-gw", model_id="openai/anything"), caller=MEMBER)
    assert control.harness_params is None


def test_a_team_model_list_still_binds_an_endpoint_harness(service, endpoints, control):
    endpoints.create(endpoint_request(models=["openai/gpt-x", "openai/gpt-y"]))

    class Team:
        allowed_models = ["openai/gpt-y"]
        allowed_tools = []

    # No team list: the endpoint's list is the bound.
    service._enforce_endpoint_model("corp-gw", "openai/gpt-x", MEMBER, "sales")
    service.teams = type("Teams", (), {"get": lambda self, name: Team()})()
    with pytest.raises(ValueError):
        service._enforce_endpoint_model("corp-gw", "openai/gpt-x", MEMBER, "sales")
    service._enforce_endpoint_model("corp-gw", "openai/gpt-y", MEMBER, "sales")


def test_members_are_held_to_the_endpoint_models(service, endpoints, control, monkeypatch):
    endpoints.create(endpoint_request())
    with pytest.raises(ValueError):
        service.compose_and_register(ComposeHarnessRequest(
            name="writer", model_endpoint="corp-gw", model_id="openai/other"), caller=MEMBER)
    service.compose_and_register(ComposeHarnessRequest(
        name="writer", model_endpoint="corp-gw", model_id="openai/gpt-x"), caller=MEMBER)
    assert control.harness_params["model"]["liteLlmModelConfig"]["modelId"] == "openai/gpt-x"


def test_allowed_models_does_not_apply_to_an_endpoint(service, endpoints, control, monkeypatch):
    monkeypatch.setattr(hs, "ALLOWED_MODELS", ["global.anthropic.claude-sonnet-5"])
    endpoints.create(endpoint_request(models=[]))
    service.compose_and_register(ComposeHarnessRequest(
        name="writer", model_endpoint="corp-gw", model_id="anything/at-all"), caller=ADMIN)
    with pytest.raises(ValueError):
        service.compose_and_register(ComposeHarnessRequest(name="w2", model_id="not.allowed"), caller=ADMIN)


def test_update_swaps_the_whole_model_block(service, endpoints, control):
    endpoints.create(endpoint_request(provider="openai"))
    service.update_harness("h-1", UpdateHarnessRequest(model_id="gpt-x", model_endpoint="corp-gw"))
    assert set(control.update_params["model"]) == {"openAiModelConfig"}
    assert control.update_params["model"]["openAiModelConfig"]["apiFormat"] == "chat_completions"
    service.update_harness("h-1", UpdateHarnessRequest(model_id="global.anthropic.claude-sonnet-5"))
    assert set(control.update_params["model"]) == {"bedrockModelConfig"}


def test_catalog_survives_unreadable_endpoints(service, endpoints, monkeypatch):
    monkeypatch.setattr(hs, "registry_enabled", lambda: False)
    monkeypatch.setattr(service, "_list_bucket_skills", lambda: [])

    def boom(**_):
        raise RuntimeError("AccessDenied")

    service._control.list_api_key_credential_providers = boom
    assert service.catalog().llm_endpoints == []


# ── team roles ─────────────────────────────────────────────────────────────
def test_team_roles_read_only_the_platform_keys():
    doc = role_policy_document(["*"], "b", region=REGION, account_id="111122223333", project="bap")
    by_sid = {s["Sid"]: s for s in doc["Statement"]}
    assert f"{VAULT}/bap-llm-*" in by_sid["LlmEndpointApiKey"]["Resource"]
    assert not any(r.endswith("apikeycredentialprovider/*") for r in by_sid["LlmEndpointApiKey"]["Resource"])
    assert by_sid["LlmEndpointApiKeySecret"]["Resource"] == [
        f"arn:aws:secretsmanager:{REGION}:111122223333:secret:bedrock-agentcore-identity!default/apikey/bap-llm-*"]
    # Never a direct read: code inside the harness holds the same credentials.
    assert by_sid["LlmEndpointApiKeySecret"]["Condition"] == {
        "ForAnyValue:StringEquals": {"aws:CalledVia": ["bedrock-agentcore.amazonaws.com"]}}
