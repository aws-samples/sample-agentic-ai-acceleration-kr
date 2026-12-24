"""AUTH_ENFORCED=false is a local opt-out. A deployed task must not start with it."""
import pytest

from core import deploy_guard


def test_local_development_may_run_without_auth():
    deploy_guard.refuse_auth_bypass(auth_enforced=False, environ={})


def test_a_deployed_task_with_auth_on_starts():
    deploy_guard.refuse_auth_bypass(
        auth_enforced=True, environ={"ECS_CONTAINER_METADATA_URI_V4": "http://169.254.170.2/v4/x"}
    )


@pytest.mark.parametrize(
    "environ",
    [
        {"ECS_CONTAINER_METADATA_URI_V4": "http://169.254.170.2/v4/x"},
        {"ECS_CONTAINER_METADATA_URI": "http://169.254.170.2/v3/x"},
        {"AWS_EXECUTION_ENV": "AWS_ECS_FARGATE"},
        {"KUBERNETES_SERVICE_HOST": "10.0.0.1"},
    ],
)
def test_a_deployed_task_with_auth_off_refuses_to_start(environ):
    with pytest.raises(RuntimeError, match="AUTH_ENFORCED"):
        deploy_guard.refuse_auth_bypass(auth_enforced=False, environ=environ)


def test_a_developer_shell_on_aws_is_not_a_deployment():
    # CloudShell sets AWS_EXECUTION_ENV too; running the server there is local work.
    deploy_guard.refuse_auth_bypass(auth_enforced=False, environ={"AWS_EXECUTION_ENV": "CloudShell"})


def test_the_server_checks_before_it_serves(monkeypatch):
    import asyncio

    import main

    def refuse(**_):
        raise RuntimeError("AUTH_ENFORCED=false")

    monkeypatch.setattr(main, "refuse_auth_bypass", refuse)

    async def start():
        async with main.lifespan(main.app):
            pass

    with pytest.raises(RuntimeError, match="AUTH_ENFORCED"):
        asyncio.run(start())
