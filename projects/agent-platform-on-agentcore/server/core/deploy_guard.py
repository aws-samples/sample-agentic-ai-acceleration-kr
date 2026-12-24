"""Refuse to start a deployed server with authentication switched off.

AUTH_ENFORCED=false lets a developer run the server with no identity provider:
every request becomes a local admin. Terraform never sets it, but nothing
stopped a task definition edited by hand, or an env file copied from a laptop,
from carrying it into a deployment, where it turns the whole API into an open
admin console. So the server checks where it is running and exits instead.

"Deployed" is read from what the platform sets by itself, not from a variable
someone has to remember: the ECS agent's metadata endpoint, the ECS execution
environment, or a Kubernetes service host.
"""
from __future__ import annotations

import os
from typing import Mapping, Optional

_ECS_MARKERS = ("ECS_CONTAINER_METADATA_URI_V4", "ECS_CONTAINER_METADATA_URI")


def deployed(environ: Mapping[str, str]) -> Optional[str]:
    """What says this process runs in a deployment, or None on a developer machine."""
    for name in _ECS_MARKERS:
        if environ.get(name):
            return name
    # CloudShell and Lambda set AWS_EXECUTION_ENV as well; only ECS means a task.
    if str(environ.get("AWS_EXECUTION_ENV", "")).startswith("AWS_ECS"):
        return "AWS_EXECUTION_ENV"
    if environ.get("KUBERNETES_SERVICE_HOST"):
        return "KUBERNETES_SERVICE_HOST"
    return None


def refuse_auth_bypass(*, auth_enforced: bool, environ: Optional[Mapping[str, str]] = None) -> None:
    """Raise when authentication is off in a deployment. Called before the server serves."""
    if auth_enforced:
        return
    marker = deployed(os.environ if environ is None else environ)
    if marker:
        raise RuntimeError(
            f"AUTH_ENFORCED=false 는 로컬 개발 전용입니다. 배포 환경({marker})에서는 "
            "인증 없이 기동하지 않습니다. 환경 변수에서 AUTH_ENFORCED 를 지우세요."
        )
