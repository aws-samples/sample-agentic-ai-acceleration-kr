"""
AgentCore Managed Agent Harness client.

A harness runs the agent loop on the AWS side, so it is invoked through
InvokeHarness rather than InvokeAgentRuntime — its companion runtime explicitly
rejects direct invocation. Unlike InvokeAgentRuntime, InvokeHarness returns a
decoded boto3 event stream rather than SSE bytes.
"""
import asyncio
import logging
import time
import traceback
from typing import Any, AsyncIterator, Dict, List, Optional, Tuple

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from agents.agentcore_client import close_stream_response, iter_blocking_stream, open_stream_with_retry, stream_boto_config
from agents.agent_config import AgentConfig
from agents.base import AgentClient
from agents.formatters.event_formatter import EventFormatter
from agents.harness_event_adapter import HarnessEventAdapter
from agents.message_utils import MessageUtils
from models.harness import (
    ENDPOINT_SAFE_BUILTINS,
    MODEL_PROVIDER_BEDROCK,
    allowed_tools_without_shell,
    endpoint_until,
    harness_model_config,
    model_block_parts,
    stored_model_override,
)

logger = logging.getLogger(__name__)

# harness ARN -> (read at, the model override its stored definition needs, or
# None). Process-wide, because a client is built per request. Only successful
# reads are kept: a failed one must be retried on the next turn, not remembered
# as "needs nothing". The TTL is how long an edit to the harness's model takes
# to reach this path.
_STORED_OVERRIDES: Dict[str, Tuple[float, Optional[Dict[str, Any]]]] = {}
_STORED_OVERRIDE_SECONDS = 300.0

# harness ARN -> (read at, the `allowedTools` to send, or None). Same lifetime
# as _STORED_OVERRIDES; its own GetHarness (plus tags for a Bedrock harness). An endpoint harness must never run with a
# built-in that reaches its API key (models/harness.ENDPOINT_SAFE_BUILTINS); the
# server writes a safe list, and this catches a harness whose stored list is not
# one: composed before that rule, or edited outside the server.
_TOOL_OVERRIDES: Dict[str, Tuple[float, Optional[List[str]]]] = {}

# harness ARN -> (read at, GetHarness's `harness`). One read feeds both checks
# above, so a turn costs at most one GetHarness per harness per TTL.
_HARNESS_READS: Dict[str, Tuple[float, Dict[str, Any]]] = {}

# The read sits in front of the first model token, so it gives up quickly; a
# miss fails closed on the tool list and skips the model-block protection for
# that one turn.
_CONTROL_CONFIG = Config(connect_timeout=3, read_timeout=5, retries={"max_attempts": 2})


def endpoint_tools_override(
    harness: Dict[str, Any], exact: bool = True, endpoint_until: float = 0.0
) -> Optional[List[str]]:
    """The `allowedTools` a turn has to send for this stored harness, or None
    when none is needed.

    `exact` says the stored definition is the version that will run (DEFAULT,
    READY). When it is not, the running version is unknown and could be an
    endpoint one, so the safe list goes regardless of the stored provider. A
    Bedrock harness also gets it while `endpoint_until` (ENDPOINT_UNTIL_TAG) is
    ahead: this thread's microVM may be one that held the key.
    """
    if (
        exact
        and model_block_parts(harness.get("model"))[0] == MODEL_PROVIDER_BEDROCK
        and endpoint_until <= time.time()
    ):
        return None
    stored = harness.get("allowedTools")
    names = [t["name"] for t in harness.get("tools") or [] if t.get("name")]
    try:
        safe = allowed_tools_without_shell(stored, names)
    except ValueError:
        # Nothing safe is left; the least that still runs the turn.
        safe = ["todo_write"]
    return None if exact and stored == safe else safe


# How much of a conversation is sent to a harness that keeps no memory.
HISTORY_MAX_CHARS = 120_000


class HarnessClient(AgentClient):
    """Client for agents backed by an AgentCore managed harness."""

    bind_app_sources = False

    def __init__(
        self,
        harness_arn: Optional[str] = None,
        qualifier: Optional[str] = None,
        region_name: Optional[str] = None,
    ):
        self.harness_arn = harness_arn or ""
        self.qualifier = qualifier
        self.region_name = AgentConfig.get_region(region_name)
        # Same streaming-gap reasoning as the runtime client: a harness pauses
        # while its AWS-side tools run, and the default 60s read timeout would
        # sever a long turn.
        self.agentcore_client = boto3.client(
            "bedrock-agentcore",
            region_name=self.region_name,
            config=stream_boto_config(),
        )
        # Built on first use: only a turn that has to read the harness's stored
        # definition needs them.
        self.control_client: Any = None
        self.bedrock_client: Any = None

    def _new_control_client(self) -> Any:
        return boto3.client(
            "bedrock-agentcore-control", region_name=self.region_name, config=_CONTROL_CONFIG
        )

    def _base_model_id(self, model_id: str) -> str:
        """The model an application inference profile ARN routes to; else the id."""
        if ":application-inference-profile/" not in model_id:
            return model_id
        if self.bedrock_client is None:
            self.bedrock_client = boto3.client(
                "bedrock", region_name=self.region_name, config=_CONTROL_CONFIG
            )
        profile = self.bedrock_client.get_inference_profile(inferenceProfileIdentifier=model_id)
        for model in profile.get("models") or []:
            arn = str(model.get("modelArn") or "")
            if "/" in arn:
                return arn.rsplit("/", 1)[-1]
        return model_id

    def _stored_model_override(self, harness_arn: str) -> Optional[Dict[str, Any]]:
        """The `bedrockModelConfig` to send for a harness whose stored definition
        predates PRESERVED_THINKING_PARAMS, or None when it needs none.

        `create_harness`/`update_harness` write the setting into the definition,
        but a harness composed by an older build of this server does not have it
        and would keep failing mid-turn on a thinking signature. Rather than ask
        every deployment to migrate its harnesses, read the stored block and
        resend it with the setting for this request. Blocking; never raises.
        """
        hit = _STORED_OVERRIDES.get(harness_arn)
        if hit and time.monotonic() - hit[0] < _STORED_OVERRIDE_SECONDS:
            return hit[1]
        try:
            if self.control_client is None:
                self.control_client = self._new_control_client()
            if self.control_client is None:
                return None
            harness = self._read_harness(harness_arn)
            # GetHarness reports the newest version, which DEFAULT serves only
            # once it is READY. Until then the stored block is not what runs.
            if harness.get("status") != "READY":
                return None
            stored = (harness.get("model") or {}).get("bedrockModelConfig") or {}
            override = None
            if stored.get("modelId"):
                override = stored_model_override(
                    stored, base_model_id=self._base_model_id(stored["modelId"])
                )
        except Exception as exc:
            logger.warning(
                "Could not read harness %s for its model block; this turn runs "
                "on the stored definition as is: %s",
                harness_arn,
                exc,
            )
            return None
        _STORED_OVERRIDES[harness_arn] = (time.monotonic(), override)
        return override

    def _read_harness(self, harness_arn: str, fresh: bool = False) -> Dict[str, Any]:
        """GetHarness for this ARN, cached for _STORED_OVERRIDE_SECONDS unless
        `fresh`. Raises."""
        hit = _HARNESS_READS.get(harness_arn)
        if not fresh and hit and time.monotonic() - hit[0] < _STORED_OVERRIDE_SECONDS:
            return hit[1]
        # GetHarness takes the id, the last path segment of the ARN.
        harness = self.control_client.get_harness(
            harnessId=harness_arn.rsplit("/", 1)[-1]
        ).get("harness") or {}
        _HARNESS_READS[harness_arn] = (time.monotonic(), harness)
        return harness

    def turn_limit_seconds(self) -> Optional[int]:
        """The harness's `timeoutSeconds`, or None when it has none or cannot be
        read. Blocking; never raises.

        Read for a tool confirmation card: a hook may wait past this limit, but
        the harness then refuses the tool and ends the turn with
        `timeout_exceeded` (probe harness, 2026-12-13), so an answer given after
        it runs nothing.
        """
        try:
            if self.control_client is None:
                self.control_client = self._new_control_client()
            if self.control_client is None:
                return None
            limit = self._read_harness(self.harness_arn).get("timeoutSeconds")
            return int(limit) if limit else None
        except Exception as exc:
            logger.warning("Could not read the turn limit of %s: %s", self.harness_arn, exc)
            return None

    def turn_context(self, harness_arn: str, qualifier: Optional[str] = None) -> Dict[str, Any]:
        """What a turn's pass says about this harness: its id, the name of the
        role its tool calls arrive under, and the gateways attached to it.
        Resolve the endpoint's serving version on every turn, including DEFAULT
        during a rollout. An endpoint without a live version cannot vouch for a
        role or its tools.
        """
        harness = self._live_harness(harness_arn, qualifier)
        gateway_ids: List[str] = []
        for tool in harness.get("tools") or []:
            config = (tool.get("config") or {}).get("agentCoreGateway") if isinstance(tool, dict) else None
            arn = (config or {}).get("gatewayArn") if isinstance(config, dict) else None
            if arn and arn.rsplit("/", 1)[-1] not in gateway_ids:
                gateway_ids.append(arn.rsplit("/", 1)[-1])
        return {
            "harness_id": harness_arn.rsplit("/", 1)[-1],
            "role_name": (harness.get("executionRoleArn") or "").rsplit("/", 1)[-1],
            "gateway_ids": gateway_ids,
        }

    def _live_harness(self, harness_arn: str, qualifier: Optional[str]):
        if self.control_client is None:
            self.control_client = self._new_control_client()
        harness_id = harness_arn.rsplit("/", 1)[-1]
        endpoint = self.control_client.get_harness_endpoint(
            harnessId=harness_id, endpointName=qualifier or self.qualifier or "DEFAULT",
        ).get("endpoint") or {}
        version = endpoint.get("liveVersion")
        if not version:
            raise ValueError("The harness endpoint has no live version")
        return self.control_client.get_harness(harnessId=harness_id, harnessVersion=version)["harness"]

    def _tools_override(self, harness_arn: str, qualifier: Optional[str]) -> Optional[List[str]]:
        """endpoint_tools_override for this harness. Blocking; never raises.

        Fails closed: when the definition or, for a Bedrock harness, its tags
        cannot be read, the turn runs on the safe built-ins alone. Only a READY
        read of DEFAULT describes what will run and is cached; a named qualifier
        or a harness mid-update gets the safe list, read every turn.
        """
        default = not qualifier or qualifier == "DEFAULT"
        hit = _TOOL_OVERRIDES.get(harness_arn) if default else None
        if hit and time.monotonic() - hit[0] < _STORED_OVERRIDE_SECONDS:
            return hit[1]
        try:
            if self.control_client is None:
                self.control_client = self._new_control_client()
            harness = self._read_harness(harness_arn)
        except Exception as exc:
            logger.warning(
                "Could not read harness %s for its tool list; this turn runs on the "
                "safe built-ins only: %s",
                harness_arn,
                exc,
            )
            return list(ENDPOINT_SAFE_BUILTINS)
        exact = default and harness.get("status") == "READY"
        until = 0.0
        if exact and model_block_parts(harness.get("model"))[0] == MODEL_PROVIDER_BEDROCK:
            try:
                tags = self.control_client.list_tags_for_resource(resourceArn=harness_arn).get("tags")
            except Exception as exc:
                logger.warning(
                    "Could not read harness %s tags; this turn runs on the safe built-ins only: %s",
                    harness_arn,
                    exc,
                )
                return list(ENDPOINT_SAFE_BUILTINS)
            until = endpoint_until(tags)
        override = endpoint_tools_override(harness, exact=exact, endpoint_until=until)
        if exact:
            _TOOL_OVERRIDES[harness_arn] = (time.monotonic(), override)
        return override

    @staticmethod
    def _latest_user_message(values: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Only the newest user message.

        The harness reloads prior turns from AgentCore Memory before it reasons,
        so resending the transcript would duplicate what it already has.
        """
        messages = values.get("messages", [])
        for msg in reversed(messages):
            if isinstance(msg, dict) and msg.get("type") in ("human", "user"):
                return MessageUtils.build_strands_conversation([msg])
        return []

    @staticmethod
    def _history(messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """The conversation itself, for a harness that keeps no memory.

        Text only: what its tools did is in its workspace. Newest first up to
        HISTORY_MAX_CHARS, then put in the shape the model takes: it starts with
        the person, and the two sides alternate (a turn that produced no text
        leaves two questions in a row, which become one).
        """
        kept: List[Dict[str, Any]] = []
        room = HISTORY_MAX_CHARS
        for message in reversed(MessageUtils.build_strands_conversation(messages)):
            text = "\n".join(b["text"] for b in message["content"] if (b.get("text") or "").strip())
            if not text:
                continue
            if kept and len(text) > room:
                break
            room -= len(text)
            if kept and kept[-1]["role"] == message["role"]:
                kept[-1]["content"][0]["text"] = f"{text}\n\n{kept[-1]['content'][0]['text']}"
            else:
                kept.append({"role": message["role"], "content": [{"text": text}]})
        kept.reverse()
        return kept[1:] if kept and kept[0]["role"] != "user" else kept

    async def execute_stream(
        self,
        thread_id: str,
        values: Dict[str, Any],
        config: Optional[Dict[str, Any]] = None,
        actor_id: Optional[str] = None,
        pass_key: Optional[str] = None,
        history: Optional[List[Dict[str, Any]]] = None,
    ) -> AsyncIterator[Dict[str, Any]]:
        """`history`: the stored conversation, for a harness that keeps no
        memory. An argument and not a `config` key: `config` carries whatever
        the browser sent."""
        harness_arn = (config.get("harness_arn") if config else None) or self.harness_arn
        if not harness_arn:
            yield EventFormatter.error("Harness ARN is required to invoke this agent.")
            return

        messages = self._history(history) if history else self._latest_user_message(values)
        if not messages:
            yield EventFormatter.error("No messages provided")
            return

        qualifier = (config.get("qualifier") if config else None) or self.qualifier

        # Reuse the runtime session id derivation: harness has the same 33-128
        # character requirement, and one session per thread keeps the microVM warm.
        from agents.agentcore_client import AgentCoreClient

        invoke_params: Dict[str, Any] = {
            "harnessArn": harness_arn,
            "runtimeSessionId": AgentCoreClient._session_id(thread_id),
            "messages": messages,
        }
        # Memory events are scoped by actorId + sessionId. Without an actor every
        # caller shares one memory scope; an empty string is rejected outright, so
        # omit the key when the identity is unknown.
        if actor_id:
            invoke_params["actorId"] = actor_id
        if qualifier and qualifier != "DEFAULT":
            invoke_params["qualifier"] = qualifier
        # AgentCore puts this on the `baggage` header of every gateway call the
        # harness makes, next to `harness.id` and `session.id` (measured on
        # 2026-12-13). The gate reads the pass key there: a harness has no other
        # channel to a gateway that its model does not write.
        if pass_key:
            invoke_params["baggage"] = f"platform.pass={pass_key}"

        # Per-turn overrides. InvokeHarness replaces `model`/`systemPrompt` for
        # this request only — no new harness version — so a thread can try the
        # same agent on another model or with a different prompt. A cleared form
        # field arrives as "" and means "no override". The model block is
        # swapped wholesale, so the per-call output cap has to ride along or the
        # override falls back to Bedrock's 4096 default (see HARNESS_MAX_TOKENS)
        # and loses the drop_block setting (see PRESERVED_THINKING_PARAMS).
        system_prompt = (config.get("system_prompt") or "").strip() if config else ""
        if system_prompt:
            invoke_params["systemPrompt"] = [{"text": system_prompt}]
        model_id = (config.get("model_id") or "").strip() if config else ""
        if model_id:
            invoke_params["model"] = {"bedrockModelConfig": harness_model_config(model_id)}
        elif not qualifier or qualifier == "DEFAULT":
            # Only DEFAULT: a named endpoint can pin an older version whose model
            # block GetHarness does not report, and overriding it would swap the
            # model under the caller.
            stored_override = await asyncio.to_thread(self._stored_model_override, harness_arn)
            if stored_override:
                invoke_params["model"] = {"bedrockModelConfig": stored_override}

        tools_override = await asyncio.to_thread(self._tools_override, harness_arn, qualifier)
        if tools_override:
            logger.warning(
                "Harness %s may run on an LLM endpoint with unsafe built-in tools; "
                "this turn runs with %s",
                harness_arn,
                tools_override,
            )
            invoke_params["allowedTools"] = tools_override

        # A harness cannot carry binary: InvokeHarness's content block has only
        # text/toolUse/toolResult/reasoningContent. The UI disables attachments for
        # harness agents, so this only fires for a stale client.
        for msg in values.get("messages", []):
            content = msg.get("content") if isinstance(msg, dict) else None
            if isinstance(content, list) and any(
                isinstance(b, dict) and b.get("type") == "attachment" for b in content
            ):
                logger.warning(
                    "Dropping attachment(s): a harness cannot receive binary content."
                )
                break

        # Pin the same tool definitions for both execution and UI provenance.
        # Reading the endpoint after InvokeHarness would race an endpoint rollout.
        app_tools = []
        if self.bind_app_sources:
            try:
                definition = await asyncio.to_thread(self._live_harness, harness_arn, qualifier)
                tools = definition.get("tools") or []
                if any(t.get("type") in ("remote_mcp", "agentcore_gateway") for t in tools):
                    invoke_params["tools"] = app_tools = tools
            except Exception:
                logger.warning("Could not bind MCP app sources for this turn", exc_info=True)
        adapter = HarnessEventAdapter(app_tools=app_tools)
        response = None

        try:
            logger.info(
                "Invoking harness %s (qualifier=%s) with %d message(s)",
                harness_arn,
                qualifier,
                len(messages),
            )
            response = await open_stream_with_retry(self.agentcore_client.invoke_harness, **invoke_params)

            # Off the loop's thread: a harness is silent while its tools run
            # inside AWS, and iterating this blocking stream directly would hold
            # the event loop for that whole gap — stalling every other request in
            # the process. See iter_blocking_stream.
            async for raw_event in iter_blocking_stream(response["stream"]):
                for event in adapter.adapt(raw_event):
                    yield event

            # Mid-loop stops are suppressed, so a stream that ends on one would
            # otherwise leave the message unpersisted and its spinner running.
            if adapter.started and not adapter.stopped:
                yield adapter.message_stop("end_turn")

        except ClientError as e:
            logger.error(f"Harness ClientError: {e}")
            error_code = e.response.get("Error", {}).get("Code", "Unknown")
            error_msg = e.response.get("Error", {}).get("Message", str(e))
            yield EventFormatter.error(
                error_message=f"Harness API error ({error_code}): {error_msg}",
                code=error_code,
            )
        except Exception as e:
            logger.error(f"Unexpected error in HarnessClient: {e}")
            logger.error(f"Traceback: {traceback.format_exc()}")
            yield EventFormatter.error(f"Unexpected error: {str(e)}")
        finally:
            if response is not None:
                await asyncio.to_thread(close_stream_response, response)

        yield EventFormatter.end("completed")
