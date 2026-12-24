"""Who may call which managed-gateway tool, one tool at a time.

A pure function of its inputs so the turn pass (services/turn_pass_service.py)
and the chat's "my tools" view give the same answer. The pass only narrows
what the agent's role may do; Cedar on the gateway still decides the role.
"""
from typing import Dict, Iterable, List, NamedTuple, Optional, Set

from core import config
from core.auth import AuthUser
from services.team_provisioner import role_name
from models.team import TeamConfig, cedar_actions, reasoned_tools


class Decision(NamedTuple):
    tool: str
    allowed: bool
    # Why allowed: "admin" | "shared" | "team" | "personal" | "conditioned".
    basis: str = ""
    # Why denied: "team" | "grant_required" | "agent_role" (the last is set by the chat view).
    reason: str = ""
    team: str = ""
    expires_at: Optional[int] = None
    write: bool = False


class AccessInputs(NamedTuple):
    teams: List[TeamConfig]
    write_tools: Set[str]
    team_only_tools: Set[str]
    shared: Set[str]
    conditioned: Dict[str, List[str]]
    # Tool → `expires_at` of the person's currently valid personal grants.
    personal: Dict[str, int]
    policy_engine: bool
    platform_roles: Set[str]
    registry_target: str


def _role_name(arn_or_name: str) -> str:
    return (arn_or_name or "").rsplit("/", 1)[-1]


def role_may(inputs: AccessInputs, principal_role: str, tool: str) -> bool:
    """Whether Cedar lets the agent's role call `tool` at all — the ceiling a
    personal grant cannot pass. Without a policy engine nothing is enforced."""
    if not inputs.policy_engine:
        return True
    own = [team for team in inputs.teams if team.execution_role_arn and _role_name(team.execution_role_arn) == principal_role]
    if own:
        if tool in inputs.conditioned:
            return any(t.status == "ready" and t.name in inputs.conditioned[tool]
                       and principal_role == role_name(config.PLATFORM, t.name) for t in own)
        return any(tool in cedar_actions(list(team.allowed_tools or [])) for team in own) or tool in inputs.shared
    if principal_role and principal_role in inputs.platform_roles:
        # Terraform's platform_registry forbid and the server's team-only forbid.
        registry = bool(inputs.registry_target) and tool.startswith(f"{inputs.registry_target}___")
        return tool not in inputs.team_only_tools and not registry
    return False


def decide(user: AuthUser, principal_role: str, tools: Iterable[str], inputs: AccessInputs) -> Dict[str, Decision]:
    """The decision for each tool; the first rule that matches is the answer."""
    mine = sorted(team.name for team in inputs.teams if team.status == "ready" and team.name in set(user.teams))
    ready = {team.name: team for team in inputs.teams if team.status == "ready"}
    team_tools = {name: set(reasoned_tools(ready[name], inputs.write_tools)) for name in mine}
    out: Dict[str, Decision] = {}
    for tool in tools:
        if tool in out:
            continue
        write = tool in inputs.write_tools
        if user.is_admin:
            out[tool] = Decision(tool, True, basis="admin", write=write)
        elif tool in inputs.conditioned:
            # Conditioned tools keep their own team assignment: neither a team
            # list, the shared list nor a personal grant replaces it.
            matching = sorted(set(mine).intersection(inputs.conditioned[tool] or []))
            if matching:
                out[tool] = Decision(tool, True, basis="conditioned", team=matching[0], write=write)
            else:
                out[tool] = Decision(tool, False, reason="team", write=write)
        elif tool in inputs.shared:
            out[tool] = Decision(tool, True, basis="shared", write=write)
        elif any(tool in team_tools[name] for name in mine):
            name = next(name for name in mine if tool in team_tools[name])
            out[tool] = Decision(tool, True, basis="team", team=name, write=write)
        elif tool in inputs.personal and role_may(inputs, principal_role, tool):
            out[tool] = Decision(tool, True, basis="personal", expires_at=inputs.personal[tool], write=write)
        else:
            out[tool] = Decision(tool, False, reason="grant_required" if write else "team", write=write)
    return out
