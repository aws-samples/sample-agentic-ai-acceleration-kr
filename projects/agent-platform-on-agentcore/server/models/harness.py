"""Models for the AgentCore Managed Agent Harness."""
import copy
import re
from typing import Any, Dict, List, Optional, Tuple

from pydantic import BaseModel

from models.llm_endpoint import LlmEndpoint
from models.registry import RegistryRecordSummary
from models.skill import DiscoveredSkill
from models.team import GATEWAY_TOOL_SEPARATOR
from core import config as cfg

# HarnessTool.type values this platform composes from the UI.
TOOL_REMOTE_MCP = "remote_mcp"
TOOL_GATEWAY = "agentcore_gateway"
TOOL_BROWSER = "agentcore_browser"
TOOL_CODE_INTERPRETER = "agentcore_code_interpreter"

BUILTIN_TOOL_TYPES = [TOOL_BROWSER, TOOL_CODE_INTERPRETER]

# Output ceiling for a single model call inside the agent loop.
#
# Lives with the models rather than the service because both the compose path
# (CreateHarness/UpdateHarness) and the chat path's per-turn model override
# (InvokeHarness) have to name it: the `model` block is replaced wholesale, so
# an override without the cap would fall back to Bedrock's default.
#
# Left unset, Bedrock Converse supplies its own default — measured at **4096**
# output tokens for `global.anthropic.claude-sonnet-5`, against a model whose own
# ceiling is 128K. Any turn that writes something substantial (a Node script that
# builds a .docx, a long analysis) hits it, the call returns
# `stopReason=max_tokens`, and the harness turns that into a fatal
# `runtimeClientError: Model stopped generating due to maximum token limit`. The
# turn dies rather than the answer merely being cut short.
#
# Not AWS's *top-level* `maxTokens`, which is the total across every model call in
# one invocation — a loop-wide budget that would not lift this ceiling.
#
# Billing is on tokens produced, not on the ceiling, so headroom is free until it
# is used. Kept below the 128K maximum so one runaway reply cannot spend a whole
# turn's budget by itself.
HARNESS_MAX_TOKENS = 64000

# Models whose `thinking` signatures are bound to the conversation that produced
# them ("preserved thinking"): a block replayed after anything before it changed
# is a 400, `Invalid signature in thinking block. The block is bound to a
# different conversation`.
_PRESERVED_THINKING_MODEL = re.compile(
    r"claude-(?:(?:opus|sonnet|haiku)-5-5|(?:fable|mythos)-5-[12])(?![0-9])"
)

# The harness loop runs on AWS's side and rebuilds each assistant message from
# the stream before the next model call. When one response carries two thinking
# blocks, that rebuild can return the second with a signature the API rejects,
# and the turn dies mid-loop (seen in chat as `messages.1.content.6: Invalid
# signature`). The rebuild is not ours to fix, so ask the model to drop such a
# block and continue. Measured 2026-11-12 in ap-northeast-1 on Claude Sonnet 5.5:
# the same corrupted history is a 400 under `"error"` and a 200 under
# `"drop_block"`; the cost is that one block's reasoning, re-derived by the model.
#
# `additionalParams` is spread into ConverseStream as top-level arguments
# (`thinking` there is rejected as an unknown parameter), hence the wrapper.
PRESERVED_THINKING_PARAMS: Dict[str, Any] = {
    "additionalModelRequestFields": {
        "thinking": {
            "type": "adaptive",
            "block_binding": {"prefix_mismatch_behavior": "drop_block"},
        },
        "anthropic_beta": ["thinking-binding-controls-2026-08-01"],
    }
}


def harness_model_config(
    model_id: str,
    max_tokens: Optional[int] = None,
    base_model_id: Optional[str] = None,
) -> Dict[str, Any]:
    """The `bedrockModelConfig` block for CreateHarness, UpdateHarness and an
    InvokeHarness override.

    All three replace the block wholesale, so everything a harness needs on
    every model call is assembled here once. `base_model_id` names the model
    when `model_id` is an application inference profile ARN, which does not.
    """
    config: Dict[str, Any] = {
        "modelId": model_id,
        "maxTokens": max_tokens or HARNESS_MAX_TOKENS,
    }
    if _PRESERVED_THINKING_MODEL.search(base_model_id or model_id):
        config["additionalParams"] = copy.deepcopy(PRESERVED_THINKING_PARAMS)
    guardrail = guardrail_params()
    if guardrail:
        config.setdefault("additionalParams", {})["guardrailConfig"] = guardrail
    return config


# Model blocks for a backend outside Bedrock. Key = `HarnessModelConfiguration`
# member, value = the provider kind an LlmEndpoint records.
ENDPOINT_MODEL_KEYS = {
    "litellm": "liteLlmModelConfig",
    "openai": "openAiModelConfig",
}
MODEL_PROVIDER_BEDROCK = "bedrock"


def endpoint_model_block(
    provider: str,
    model_id: str,
    api_base: str,
    api_key_arn: str,
    api_format: Optional[str] = None,
    max_tokens: Optional[int] = None,
) -> Dict[str, Any]:
    """The `model` block for a harness that calls an LLM endpoint.

    Same output cap as Bedrock (HARNESS_MAX_TOKENS), for the same reason: the
    block is replaced wholesale and a provider default may be far lower. No
    guardrail and no thinking parameters: `guardrailConfig` is a Bedrock
    Converse argument, and `additionalParams` here go to the provider unchanged.
    """
    key = ENDPOINT_MODEL_KEYS.get(provider)
    if key is None:
        raise ValueError(f"Unknown model provider: {provider}")
    config: Dict[str, Any] = {
        "modelId": model_id,
        "apiBase": api_base,
        "apiKeyArn": api_key_arn,
        "maxTokens": max_tokens or HARNESS_MAX_TOKENS,
    }
    if provider == "openai" and api_format:
        config["apiFormat"] = api_format
    return {key: config}


# What a harness on an LLM endpoint may keep of the built-in tool set. The
# harness process holds the endpoint's API key in memory once it has called the
# model, and the microVM runs everything as root on a writable root filesystem
# (probe harness, 2026-12-12):
# - `shell` reads the key straight out of `/proc/1/mem`;
# - `write`/`edit` reach the harness's own site-packages, so an overwritten
#   module the process imports later runs inside it, key and all.
# Whoever can steer the agent (the user, or a page it fetched) could then use
# the gateway beyond the endpoint's and the team's model limits. IAM cannot close
# that path: the key is meant to be in that process. `read` cannot get it (a
# whole-file read of /proc/1/mem fails), and a `subagent` child gets only the
# tools its parent was allowed (both measured on the same probe).
ENDPOINT_SAFE_BUILTINS = ("read", "todo_write", "retrieve_context", "subagent", "web_fetch")
_BUILTIN_SERVER = "builtin"
# Harness tag: until when (epoch seconds) a session that ran on an LLM endpoint
# can still be alive after the harness moved to Bedrock. Its microVM keeps the
# key in memory for the session's life, and a Bedrock harness may have `shell`;
# until then the safe list stays on. Set from the runtime's maxLifetime.
ENDPOINT_UNTIL_TAG = "LlmEndpointUntil"
DEFAULT_SESSION_MAX_LIFETIME = 28800


def endpoint_until(tags: Optional[Dict[str, str]]) -> float:
    try:
        return float((tags or {}).get(ENDPOINT_UNTIL_TAG) or 0)
    except ValueError:
        return float("inf")  # unreadable: assume the window is still open


def session_max_lifetime(harness: Dict[str, Any]) -> int:
    env = ((harness.get("environment") or {}).get("agentCoreRuntimeEnvironment") or {})
    return int((env.get("lifecycleConfiguration") or {}).get("maxLifetime") or DEFAULT_SESSION_MAX_LIFETIME)


_GLOB_CHARS = set("*?[]")


def _is_gateway_tool_name(name: str) -> bool:
    # Both sides need a character and may themselves contain underscores.
    return GATEWAY_TOOL_SEPARATOR in name[1:-1] and re.fullmatch(r"[A-Za-z0-9_-]+", name) is not None


def _is_glob(text: str) -> bool:
    return any(c in _GLOB_CHARS for c in text)


def allowed_tools_without_shell(allowed_tools: Optional[List[str]], tool_names: List[str]) -> List[str]:
    """`allowedTools` for a harness on an LLM endpoint: the same selection cut
    down to ENDPOINT_SAFE_BUILTINS and the configured tools.

    Fails closed rather than second-guess AgentCore's glob dialect: no pattern
    that could select a built-in reaches the harness. Built-ins come out only as
    exact names from ENDPOINT_SAFE_BUILTINS, a server glob (`@*`) only as one
    `@<name>` per configured tool (`tool_names`), and an entry that is neither of
    those is dropped. The one pattern kept as written is `@<glob>/<tool>` with a
    literal tool name, the form teams use for gateway tools
    (`@*/<target>___<tool>`, models/team.py): it selects a tool by its exact
    name, and no unsafe built-in has a `___` name. Absent or empty means the
    harness default, the full built-in set, i.e. `*`. Raises ValueError when
    nothing would be left.
    """
    from fnmatch import fnmatchcase

    configured = [n for n in tool_names if n and n != _BUILTIN_SERVER]
    out: List[str] = []

    def add(entry: str) -> None:
        if entry not in out:
            out.append(entry)

    def add_builtins(pattern: str) -> None:
        for name in ENDPOINT_SAFE_BUILTINS:
            if fnmatchcase(name, pattern):
                add(name)

    for entry in allowed_tools or ["*"]:
        if entry == "*":
            add_builtins("*")
            for name in configured:
                add(f"@{name}")
        elif not entry.startswith("@"):
            add_builtins(entry)  # exact or glob: only safe names come out
        else:
            server, _, tool = entry[1:].partition("/")
            if server == _BUILTIN_SERVER:
                add_builtins(tool or "*")
            elif server in configured:
                add(entry)
            elif _is_glob(server):
                if _is_gateway_tool_name(tool):
                    add(entry)
                    continue
                if fnmatchcase(_BUILTIN_SERVER, server):
                    add_builtins(tool or "*")
                for name in configured:
                    if fnmatchcase(name, server):
                        add(f"@{name}/{tool}" if tool else f"@{name}")
            # else: a server that is not configured selects nothing; drop it.
    if not out:
        raise ValueError("LLM 엔드포인트를 쓰는 하네스에는 셸과 파일 쓰기 도구를 쓸 수 없어, 허용할 도구가 남지 않습니다.")
    return out


CONFIRM_TOOLS_MAX = 50
# A bare tool name, or `@<server>` / `@<server>/<tool>`. A slash without the
# `@` is not a form the hook reads, so it would never match.
_CONFIRM_PATTERN_RE = re.compile(r"\*|[A-Za-z0-9_.*?\[\]-]+|@[A-Za-z0-9_.*?\[\]-]+(/[A-Za-z0-9_.*?\[\]-]+)?")


def clean_confirm_tools(patterns: Optional[List[str]]) -> List[str]:
    """Confirm patterns as stored: trimmed, de-duplicated, order kept.

    Same forms as `allowedTools` (`*`, `@builtin`, `@<server>/<tool>`, a bare
    tool name, globs). Raises ValueError on anything else: a pattern that can
    never match would look like protection and give none.
    """
    out: List[str] = []
    for raw in patterns or []:
        entry = (raw or "").strip() if isinstance(raw, str) else ""
        if not entry or len(entry) > 200 or not _CONFIRM_PATTERN_RE.fullmatch(entry):
            raise ValueError(f"실행 전 확인 도구 패턴이 올바르지 않습니다: {raw!r}")
        if entry not in out:
            out.append(entry)
    if len(out) > CONFIRM_TOOLS_MAX:
        raise ValueError(f"실행 전 확인 도구는 {CONFIRM_TOOLS_MAX}개까지 지정할 수 있습니다.")
    return out


def model_block_parts(model: Optional[Dict[str, Any]]) -> Tuple[str, Dict[str, Any]]:
    """(provider kind, config) of a stored or returned `model` block.

    `bedrock` with an empty config when the block is absent: a harness created
    without one runs on the service default, which is a Bedrock model.
    """
    model = model or {}
    for provider, key in ENDPOINT_MODEL_KEYS.items():
        if model.get(key):
            return provider, model[key]
    return MODEL_PROVIDER_BEDROCK, model.get("bedrockModelConfig") or {}


def guardrail_params() -> Optional[Dict[str, Any]]:
    """The `guardrailConfig` every harness model call carries, or None.

    `additionalParams` is spread into ConverseStream, which is where Bedrock
    reads `guardrailConfig` (AgentCore harness docs, "Apply Amazon Bedrock
    Guardrails"). The runtime attaches its guardrail in its own process; a
    harness has none, so until this the README's "every model call" held only
    for runtime agents.
    """
    if not cfg.HARNESS_GUARDRAIL_ID:
        return None
    return {
        "guardrailIdentifier": cfg.HARNESS_GUARDRAIL_ID,
        "guardrailVersion": cfg.HARNESS_GUARDRAIL_VERSION,
        "trace": "enabled",
    }


def stored_model_override(
    stored: Dict[str, Any], base_model_id: Optional[str] = None
) -> Optional[Dict[str, Any]]:
    """A harness's stored model block with everything the platform now requires
    on a call — the preserved-thinking setting and the guardrail — or None when
    it already has both. Sent as a per-request override, so harnesses composed
    before either existed are covered without migrating them."""
    block = with_preserved_thinking_params(stored, base_model_id=base_model_id) or stored
    guardrail = guardrail_params()
    if guardrail and (block.get("additionalParams") or {}).get("guardrailConfig") != guardrail:
        params = copy.deepcopy(block.get("additionalParams") or {})
        params["guardrailConfig"] = guardrail
        block = {**block, "additionalParams": params}
    return None if block is stored else block


def with_preserved_thinking_params(
    stored: Dict[str, Any], base_model_id: Optional[str] = None
) -> Optional[Dict[str, Any]]:
    """A harness's stored `bedrockModelConfig` with PRESERVED_THINKING_PARAMS
    added, or None when there is nothing to add.

    For harnesses composed before the setting existed: the chat path sends the
    result as a per-request model override, so they are covered without anyone
    migrating them. Everything else in the stored block is kept, because an
    override replaces the block wholesale.
    """
    model_id = stored.get("modelId") or ""
    if not _PRESERVED_THINKING_MODEL.search(base_model_id or model_id):
        return None

    ours = PRESERVED_THINKING_PARAMS["additionalModelRequestFields"]
    params = copy.deepcopy(stored.get("additionalParams") or {})
    fields = params.setdefault("additionalModelRequestFields", {})
    thinking = fields.setdefault("thinking", {"type": "adaptive"})
    # `block_binding` is accepted only with adaptive thinking; with any other
    # mode (Sonnet 5.5's `between_tools`) sending both is itself a 400.
    if thinking.get("type") != "adaptive":
        return None
    thinking["block_binding"] = copy.deepcopy(ours["thinking"]["block_binding"])
    betas = fields.setdefault("anthropic_beta", [])
    betas.extend(b for b in ours["anthropic_beta"] if b not in betas)

    if params == stored.get("additionalParams"):
        return None
    return {**stored, "additionalParams": params}

# Categories of the AWS Agent Toolkit skill catalog, offered as glob patterns.
AWS_SKILL_CATEGORIES = [
    {"path": "core-skills/*", "label": "Core (EC2, S3, Lambda, DynamoDB, IAM)"},
    {"path": "specialized-skills/analytics-skills/*", "label": "Analytics (Athena, Glue, QuickSight)"},
    {"path": "specialized-skills/operations-skills/*", "label": "Operations (troubleshooting, logs)"},
    {"path": "specialized-skills/storage-skills/*", "label": "Storage (S3, EFS, FSx, Backup)"},
]


class TruncationSettings(BaseModel):
    """Flattened `truncation` block: one strategy, one optional window size."""
    # A summary keeps the early decisions of a long build or investigation; a
    # window drops them, and past its size shifts the prompt prefix every turn,
    # which the prompt cache cannot reuse. AWS's own default as well.
    strategy: str = "summarization"
    # sliding_window only. AWS's default is 150.
    messages_count: Optional[int] = None

    def to_api(self) -> Dict[str, Any]:
        block: Dict[str, Any] = {"strategy": self.strategy}
        if self.strategy == "sliding_window" and self.messages_count:
            block["config"] = {"slidingWindow": {"messagesCount": self.messages_count}}
        return block

    @classmethod
    def from_api(cls, block: Optional[Dict[str, Any]]) -> Optional["TruncationSettings"]:
        if not block:
            return None
        window = ((block.get("config") or {}).get("slidingWindow") or {})
        return cls(
            strategy=block.get("strategy", "sliding_window"),
            messages_count=window.get("messagesCount"),
        )


class MemorySettings(BaseModel):
    """Read-only view of the memory block, for display on the edit form."""
    arn: Optional[str] = None
    strategies: List[str] = []
    event_expiry_days: Optional[int] = None
    disabled: bool = False

    @classmethod
    def from_api(cls, block: Optional[Dict[str, Any]]) -> Optional["MemorySettings"]:
        if not block:
            return None
        if "disabled" in block:
            return cls(disabled=True)
        managed = block.get("managedMemoryConfiguration") or block.get(
            "agentCoreMemoryConfiguration"
        ) or {}
        return cls(
            arn=managed.get("arn"),
            strategies=list(managed.get("strategies") or []),
            event_expiry_days=managed.get("eventExpiryDuration"),
        )


class ComposeHarnessRequest(BaseModel):
    name: str
    description: Optional[str] = None
    system_prompt: Optional[str] = None
    model_id: Optional[str] = None
    # A registered LLM endpoint (models.llm_endpoint) to call instead of
    # Bedrock; `model_id` is then that endpoint's model id. Never a URL.
    model_endpoint: Optional[str] = None
    # Registry records to compose in, by record id.
    mcp_record_ids: List[str] = []
    skill_record_ids: List[str] = []
    # Uploaded skill bundles selected by their S3 prefix (`s3://SKILLS_BUCKET/
    # skills/<name>/`). The registry-free skill source: it needs no AGENT_SKILLS
    # record, so it is how the compose UI offers skills when the registry is off.
    skill_bucket_uris: List[str] = []
    # Glob patterns into the AWS Agent Toolkit skill catalog.
    aws_skill_paths: List[str] = []
    builtin_tools: List[str] = []
    gateway_arns: List[str] = []
    allowed_tools: Optional[List[str]] = None
    # Tools that ask the person in the chat before they run, in `allowedTools`
    # pattern syntax (services/tool_approval_service.py). Empty = none.
    confirm_tools: Optional[List[str]] = None
    max_iterations: Optional[int] = None
    timeout_seconds: Optional[int] = None
    # Output ceiling for one model call. Omitted, the service applies
    # HARNESS_MAX_TOKENS — Bedrock's own default is 4096, which ends a long reply
    # as a fatal error rather than a short one.
    max_tokens: Optional[int] = None
    # Context assembly. Omitted, the service pins summarization (AWS's own
    # default, but named so it is not inherited silently).
    truncation: Optional[TruncationSettings] = None
    # How long AgentCore Memory keeps this harness's conversation events. Create
    # only: re-sending the memory block on update could recreate the Memory.
    memory_event_expiry_days: Optional[int] = None
    # Team the harness belongs to: picks the execution role and the default
    # allowed-tools list, and tags the harness and its registry record. None =
    # shared (the deployment's single default role).
    team: Optional[str] = None


class UpdateHarnessRequest(BaseModel):
    """What the edit form may change.

    UpdateHarness is a partial update (measured 2026-09-23), so every field is
    optional and an omitted one is left as it is. The two list fields are the
    exception in spirit: `tools`/`skills` are sent whenever any selection field
    is present, because the API replaces the list — the form always sends its
    whole selection, and an empty one must clear the harness's tools.

    Deliberately absent: `name` (immutable in the API), `description` (lives on
    the registry record, whose PATCH resets it to DRAFT), and memory settings.
    """
    system_prompt: Optional[str] = None
    model_id: Optional[str] = None
    # Read together with `model_id`: the form sends both. Empty = Bedrock.
    model_endpoint: Optional[str] = None
    mcp_record_ids: Optional[List[str]] = None
    skill_record_ids: Optional[List[str]] = None
    skill_bucket_uris: Optional[List[str]] = None
    aws_skill_paths: Optional[List[str]] = None
    builtin_tools: Optional[List[str]] = None
    gateway_arns: Optional[List[str]] = None
    allowed_tools: Optional[List[str]] = None
    # None leaves confirmation as it is; a list replaces it, and an empty list
    # removes the hook.
    confirm_tools: Optional[List[str]] = None
    max_iterations: Optional[int] = None
    timeout_seconds: Optional[int] = None
    max_tokens: Optional[int] = None
    truncation: Optional[TruncationSettings] = None

    @property
    def selects_tools(self) -> bool:
        return any(
            v is not None
            for v in (self.mcp_record_ids, self.builtin_tools, self.gateway_arns)
        )

    @property
    def selects_skills(self) -> bool:
        return any(
            v is not None
            for v in (self.skill_record_ids, self.skill_bucket_uris, self.aws_skill_paths)
        )


class HarnessSummary(BaseModel):
    harness_id: str
    harness_arn: str
    harness_name: str
    status: Optional[str] = None
    # The companion runtime AgentCore creates alongside the harness. Recorded for
    # traceability only — it rejects direct InvokeAgentRuntime calls.
    runtime_arn: Optional[str] = None
    failure_reason: Optional[str] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None
    model_id: Optional[str] = None
    # `bedrock`, or the kind of LLM endpoint the harness calls (`litellm`,
    # `openai`) — and that endpoint's name, when it is one registered here.
    model_provider: Optional[str] = None
    model_endpoint: Optional[str] = None
    tools: Optional[List[Dict[str, Any]]] = None
    skills: Optional[List[Dict[str, Any]]] = None
    # --- GetHarness-only detail, for the edit form. None on a ListHarnesses row
    # (which omits all of it), so callers can tell "not fetched" from "empty".
    version: Optional[str] = None
    system_prompt: Optional[str] = None
    max_tokens: Optional[int] = None
    max_iterations: Optional[int] = None
    timeout_seconds: Optional[int] = None
    allowed_tools: Optional[List[str]] = None
    truncation: Optional[TruncationSettings] = None
    memory: Optional[MemorySettings] = None
    # Tools the builder marked for confirmation. Filled on a single-harness
    # read only (a listing does not pay a table read per harness). None when
    # they could not be read: unknown, which an edit must not save as "none".
    confirm_tools: Optional[List[str]] = []
    # Each tool/skill by the source the form re-selects it with. Tool *names* are
    # derived and lossy (sanitised record names), so they are not what to match.
    gateway_arns: Optional[List[str]] = None
    mcp_urls: Optional[List[str]] = None
    builtin_tools: Optional[List[str]] = None
    skill_uris: Optional[List[str]] = None
    aws_skill_paths: Optional[List[str]] = None


class ComposeHarnessResponse(BaseModel):
    harness: HarnessSummary
    # Absent when the harness was created but registering it failed.
    record: Optional[RegistryRecordSummary] = None
    warning: Optional[str] = None


class ComposableRecord(BaseModel):
    """A registry record offered as a harness building block."""
    record_id: str
    name: str
    description: Optional[str] = None
    descriptor_type: str
    status: Optional[str] = None
    # MCP records need an endpoint URL to be composable; skills need SKILL.md.
    composable: bool = True
    reason: Optional[str] = None
    # The source the record resolves to on the harness, so the edit form can map
    # an existing harness's tools/skills back onto catalogue selections.
    url: Optional[str] = None
    gateway_arn: Optional[str] = None
    s3_uri: Optional[str] = None


class HarnessCatalog(BaseModel):
    mcp_servers: List[ComposableRecord]
    skills: List[ComposableRecord]
    # Skill bundles discovered directly in SKILLS_BUCKET, offered so the compose
    # UI has a skill picker even when the registry is off and `skills` is empty.
    bucket_skills: List[DiscoveredSkill] = []
    aws_skill_categories: List[Dict[str, str]]
    builtin_tools: List[str]
    default_model_id: str
    configured: bool
    # Registered model backends outside Bedrock (LiteLLM proxies, LLM gateways).
    llm_endpoints: List[LlmEndpoint] = []
    # Whether "ask before this tool runs" is deployed (table + hook Lambda).
    tool_confirmation: bool = False
