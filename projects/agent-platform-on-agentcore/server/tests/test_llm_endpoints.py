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
- team roles can read these keys and no other;
- an endpoint harness never gets the built-in `shell`, which could read the
  key out of the harness process (models/harness.ENDPOINT_SAFE_BUILTINS).
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.auth import AuthUser  # noqa: E402
from models.harness import (  # noqa: E402
    ENDPOINT_SAFE_BUILTINS,
    ComposeHarnessRequest,
    UpdateHarnessRequest,
    allowed_tools_without_shell,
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
        # What GetHarness reports for the harness an update addresses.
        self.stored = {"arn": "arn:h/h-1", "model": {"bedrockModelConfig": {"modelId": "m"}}, "allowedTools": ["*"],
                       "tools": [{"type": "agentcore_browser", "name": "agentcore_browser"}]}
        self.get_calls = 0
        self.harness_tags = {}

    def get_harness(self, harnessId):
        self.get_calls += 1
        return {"harness": dict(self.stored, harnessId=harnessId)}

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
        return {"tags": dict(self.harness_tags.get(resourceArn, {}))}

    def tag_resource(self, resourceArn, tags):
        self.harness_tags.setdefault(resourceArn, {}).update(tags)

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


# ── no shell next to an endpoint key ───────────────────────────────────────
SAFE = list(ENDPOINT_SAFE_BUILTINS)


@pytest.mark.parametrize("allowed, names, expected", [
    (None, ["gw"], SAFE + ["@gw"]),
    ([], [], SAFE),
    (["*"], ["gw", "agentcore_browser"], SAFE + ["@gw", "@agentcore_browser"]),
    (["@builtin"], ["gw"], SAFE),
    (["@builtin/*"], [], SAFE),
    (["@builtin/shell", "read"], [], ["read"]),
    (["sh*", "web_fetch"], [], ["web_fetch"]),
    (["s*"], [], ["subagent"]),
    # write/edit go too: they reach the harness's own site-packages.
    (["write", "edit", "file_operations", "file_*", "read"], [], ["read"]),
    (["@*"], ["gw"], SAFE + ["@gw"]),
    (["@*/shell"], ["gw"], ["@gw/shell"]),
    (["@?uiltin"], [], SAFE),
    # Anything not exactly understood is dropped, not passed through.
    (["SHELL", "Shell", "@Builtin", "@unknown", "@builtin/sh[e]ll"], ["gw"], None),
    # The forms the platform writes pass through untouched.
    (["@gw", "@gw/orders___*", "@*/sales___lookup", "read"], ["gw"],
     ["@gw", "@gw/orders___*", "@*/sales___lookup", "read"]),
    # A server glob keeps its tool part only for an exact gateway tool name.
    (["@*/a___b c", "@*/x___*"], ["gw"], ["@gw/a___b c", "@gw/x___*"]),
    (["@*/___tool", "@*/target___"], ["gw"], ["@gw/___tool", "@gw/target___"]),
    (["@*/____tool", "@*/target____"], ["gw"], ["@*/____tool", "@*/target____"]),
])
def test_shell_is_rewritten_out_of_every_pattern(allowed, names, expected):
    if expected is None:
        with pytest.raises(ValueError):
            allowed_tools_without_shell(allowed, names)
        return
    assert allowed_tools_without_shell(allowed, names) == expected


def test_a_shell_only_selection_is_refused():
    with pytest.raises(ValueError):
        allowed_tools_without_shell(["shell"], ["gw"])


def test_compose_on_an_endpoint_sends_an_explicit_list_without_shell(service, endpoints, control):
    endpoints.create(endpoint_request())
    service.compose_and_register(ComposeHarnessRequest(
        name="writer", model_endpoint="corp-gw", model_id="openai/gpt-x",
        builtin_tools=["agentcore_browser"]), caller=ADMIN)
    allowed = control.harness_params["allowedTools"]
    assert "shell" not in allowed and "*" not in allowed
    assert "write" not in allowed and "edit" not in allowed
    assert "@agentcore_browser" in allowed and "read" in allowed


def test_compose_on_bedrock_keeps_the_harness_default(service, control):
    service.compose_and_register(ComposeHarnessRequest(name="writer"), caller=ADMIN)
    assert "allowedTools" not in control.harness_params


def test_moving_onto_an_endpoint_takes_shell_off_the_stored_list(service, endpoints, control):
    endpoints.create(endpoint_request())
    service.update_harness("h-1", UpdateHarnessRequest(model_id="openai/gpt-x", model_endpoint="corp-gw"))
    assert control.update_params["allowedTools"] == SAFE + ["@agentcore_browser"]


def test_a_tool_edit_on_an_endpoint_harness_cannot_bring_shell_back(service, endpoints, control):
    endpoints.create(endpoint_request())
    control.stored["model"] = {"liteLlmModelConfig": {"modelId": "openai/gpt-x", "apiKeyArn": "k"}}
    service.update_harness("h-1", UpdateHarnessRequest(allowed_tools=["*"]))
    assert "shell" not in control.update_params["allowedTools"]
    assert "*" not in control.update_params["allowedTools"]


def test_a_tool_edit_on_a_bedrock_harness_is_left_alone(service, control):
    service.update_harness("h-1", UpdateHarnessRequest(allowed_tools=["*"]))
    assert control.update_params["allowedTools"] == ["*"]


def test_a_prompt_edit_does_not_read_the_harness(service, control):
    service.update_harness("h-1", UpdateHarnessRequest(system_prompt="hi"))
    assert control.get_calls == 0 and "allowedTools" not in control.update_params


# ── invoke time: a stored unsafe list is overridden per turn ──────────────
def _stored(model, allowed, tools=()):
    return {"status": "READY", "model": model, "allowedTools": allowed,
            "tools": [{"type": "agentcore_gateway", "name": n} for n in tools]}


LITELLM = {"liteLlmModelConfig": {"modelId": "openai/x", "apiKeyArn": "k", "apiBase": "https://g"}}


def test_an_endpoint_harness_stored_with_shell_is_overridden():
    from agents.harness_client import endpoint_tools_override
    assert endpoint_tools_override(_stored(LITELLM, ["*"], ["gw"])) == SAFE + ["@gw"]
    assert endpoint_tools_override(_stored(LITELLM, None)) == SAFE


def test_a_safe_stored_list_and_bedrock_harnesses_need_no_override():
    from agents.harness_client import endpoint_tools_override
    assert endpoint_tools_override(_stored(LITELLM, SAFE + ["@gw"], ["gw"])) is None
    assert endpoint_tools_override(_stored({"bedrockModelConfig": {"modelId": "m"}}, ["*"])) is None


def test_the_turn_sends_the_override(monkeypatch):
    import asyncio
    from agents import harness_client as hc

    hc._TOOL_OVERRIDES.clear()
    hc._STORED_OVERRIDES.clear()

    class Control:
        def get_harness(self, harnessId):
            return {"harness": _stored(LITELLM, ["*"])}

    class AgentCore:
        params = None

        def invoke_harness(self, **params):
            AgentCore.params = params
            return {"stream": []}

    client = hc.HarnessClient(harness_arn="arn:aws:bedrock-agentcore:us-east-1:1:harness/h-9", region_name="us-east-1")
    client.control_client = Control()
    client.agentcore_client = AgentCore()

    async def drain():
        async for _ in client.execute_stream(thread_id="t-1", values={"messages": [
                {"id": "1", "type": "human", "content": "hi"}]}, config={}, actor_id="u"):
            pass

    asyncio.run(drain())
    assert AgentCore.params["allowedTools"] == SAFE
    assert "model" not in AgentCore.params


def _client_with(control):
    from agents import harness_client as hc
    hc._TOOL_OVERRIDES.clear()
    hc._HARNESS_READS.clear()
    client = hc.HarnessClient(harness_arn="arn:aws:bedrock-agentcore:us-east-1:1:harness/h-8", region_name="us-east-1")
    client.control_client = control
    return client


def test_an_unreadable_harness_runs_on_the_safe_builtins_only():
    class Broken:
        def get_harness(self, harnessId):
            raise RuntimeError("throttled")
    assert _client_with(Broken())._tools_override("arn:x/h-8", None) == SAFE


def test_a_harness_mid_update_or_on_a_named_version_gets_the_safe_list():
    class Control:
        def __init__(self, status):
            self.status = status

        def list_tags_for_resource(self, resourceArn):
            return {"tags": {}}

        def get_harness(self, harnessId):
            return {"harness": dict(_stored({"bedrockModelConfig": {"modelId": "m"}}, ["*"], ["gw"]), status=self.status)}
    # The newest version is Bedrock, but what runs now may be an endpoint one.
    assert _client_with(Control("UPDATING"))._tools_override("arn:x/h-8", None) == SAFE + ["@gw"]
    assert _client_with(Control("READY"))._tools_override("arn:x/h-8", "v1") == SAFE + ["@gw"]
    assert _client_with(Control("READY"))._tools_override("arn:x/h-8", None) is None


# ── after a move back to Bedrock: sessions that held the key may live on ──
def test_moving_off_an_endpoint_stamps_the_window(service, control, monkeypatch):
    import time as _t
    monkeypatch.setattr(hs.time, "time", lambda: 1000.0)
    control.stored["model"] = LITELLM
    control.stored["environment"] = {"agentCoreRuntimeEnvironment": {"lifecycleConfiguration": {"maxLifetime": 3600}}}
    service.update_harness("h-1", UpdateHarnessRequest(model_id="global.anthropic.claude-sonnet-5", allowed_tools=["*"]))
    assert control.harness_tags["arn:h/h-1"]["LlmEndpointUntil"] == "4600"
    assert "shell" not in control.update_params["allowedTools"]


def test_a_tool_edit_inside_the_window_stays_safe(service, control, monkeypatch):
    monkeypatch.setattr(hs.time, "time", lambda: 1000.0)
    control.harness_tags["arn:h/h-1"] = {"LlmEndpointUntil": "2000"}
    service.update_harness("h-1", UpdateHarnessRequest(allowed_tools=["*"]))
    assert "shell" not in control.update_params["allowedTools"]


def test_a_tool_edit_after_the_window_is_left_alone(service, control, monkeypatch):
    monkeypatch.setattr(hs.time, "time", lambda: 3000.0)
    control.harness_tags["arn:h/h-1"] = {"LlmEndpointUntil": "2000"}
    service.update_harness("h-1", UpdateHarnessRequest(allowed_tools=["*"]))
    assert control.update_params["allowedTools"] == ["*"]


def test_a_turn_inside_the_window_runs_on_the_safe_list():
    import time as _t

    class Control:
        def __init__(self, until):
            self.until = until

        def list_tags_for_resource(self, resourceArn):
            return {"tags": {"LlmEndpointUntil": str(self.until)}}

        def get_harness(self, harnessId):
            return {"harness": _stored({"bedrockModelConfig": {"modelId": "m"}}, ["*"])}
    assert _client_with(Control(int(_t.time()) + 600))._tools_override("arn:x/h-8", None) == SAFE
    assert _client_with(Control(int(_t.time()) - 600))._tools_override("arn:x/h-8", None) is None


def test_unreadable_tags_run_the_turn_on_the_safe_list():
    class Control:
        def list_tags_for_resource(self, resourceArn):
            raise RuntimeError("denied")

        def get_harness(self, harnessId):
            return {"harness": _stored({"bedrockModelConfig": {"modelId": "m"}}, ["*"])}
    assert _client_with(Control())._tools_override("arn:x/h-8", None) == SAFE


def test_the_real_control_client_can_be_built():
    """conftest stubs _new_control_client; build the real one once so a missing
    module-level name cannot hide behind the stub (it did: every turn fell back
    to the safe list)."""
    import boto3
    from agents import harness_client as hc
    assert boto3.client("bedrock-agentcore-control", region_name="us-east-1", config=hc._CONTROL_CONFIG)


def test_an_endpoint_is_reached_over_https_only():
    """The harness sends the stored API key to this address on every call."""
    from pydantic import ValidationError

    from models.llm_endpoint import CreateLlmEndpointRequest

    fields = {"name": "corp-gateway", "api_key": "k"}
    assert CreateLlmEndpointRequest(**fields, api_base="https://gw.example.com:4000/v1/").api_base.startswith("https://")
    with pytest.raises(ValidationError):
        CreateLlmEndpointRequest(**fields, api_base="http://gw.example.com/v1")
