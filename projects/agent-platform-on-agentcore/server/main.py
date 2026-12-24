"""
FastAPI server for the agent platform: threads/chat streaming, registry, harness,
knowledge, artifacts and Insights.
"""
import asyncio
import logging
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager

import anyio.to_thread

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

# Configure logger
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)

logger = logging.getLogger(__name__)

# Import routers
from routes import health, threads, mcp_apps, mcp, auth, registry, harness, artifacts, knowledge, insights, config, settings, org, apps, tool_grants
from core.config import APP_HOSTING_RECONCILE_SECONDS, BLOCKING_THREADS, COLLECTOR_ENABLED, COLLECTOR_INTERVAL_SECONDS
from core import config as _config
from core.deploy_guard import refuse_auth_bypass
from core.dependencies import (app_hosting_service, collector_service, streaming_service, team_provisioner,
                               team_service, tool_attribute_service, verify_tables)


def _refresh_team_roles() -> None:
    from core.dependencies import team_provisioner, team_service

    try:
        failed = team_provisioner.refresh_role_policies(team_service.list())
        if failed:
            logger.warning("Team role policies not refreshed: %s", ", ".join(failed))
    except Exception:  # noqa: BLE001 — never a reason to refuse to start
        logger.warning("Team role policy refresh skipped", exc_info=True)


async def _reconcile_tool_policy():
    while True:
        try:
            await asyncio.to_thread(tool_attribute_service.reconcile, team_provisioner)
        except Exception:
            logger.exception("Platform tool policy reconciliation failed")
        await asyncio.sleep(30)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Start the insights collector with the server, stop it with the server.

    An asyncio task rather than a separate scheduler: the stack runs one server
    task, and the collector's own DDB lease keeps a second replica from doubling
    the work. Its passes run in a worker thread (`asyncio.to_thread`), so the
    blocking boto3 calls never stall request handling.

    Also drains in-flight chat runs on shutdown; see services/run_broker.py.

    Verifies the DynamoDB tables first. Raising here fails uvicorn's startup, so
    a misconfigured task exits before it serves — the check that used to happen
    as a side effect of importing the repositories.

    Sizes the two thread pools blocking work runs on. Both defaults scale with
    the CPU count, and a 1-vCPU task got 5-6 `asyncio.to_thread` workers (every
    chat turn's approval, binding and thread setup) and 40 for sync handlers: at
    300 concurrent new chats the setup queued past the ALB's 60 s and 208 turns
    got 504 before they started (bst load test, 2026-10-18). The work is boto3
    I/O, so the pools follow the DynamoDB client's connection pool, not the CPUs.
    """
    # First, before anything is opened: a deployed task with the local auth
    # opt-out would serve every request as an admin (core/deploy_guard.py).
    refuse_auth_bypass(auth_enforced=_config.AUTH_ENFORCED)
    asyncio.get_running_loop().set_default_executor(
        ThreadPoolExecutor(max_workers=BLOCKING_THREADS, thread_name_prefix="blocking")
    )
    anyio.to_thread.current_default_thread_limiter().total_tokens = BLOCKING_THREADS
    await asyncio.to_thread(verify_tables)
    task = None
    if COLLECTOR_ENABLED and collector_service is not None:
        task = asyncio.create_task(collector_service.run_forever(COLLECTOR_INTERVAL_SECONDS))
        logger.info("Insights collector started (every %ss)", COLLECTOR_INTERVAL_SECONDS)
    elif COLLECTOR_ENABLED:
        logger.warning("COLLECTOR_ENABLED but USAGE_TABLE is unset; collector not started")
    # Team roles carry a policy this server generates; bring the ones created
    # by an earlier release up to date (services/team_provisioner.py).
    refresh = asyncio.create_task(asyncio.to_thread(_refresh_team_roles))
    # Keeps every hosted app's sign-in gate equal to its record (and closed when
    # it cannot be). Not started when the feature is off.
    tool_reconciler = asyncio.create_task(_reconcile_tool_policy()) if team_service.configured else None
    app_reconciler = None
    if app_hosting_service.configured:
        app_reconciler = asyncio.create_task(app_hosting_service.run_forever(APP_HOSTING_RECONCILE_SECONDS))
        logger.info("App hosting reconciler started (every %ss)", APP_HOSTING_RECONCILE_SECONDS)
    heartbeat = None
    if streaming_service.run_broker.leases is not None:
        heartbeat = asyncio.create_task(streaming_service.run_broker.heartbeat_forever())
    try:
        yield
    finally:
        # ECS stops a task with SIGTERM and uvicorn runs this before exiting.
        # Each run's generator writes `interrupted` on cancellation, so a
        # redeploy leaves no thread stuck on `busy` with nothing behind it.
        await streaming_service.run_broker.shutdown()
        refresh.cancel()
        if heartbeat is not None:
            heartbeat.cancel()
        if task is not None:
            task.cancel()
        if tool_reconciler is not None:
            tool_reconciler.cancel()
        if app_reconciler is not None:
            app_reconciler.cancel()


app = FastAPI(
    title="Agent Platform API",
    description="Chat streaming to AgentCore Runtime and Harness agents, Agent Registry, knowledge bases, artifacts and Insights",
    version="1.0.0",
    lifespan=lifespan,
)

# CORS middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    # Authentication is the Authorization header, never a cookie, so no
    # credentialed mode is needed. With it on, Starlette echoes whatever Origin
    # asked — which would hand any site the response of the first endpoint that
    # ever came to trust a cookie.
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Include routers
app.include_router(health.router)
app.include_router(config.router)
app.include_router(auth.router)
app.include_router(threads.router)
app.include_router(mcp_apps.router)
app.include_router(mcp.router)
app.include_router(registry.router)
app.include_router(harness.router)
app.include_router(artifacts.router)
app.include_router(knowledge.router)
app.include_router(insights.router)
app.include_router(settings.router)
app.include_router(org.router)
app.include_router(tool_grants.router)
app.include_router(apps.router)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8000)
