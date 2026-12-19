"""Server-side binding of a chat turn to the execution target it may reach.

The stream request carries `agent_runtime_arn` / `harness_arn` / `qualifier`
from the browser. Those used to be invoked as sent, with only the record's
APPROVED status checked — so any signed-in user could point a thread at any
runtime or harness the server's role can invoke, approved record or not. The
target now comes from the registry record itself (or from the server's default
runtime when there is no record), and a client value that disagrees is refused.

Each turn reads its current approved revision. The stored record ID pins the
conversation to an agent, while the current revision determines the target and
its team even when a request repeats a previously authorized ARN.

Threads the retired basic-chat path pinned (`__basic_chat__`, no record) are
moved onto the default agent's record on their next turn; the model they were
pinned to is carried as the thread's override when it is still allowed.

"""
import logging
from typing import Any, Dict, Optional, Tuple

from core import config as cfg
from core.auth import AuthUser
from services.default_agent import default_record, is_default_record
from services.default_agent import _runtime_arn as _default_runtime_arn
from services.registry_service import RegistryNotConfigured, registry_enabled
from services.team_access import can_see, team_of, visibility_known

logger = logging.getLogger(__name__)

Target = Dict[str, Optional[str]]


class AgentTargetMismatch(Exception):
    """The request names an execution target the bound agent does not own.

    Mapped to 403 by the route: this is about what the caller may invoke, not a
    conflict with the thread's state (that is ThreadAgentMismatch, 409).
    """


class AgentNotApproved(AgentTargetMismatch):
    """The selected record has no current approved revision available for this turn."""


def _target(runtime_arn: Optional[str], harness_arn: Optional[str], qualifier: Optional[str]) -> Target:
    return {
        "agent_runtime_arn": runtime_arn or None,
        "harness_arn": harness_arn or None,
        "qualifier": qualifier or None,
    }


def _default_target(default_client: Any) -> Optional[Target]:
    runtime_arn = getattr(default_client, "agent_runtime_arn", None)
    if not runtime_arn:
        return None
    return _target(runtime_arn, None, getattr(default_client, "qualifier", None))


def _apply(config: Dict[str, Any], expected: Target) -> None:
    for key, value in expected.items():
        sent = config.get(key)
        if sent and sent != value:
            raise AgentTargetMismatch(
                f"{key} does not belong to the agent this turn is addressed to"
            )
        config[key] = value


def deployed_id_usable(record_id: str) -> bool:
    if not registry_enabled():
        return True
    default_arn = _default_runtime_arn(None)
    return bool(default_arn and record_id == f"deployed:{default_arn}")


def _resolve_record(record_id: str, registry_service: Any, name: str = "") -> Optional[Any]:
    """Read one revision for approval, team visibility, and invocation target."""
    try:
        if record_id.startswith("deployed:"):
            if not deployed_id_usable(record_id):
                raise AgentNotApproved("Choose an approved registry agent")
            from routes.registry import _deployed_detail
            return _deployed_detail(record_id)
        read = getattr(registry_service, "current_chattable_record", None) or registry_service.chattable_record
        record = read(record_id)
    except RegistryNotConfigured:
        return None
    except AgentNotApproved:
        raise
    except Exception as exc:
        raise AgentNotApproved(f"Agent record {record_id} could not be verified") from exc
    status = (getattr(record, "status", None) or "").upper()
    if status != "APPROVED":
        raise AgentNotApproved(f"Agent '{name or record_id}' is not approved for chat (status: {status or 'unknown'}).")
    return record


def _target_of(record: Any, default_client: Any) -> Optional[Target]:
    """The ARNs a resolved record points at."""
    runtime_arn = getattr(record, "agent_runtime_arn", None)
    harness_arn = getattr(record, "harness_arn", None)
    if not runtime_arn and not harness_arn:
        # A record that names no target is answered by the default runtime, as
        # it always was (`_client_for` falls back to it) — bind to that so a
        # client cannot slip a foreign ARN in under such a record.
        return _default_target(default_client)
    return _target(runtime_arn, harness_arn, getattr(record, "qualifier", None))


def _teams_enabled(team_service: Any) -> bool:
    try:
        strict = getattr(team_service, "list_for_authorization", None)
        return bool(strict()) if strict is not None else bool(getattr(team_service, "enabled", False))
    except Exception as exc:
        raise AgentTargetMismatch("Team access could not be verified") from exc


def _ensure_visible(
    record_id: str,
    team: Optional[str],
    caller: Optional[AuthUser],
    *,
    teams_enabled: bool,
    known: bool = True,
) -> None:
    if not can_see(team, caller, teams_enabled=teams_enabled, known=known):
        raise AgentTargetMismatch(f"Agent record {record_id} is not available to this user")


def _check_model_override(
    config: Dict[str, Any], caller: Optional[AuthUser], team_service: Any, record_team: Optional[str]
) -> None:
    """A per-turn `model_id` override (InvokeHarness `model`, the runtime
    payload's model) must be on the operator's global list, then on the team's
    when one applies. The global list is a ceiling for everyone, admins
    included — it is what the deployment was configured to run. The record's
    own team decides when it has one (that is the role the turn runs as);
    otherwise the caller's teams do."""
    model_id = config.get("model_id")
    if not isinstance(model_id, str) or not model_id.strip():
        return
    model_id = model_id.strip()
    if model_id not in cfg.ALLOWED_MODELS:
        raise AgentTargetMismatch(f"Model '{model_id}' is not allowed on this server")
    if team_service is None or not _teams_enabled(team_service):
        return
    if caller is None or caller.is_admin:
        return
    names = [record_team] if record_team else list(caller.teams)
    if not names:
        return
    try:
        limit = team_service.allowed_models_for(names)
    except Exception as exc:
        raise AgentTargetMismatch("Team model access could not be verified") from exc
    if limit is not None and model_id not in limit:
        raise AgentTargetMismatch(f"Model '{model_id}' is not allowed for your team")


def _bind_record(
    config: Dict[str, Any],
    record: Any,
    record_id: str,
    *,
    caller: Optional[AuthUser],
    team_service: Any,
    teams_enabled: bool,
    default_client: Any,
) -> Tuple[Dict[str, Any], Optional[Target]]:
    """Bind a turn to a record already resolved: visibility, model, target."""
    team = team_of(record)
    _ensure_visible(record_id, team, caller, teams_enabled=teams_enabled, known=visibility_known(record))
    _check_model_override(config, caller, team_service, team)
    config["record_team"] = team
    expected = _target_of(record, default_client)
    if expected is None:
        if config.get("agent_runtime_arn") or config.get("harness_arn"):
            raise AgentTargetMismatch("This agent has no configured target")
        return config, None
    _apply(config, expected)
    return config, expected


def _override_allowed(
    model_id: str, caller: Optional[AuthUser], team_service: Any, record_team: Optional[str]
) -> bool:
    """Whether `model_id` would pass _check_model_override for this caller."""
    try:
        _check_model_override({"model_id": model_id}, caller, team_service, record_team)
    except AgentTargetMismatch:
        return False
    return True


def _translate_legacy_basic_chat(
    config: Dict[str, Any],
    existing_thread: Any,
    registry_service: Any,
    caller: Optional[AuthUser],
    team_service: Any,
) -> Any:
    """Point a basic-chat turn at the default agent's record.

    Two shapes arrive: a thread the retired path pinned (`__basic_chat__`), and a
    request from a tab loaded before the retirement (`basic_chat: true`, no
    record id). Both become an ordinary turn on the default record.

    The model: an override the request names *and that differs from the
    thread's pin* is the user's choice and is checked like any override (403
    outside the lists). Anything else — the pin itself, the retired request
    field, or the web resending the pin it seeded into its override — is the
    pin coming back, and a pin is carried only if the global and team lists
    still allow it. Otherwise it is dropped and the thread answers with the
    agent's default model: refusing would leave the thread stuck on
    `__basic_chat__` with a 403 on every turn. `adopted_model_id` tells
    ThreadService what to write into the thread's override when it re-pins.
    """
    record = default_record(registry_service)
    if record is None:
        raise AgentTargetMismatch("The default agent is not deployed; this basic-chat thread cannot be continued")
    if not record.record_id.startswith("deployed:"):
        selected_arn = record.agent_runtime_arn
        record = _resolve_record(record.record_id, registry_service)
        if record is None or not is_default_record(record, selected_arn):
            raise AgentTargetMismatch("The selected default agent has changed")
    requested = config.get("registry_record_id")
    if requested and requested not in (cfg.LEGACY_BASIC_CHAT_RECORD_ID, record.record_id):
        raise AgentTargetMismatch("A basic-chat thread can only continue with the default agent")
    sent = (config.get("model_id") or "").strip()
    pinned = getattr(existing_thread, "basic_chat_model_id", None) or ""
    if sent and sent != pinned:
        # The user's own choice this turn: _check_model_override judges it.
        carried: Optional[str] = sent
    else:
        legacy = sent or (config.get("basic_chat_model_id") or "").strip() or pinned
        carried = (
            legacy
            if legacy and _override_allowed(legacy, caller, team_service, team_of(record))
            else None
        )
        if legacy and not carried:
            logger.info(
                "Legacy basic-chat model %s is no longer allowed; continuing with the agent's default", legacy
            )
    config.pop("basic_chat", None)
    config.pop("basic_chat_model_id", None)
    config["registry_record_id"] = record.record_id
    config["registry_agent_name"] = getattr(record, "name", "") or ""
    config["adopted_model_id"] = carried
    if carried:
        config["model_id"] = carried
    else:
        config.pop("model_id", None)
    return record


def bind_execution(
    config: Optional[Dict[str, Any]],
    *,
    existing_thread: Any = None,
    registry_service: Any,
    default_client: Any,
    caller: Optional[AuthUser] = None,
    team_service: Any = None,
) -> Tuple[Dict[str, Any], Optional[Target]]:
    """Decide the execution target of a turn.

    Returns the request config with the target filled in, plus the target to
    remember on the thread (None when nothing new was learned: the registry was
    unavailable, or the stored target was reused).

    - A thread already pinned to an agent supplies the record when the request
      omits it, so a continuing turn cannot drift to another target by leaving
      fields blank.
    - A registry record supplies its own ARNs; a request that sent different
      ones is refused.
    - No record at all: only the server's default runtime may be invoked.
    - A `model_id` override is checked against the global allow-list and the
      team's, whichever path the turn takes.
    - A basic-chat thread or request (retired path) is translated onto the
      default agent's record first, then bound like any record.
    """
    config = dict(config or {})
    pinned_record = getattr(existing_thread, "agent_record_id", "") or ""
    teams_enabled = _teams_enabled(team_service)

    if pinned_record == cfg.LEGACY_BASIC_CHAT_RECORD_ID or config.get("basic_chat"):
        record = _translate_legacy_basic_chat(config, existing_thread, registry_service, caller, team_service)
        return _bind_record(
            config, record, record.record_id,
            caller=caller, team_service=team_service, teams_enabled=teams_enabled, default_client=default_client,
        )
    # The retired field on a request that is not basic chat: ignore, never 400 —
    # an old tab may send it next to a real record id.
    config.pop("basic_chat_model_id", None)

    record_id = config.get("registry_record_id") or pinned_record

    if not record_id:
        _check_model_override(config, caller, team_service, None)
        config["record_team"] = None
        expected = _default_target(default_client)
        if expected is None:
            # With a registry, an agent runs only through an approved record:
            # an ARN the client names here would skip that. Without one there
            # is no approval to skip, and the request is used as sent.
            if (registry_enabled() or cfg.AUTH_ENFORCED) and (config.get("agent_runtime_arn") or config.get("harness_arn")):
                raise AgentTargetMismatch("No default agent is deployed; choose a registered agent")
            return config, None
        _apply(config, expected)
        return config, None

    config["registry_record_id"] = record_id
    stored = getattr(existing_thread, "agent_target", None) if pinned_record == record_id else None
    record = _resolve_record(record_id, registry_service, config.get("registry_agent_name") or "")
    if record is None:
        if cfg.AUTH_ENFORCED:
            raise AgentNotApproved("Choose a deployed agent when the registry is not configured")
        _ensure_visible(record_id, None, caller, teams_enabled=teams_enabled, known=False)
        _check_model_override(config, caller, team_service, None)
        config["record_team"] = None
        return config, None
    config, expected = _bind_record(
        config, record, record_id,
        caller=caller, team_service=team_service, teams_enabled=teams_enabled, default_client=default_client,
    )
    return config, None if expected == stored else expected
