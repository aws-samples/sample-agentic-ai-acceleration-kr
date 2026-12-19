"""One-time: hand the platform team-only forbid from Terraform to the server.

Terraform used to forbid a fixed list of tools to the platform roles
(`platform_team_only`). The server now writes that policy from the tools an
admin marks team-only on the Organization page. Until the tools you name here
are marked and the server-written policy covers them, removing the Terraform
forbid would leave them open to every platform agent.

Run it from a server task (or anywhere with its TEAMS_TABLE, POLICY_ENGINE_ID,
MCP_GATEWAY_ARN, TEAM_ROLE_BOUNDARY_ARN and PLATFORM_ROLE_NAMES), before the
apply that drops the Terraform forbid:

    python -m scripts.migrate_team_only_tools --tools <gateway tool>... [--dry-run]

Each tool is marked team-only (an existing write mark is kept), the policy is
rewritten to forbid every team-only tool, and what the live policy now forbids
is printed. Exit code 0 only when it forbids every tool you named. A tool that is
already marked is skipped but still goes into the policy, so a rerun repairs a
policy that was changed by hand. Tool names come only from `--tools`.
"""
import argparse
import os
import sys
from typing import Any, Callable, Iterable, List, Set

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from services.team_provisioner import ProvisionError  # noqa: E402

AUTHOR = "migration"


def migrate(tools: Iterable[str], *, attrs: Any, provisioner: Any, known: Set[str],
            dry_run: bool, out: Callable[[str], None] = print, shared: Iterable[str] = ()) -> int:
    requested = sorted(set(tools))
    if not requested:
        out("--tools is empty: nothing to migrate")
        return 1
    if not provisioner.policies_enabled:
        out("The policy engine is not enabled here, so a team-only forbid cannot be written; nothing was changed.")
        return 1
    unknown = [t for t in requested if t not in known]
    shared_hits = [t for t in requested if t in set(shared)]
    if unknown or shared_hits:
        out(f"Refused, nothing was changed: not on the gateway {unknown}; shared with every team {shared_hits}")
        return 1

    current = attrs.all(fresh=True)
    # Stale marks stay out of the policy: Cedar rejects actions the gateway does not have.
    already = {t for t, a in current.items() if a.team_only and t in known}
    to_mark = [t for t in requested if t not in already]
    forbidden = sorted(already | set(requested))
    out(f"Mark team-only: {to_mark or 'none (all already marked)'}")
    out(f"Platform forbid would contain: {forbidden}")
    if dry_run:
        out("Dry run: nothing was written.")
        return 0

    # Policy first, then the rows — the same order as PUT /api/org/tools — so a
    # failed policy write never leaves a mark that nothing enforces.
    try:
        provisioner.sync_platform_forbid(forbidden)
    except ProvisionError as exc:
        out(f"The policy engine refused the forbid ({exc.message}). Nothing was marked; "
            "do not remove the Terraform forbid.")
        return 1
    for tool in to_mark:
        prior = current.get(tool)
        attrs.put(tool, write=bool(prior and prior.write), team_only=True, by=AUTHOR)

    live: List[str] = provisioner.platform_forbid_actions() or []
    out(f"Live platform forbid: {live}")
    missing = [t for t in requested if t not in live]
    if missing:
        out(f"The live policy does not forbid {missing}. Do not remove the Terraform forbid.")
        return 1
    out("The server-written forbid is ACTIVE and covers every requested tool.")
    return 0


# What the wiring below needs: the marks live in the teams table, and the
# policy names the gateway, the account (from the boundary ARN) and the roles.
REQUIRED_CONFIG = ("TEAMS_TABLE", "POLICY_ENGINE_ID", "MCP_GATEWAY_ARN", "TEAM_ROLE_BOUNDARY_ARN",
                   "PLATFORM_ROLE_NAMES")


def missing_config(config: Any) -> List[str]:
    return [name for name in REQUIRED_CONFIG if not getattr(config, name, None)]


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--tools", nargs="+", required=True, help="Fully qualified gateway tools, <target>___<tool>.")
    p.add_argument("--dry-run", action="store_true", help="Print what would change; write nothing.")
    args = p.parse_args()

    from core import config
    missing = missing_config(config)
    if missing:
        print(f"Set {', '.join(missing)} (the server task's values) and run again; nothing was changed.")
        return 2

    # Imported here: it builds the AWS clients from the server's environment.
    from core.config import TEAM_SHARED_ACTIONS
    from core.dependencies import gateway_tool_catalog, team_provisioner, tool_attribute_service

    return migrate(args.tools, attrs=tool_attribute_service, provisioner=team_provisioner,
                   known=set(gateway_tool_catalog.names(fresh=True)), dry_run=args.dry_run,
                   shared=TEAM_SHARED_ACTIONS)


if __name__ == "__main__":
    sys.exit(main())
