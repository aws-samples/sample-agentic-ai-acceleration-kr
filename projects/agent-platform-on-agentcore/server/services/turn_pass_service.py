"""Turn passes: the server vouches for the person in the chat.

A Gateway tool call arrives under the agent's role, the same for everyone who
talks to that agent. So for each running turn the server writes a pass — the
session, the person, the gateways and tools that person may reach — and the
gate Lambda attached to every gateway reads it for each `tools/call`
(infra/modules/identity_gate/lambda/gate_core.py).

A pass lives for a minute and is renewed while the turn runs; when the turn
ends it is removed. A session id is not a secret (it derives from the
conversation id and shows in logs), so the agent must also present a random
key. A runtime caches its connection per session. Harnesses receive a fresh
key on every invocation. The pass holds only the hash.
"""
import hashlib
import logging
import secrets
import time
import uuid
from contextlib import contextmanager
from typing import Any, Callable, Dict, Iterable, Iterator, List, NamedTuple, Optional, Set, Tuple

from core.auth import AuthUser
from models.team import TeamConfig, cedar_actions
from services.tool_access import AccessInputs, decide, role_may

logger = logging.getLogger(__name__)

PASS_TTL_SECONDS = 60
PASS_RENEW_SECONDS = 20
# A pass key outlives turns (the runtime caches its gateway connection per
# session) and is dropped a month after the conversation was last used.
KEY_TTL_SECONDS = 30 * 24 * 3600

MODES = ("off", "log_only", "enforce")


class PassUnavailable(Exception):
    """The pass for a turn could not be written."""


class Rights(NamedTuple):
    gateways: List[str]
    denied: List[str]
    grants: Dict[str, List[str]]
    # Managed-gateway tools left out only because they are write tools the
    # person has no basis for; the gate uses it to say so.
    grant_required: List[str]


def role_name(arn_or_name: str) -> str:
    """The role's name: what follows the last `/` of its ARN. Team roles live
    under a path, and the gate compares names."""
    return (arn_or_name or "").rsplit("/", 1)[-1]


def gateway_id_of(arn_or_id: str) -> str:
    return (arn_or_id or "").rsplit("/", 1)[-1]


def platform_gateways(tool_gateway: str, listed: str) -> List[str]:
    """Gateways every agent may reach: the Lambda tool gateway and the ones the
    deployment lists (the built-in tools gateway is deployed outside Terraform,
    so its id arrives as a setting). Ids or ARNs, comma-separated."""
    ids: List[str] = []
    for value in [tool_gateway, *(listed or "").split(",")]:
        gateway_id = gateway_id_of(value.strip())
        if gateway_id and gateway_id not in ids:
            ids.append(gateway_id)
    return ids


def team_only_tools(teams: Iterable[TeamConfig]) -> Dict[str, Set[str]]:
    """Gateway tool name → the teams that listed it. Harness patterns (`*`,
    `@server/tool`) in a team's list are not tool names and are left out."""
    out: Dict[str, Set[str]] = {}
    for team in teams:
        for tool in cedar_actions(list(team.allowed_tools or [])):
            out.setdefault(tool, set()).add(team.name)
    return out


def _pass_pk(session_id: str) -> str:
    return f"PASS#{session_id}"


class TurnPassService:
    def __init__(self, repository: Any, mode: str, teams: Any, knowledge: Any,
                 platform_gateway_ids: Iterable[str], revocations: Any,
                 clock: Callable[[], float] = time.time, server_role: str = "", *,
                 managed_gateway: str = "", shared_actions: Iterable[str] = (),
                 conditioned_teams: Optional[Dict[str, List[str]]] = None,
                 tool_attributes: Any = None, tool_grants: Any = None, policy_engine: bool = False,
                 platform_roles: Iterable[str] = (), registry_target: str = ""):
        self.repository = repository
        if mode not in MODES:
            raise ValueError(f"Invalid identity gate mode {mode!r}")
        self.mode = mode
        self.teams = teams
        self.knowledge = knowledge
        self.platform_gateway_ids = [g for g in platform_gateway_ids if g]
        self.revocations = revocations
        self._clock = clock
        # Inputs needed to recompute current rights while a turn runs.
        self._live: Dict[Tuple[str, str], Tuple[AuthUser, Tuple[str, ...], str]] = {}
        # The role a call made by this server itself arrives under (its task role).
        self.server_role = server_role
        self.managed_gateway = gateway_id_of(managed_gateway)
        self.shared_actions = set(shared_actions)
        self.conditioned_teams = conditioned_teams or {}
        self.tool_attributes = tool_attributes
        self.tool_grants = tool_grants
        self.policy_engine = policy_engine
        self.platform_roles = {role_name(r) for r in platform_roles if r}
        self.registry_target = registry_target
        if policy_engine and not self.platform_roles:
            logger.warning("PLATFORM_ROLE_NAMES is empty with a policy engine on: personal grants cannot open "
                           "tools on platform agents until it is set, and the chat's tool list is unavailable.")

    @property
    def configured(self) -> bool:
        return self.enforcing or (self.repository is not None and self.mode == "log_only")

    @property
    def enforcing(self) -> bool:
        return self.mode == "enforce"

    # --- the pass key ---------------------------------------------------------

    def pass_key(self, session_id: str) -> str:
        """The session's key: made on first use, the same on every later turn."""
        now = int(self._clock())
        return self.repository.session_key(session_id, secrets.token_urlsafe(32), now, now + KEY_TTL_SECONDS)

    # --- what the person may reach ---------------------------------------------

    def access_inputs(self, user: AuthUser) -> AccessInputs:
        """Everything `tool_access.decide` needs for this person. Raises
        `ToolAttributesUnavailable` when the current tool marks cannot be read: without
        them a write tool would look like a read tool."""
        teams = self.teams.list_for_authorization() if self.teams is not None else []
        marks = self.tool_attributes.all() if self.tool_attributes is not None else {}
        personal: Dict[str, int] = {}
        if self.tool_grants is not None and user.sub:
            try:
                now = int(self._clock())
                personal = {g.tool: g.expires_at for g in self.tool_grants.list_for(user.sub) if g.is_active(now)}
            except Exception as exc:  # noqa: BLE001
                # A failed read must never widen rights: carry on with team rights only.
                logger.warning("Could not read the personal tool grants of %s: %s", user.sub, exc)
        return AccessInputs(
            teams=list(teams),
            write_tools={tool for tool, mark in marks.items() if mark.write},
            team_only_tools={tool for tool, mark in marks.items() if mark.team_only},
            shared=set(self.shared_actions),
            conditioned=dict(self.conditioned_teams),
            personal=personal,
            policy_engine=self.policy_engine,
            platform_roles=set(self.platform_roles),
            registry_target=self.registry_target,
        )

    def rights(self, user: AuthUser, attached_gateway_ids: Iterable[str], *,
               include_platform: bool = True, principal_role: str = "") -> Rights:
        """What this person may reach on an agent with these gateways attached,
        running under `principal_role` (a role name). Always narrows what the
        agent's role may do."""
        attached = {gateway_id_of(g) for g in attached_gateway_ids if g}
        if include_platform:
            attached.update(self.platform_gateway_ids)
        if attached and self.knowledge is not None:
            every, readable = self.knowledge.gateway_access(user)
            attached -= (set(every) - set(readable))
        gateways = sorted(attached)

        if user.is_admin:
            denied = []
            if (self.policy_engine and self.managed_gateway in attached and principal_role in self.platform_roles
                    and self.tool_attributes is not None):
                denied = sorted(t for t, a in self.tool_attributes.all().items() if a.team_only)
            return Rights(gateways, denied, {}, [])

        inputs = self.access_inputs(user)
        owners = team_only_tools(inputs.teams)
        mine = set(user.teams).intersection(team.name for team in inputs.teams if team.status == "ready")
        denied = sorted(tool for tool, names in owners.items() if not mine & names)
        grants: Dict[str, List[str]] = {}
        grant_required: List[str] = []
        if self.managed_gateway in attached:
            # Conditioned grants have their own team assignments (decide's rule 2).
            # A stale team row cannot replace them; Cedar still checks the role and arguments.
            candidates = (inputs.shared | set(owners) | set(inputs.conditioned)
                          | set(inputs.personal) | inputs.write_tools)
            decisions = decide(user, principal_role, candidates, inputs).values()
            forbidden = inputs.team_only_tools if inputs.policy_engine and principal_role in inputs.platform_roles else set()
            grants[self.managed_gateway] = sorted(d.tool for d in decisions if d.allowed and d.tool not in forbidden)
            # Only where a grant could open it for this role; otherwise a plain denial.
            grant_required = sorted(d.tool for d in decisions
                                    if d.reason == "grant_required" and role_may(inputs, principal_role, d.tool))
        return Rights(gateways, denied, grants, grant_required)

    # --- one turn ---------------------------------------------------------------

    @staticmethod
    def _expires_at(user: AuthUser, now: int) -> int:
        expiry = now + PASS_TTL_SECONDS
        return min(expiry, user.token_expires_at) if user.token_expires_at is not None else expiry

    def issue(self, *, session_id: str, user: AuthUser, agent: Dict[str, str], principal_role: str,
              attached_gateway_ids: Iterable[str], thread_id: str, turn_id: str,
              pass_key: Optional[str] = None) -> str:
        """Write the pass for a turn that is about to start; returns the pass
        key the agent presents. A live pass on this session belongs to its running turn.
        `pass_key` is for a one-call session, whose key is never stored."""
        try:
            if self.repository is None or not role_name(principal_role) or not user.sub:
                raise PassUnavailable("Turn pass storage, caller, and principal role are required")
            if self.revocations and self.revocations.revoked(user.sub, user.token_issued_at, fail_closed=True):
                raise PassUnavailable("The credential was revoked")
            attached_gateway_ids = tuple(attached_gateway_ids)
            key = pass_key or (self.pass_key(session_id) if agent.get("kind") == "runtime"
                               else secrets.token_urlsafe(32))
            role = role_name(principal_role)
            rights = self.rights(user, attached_gateway_ids, include_platform=agent.get("kind") != "server",
                                 principal_role=role)
            now = int(self._clock())
            expires_at = self._expires_at(user, now)
            if expires_at <= now:
                raise PassUnavailable("The credential has expired")
            item = {
                "pk": _pass_pk(session_id), "sk": "PASS",
                "sub": user.sub, "idp": user.provider or "cognito",
                "teams": list(user.teams), "admin": bool(user.is_admin),
                "key_hash": hashlib.sha256(key.encode("utf-8")).hexdigest(),
                "principal_role": role,
                "agent": dict(agent),
                "gateways": rights.gateways, "denied_tools": rights.denied, "tool_grants": rights.grants,
                "grant_required": rights.grant_required,
                "thread_id": thread_id, "turn_id": turn_id,
                "issued_at": now, "expires_at": expires_at,
            }
            if not self.repository.issue_if_idle(item):
                raise PassUnavailable("The session already has a live turn pass")
            if agent.get("kind") != "server":
                self._live[(session_id, turn_id)] = (user, attached_gateway_ids, role)
            return key
        except PassUnavailable:
            raise
        except Exception as exc:  # noqa: BLE001
            raise PassUnavailable(str(exc)) from exc

    def renew(self, session_id: str, turn_id: str) -> bool:
        """Refresh the existing turn's rights against the original credential.

        An unavailable policy store leaves the existing expiry in place. A
        missing or superseded pass has lost ownership and cannot be recreated.
        """
        live = self._live.get((session_id, turn_id))
        if live is None:
            return False
        user, attached, role = live
        if user.token_expires_at is not None and user.token_expires_at <= self._clock():
            self.revoke(session_id, turn_id)
            return False
        try:
            if self.revocations and self.revocations.revoked(user.sub, user.token_issued_at, fail_closed=True):
                self.revoke(session_id, turn_id)
                return False
            rights = self.rights(user, attached, principal_role=role)
            now = int(self._clock())
            return self.repository.renew_if(session_id, turn_id, now, self._expires_at(user, now),
                                           rights.gateways, rights.denied, rights.grants, rights.grant_required)
        except Exception as exc:
            logger.warning("Could not renew the pass of session %s: %s", session_id, exc)
            return True

    def revoke(self, session_id: str, turn_id: str) -> None:
        """Remove the turn's pass. Only its own: a turn that ends late leaves
        the pass of the turn that followed it. Never raises (the pass lapses
        within a minute on its own)."""
        self._live.pop((session_id, turn_id), None)
        try:
            self.repository.delete_if(_pass_pk(session_id), "PASS", "turn_id", turn_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Could not remove the pass of session %s: %s", session_id, exc)

    # --- a call the server makes itself --------------------------------------------

    @contextmanager
    def server_call(self, user: AuthUser, gateway_id: str) -> Iterator[Dict[str, str]]:
        """A one-call pass for a gateway call this server signs (an MCP app
        button, the admin tool tester), naming the person who asked for it.
        Yields the headers the call must carry; empty when the gate is off.
        The pass is removed when the block ends, however it ends."""
        if not self.configured:
            yield {}
            return
        session_id = f"srv-{uuid.uuid4().hex}"
        try:
            key = self.issue(
                session_id=session_id, user=user,
                agent={"kind": "server", "id": "server", "record_id": ""},
                principal_role=self.server_role, attached_gateway_ids=[gateway_id],
                thread_id="", turn_id=session_id,
                # Made here and never stored: the session is this one call.
                pass_key=secrets.token_urlsafe(32),
            )
        except PassUnavailable:
            if self.enforcing:
                raise
            logger.warning("No pass for a server call to gateway %s (gate is log-only)", gateway_id)
            yield {}
            return
        try:
            yield {"X-Agent-Session-Scope": session_id, "X-Platform-Pass": key}
        finally:
            self.revoke(session_id, session_id)
