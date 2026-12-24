"""
Shared dependencies for FastAPI routes
"""
from repositories.artifact_repository import ArtifactRepository
from repositories.thread_repository import ThreadRepository
from repositories.knowledge_repository import KnowledgeRepository
from repositories.usage_repository import UsageRepository
from repositories.prefs_repository import PrefsRepository
from repositories.user_repository import UserRepository
from repositories.team_repository import TeamRepository
from repositories.run_repository import RunRepository
from repositories.app_repository import AppRepository
from services.artifact_service import ArtifactService
from services.thread_service import ThreadService
from services.mcp_apps_service import shared_relay
from services.streaming_service import StreamingService
from services.run_broker import RunBroker
from services.run_leases import RunLeases
from services.harness_output_service import HarnessOutputService
from services.artifact_preview_service import ArtifactPreviewService
from services.knowledge_provisioner import KnowledgeProvisioner
from services.knowledge_service import KnowledgeService
from services.attachment_service import AttachmentService
from services.browser_screenshot_service import BrowserScreenshotService
from services.usage_service import UsageService
from services.telemetry_service import TelemetryService
from services.trace_service import TraceService
from services.billing_service import BillingService
from services.pricing_service import PricingService
from services.rate_card_service import RateCardService
from services.evaluation_service import EvaluationService
from services.layout_service import LayoutService
from services.nav_service import NavService
from services.budget_service import BudgetService
from services.grounding_service import GroundingService
from core import config as _config
from services.team_service import TeamService
from services.gateway_tool_catalog import GatewayToolCatalog
from services.tool_attribute_service import ToolAttributeService
from services.tool_grant_service import ToolGrantService
from services.collector_service import CollectorService
from services.observability_service import ObservabilityService
from services.directory_service import DirectoryService
from services.org_directory_service import OrgDirectoryService
from services.token_revocation import TokenRevocations
from services.audit_service import AuditService
from services.app_site_store import AppSiteStore
from services.app_hosting_service import AppHostingService
from services.app_thumbnailer import AppThumbnailer
from services.registry_service import set_owner_resolver
from agents.agentcore_client import AgentCoreClient
from core.config import (
    MCP_GATEWAY_ID,
    TEAMS_TABLE,
    RUNS_TABLE,
    RUN_LEASE_SECONDS,
    RUN_HEARTBEAT_SECONDS,
    SERVER_PORT,
    COGNITO_REGION,
    COGNITO_USER_POOL_ID,
    ARTIFACTS_BUCKET,
    ARTIFACTS_TABLE,
    AWS_REGION,
    DYNAMODB_THREADS_TABLE,
    KNOWLEDGE_BUCKET,
    KNOWLEDGE_TABLE,
    KB_SERVICE_ROLE_ARN,
    KB_GATEWAY_ROLE_ARN,
    KNOWLEDGE_PLATFORM_SOURCE_BUCKET,
    PREFS_TABLE,
    USAGE_TABLE,
    PLATFORM,
    USAGE_LOG_GROUP,
    USAGE_LOG_DESTINATION_ARN,
    USERS_TABLE,
    TEAM_ROLE_BOUNDARY_ARN,
    POLICY_ENGINE_ID,
    MCP_GATEWAY_ARN,
    TEAM_SHARED_ACTIONS,
    PLATFORM_ROLE_NAMES,
    SKILLS_BUCKET,
    ALLOWED_MODELS,
    BEDROCK_MODEL_ID,
)
import logging

import boto3

from core.config import (
    APP_HOSTING_DOMAIN,
    APP_HOSTING_ENABLED,
    APP_HOSTING_KEY_PAIR_ID,
    APP_HOSTING_KVS_ARN,
    APP_HOSTING_MAX_APPS,
    APP_HOSTING_MAX_APPS_PER_USER,
    APP_HOSTING_SELF_APPROVAL,
    APP_HOSTING_SESSION_SECONDS,
    APP_HOSTING_SIGNING_SECRET_ARN,
    APP_HOSTING_SITE_BUCKET,
    APP_HOSTING_THUMBNAILS,
    APPS_BUCKET,
    APPS_TABLE,
)

logger = logging.getLogger(__name__)

# Initialize repository instances (DynamoDB)
thread_repository = ThreadRepository(
    table_name=DYNAMODB_THREADS_TABLE,
    region_name=AWS_REGION
)

# Every repository built here is verified at startup (`verify_tables`), and a
# missing table stops the server, so only construct it once artifact storage is
# configured. Without it artifacts still stream to the UI,
# just unpersisted.
artifact_repository = (
    ArtifactRepository(table_name=ARTIFACTS_TABLE, region_name=AWS_REGION)
    if ARTIFACTS_TABLE
    else None
)

# Initialize service instances
thread_service = ThreadService(thread_repository)
artifact_service = ArtifactService(
    repository=artifact_repository,
    bucket=ARTIFACTS_BUCKET,
    region=AWS_REGION,
)

attachment_service = AttachmentService()

# Reads only, and out of a bucket this server never writes: the built-in-tools
# gateway Lambda owns the objects. Unconfigured is a supported state — the route
# reports 503 and the chat still shows the live presigned URL.
browser_screenshot_service = BrowserScreenshotService()

# Chat is served exclusively by agents deployed to AgentCore Runtime.
agentcore_client = AgentCoreClient(
    region_name=AWS_REGION,
    attachment_service=attachment_service,
)

# Preview service for extracted binary artifacts.
artifact_preview_service = ArtifactPreviewService(artifact_service=artifact_service)

# A harness executes its tools inside AWS, so files it produces never reach this
# process on their own; this collects them after the turn. Given the same
# artifact service so swept files land beside the runtime path's artifacts.
harness_output_service = HarnessOutputService(
    artifact_service=artifact_service,
    preview_service=artifact_preview_service,
)

# Same conditional construction as artifact_repository: without the table name the
# startup check would fail the container instead of reporting the feature as
# unconfigured.
usage_repository = (
    UsageRepository(table_name=USAGE_TABLE, region_name=AWS_REGION)
    if USAGE_TABLE
    else None
)

usage_service = UsageService(repository=usage_repository)

# Read at request time and never mirrored — the same reasoning as
# knowledge-document status: a mirror drifts and the drift is invisible.
telemetry_service = TelemetryService(region_name=AWS_REGION)

# Logs Insights is asynchronous and several seconds slow, so this is only ever
# reached when a user expands one turn — never from a list view.
trace_service = TraceService(region_name=AWS_REGION)

# Cost Explorer is charged per request, so this instance's six-hour cache is
# shared process-wide rather than created per request.
billing_service = BillingService(region_name=AWS_REGION)

# The published AgentCore rate card. Free to read and changes on the order of
# quarters, so it caches for a day — but shared process-wide anyway, because the
# point of the cache is that a poll never waits on it.
pricing_service = PricingService(region_name=AWS_REGION)

# Batch evaluations: on-demand LLM-as-judge runs over real sessions. Shared
# process-wide for the cache across evaluators().
evaluation_service = EvaluationService(region_name=AWS_REGION)

# Initialize streaming service. The relay is passed so an app-mount signal can be
# stamped with the MCP record that serves it: the runtime knows only the ui:// URI,
# and the relay resolves endpoints from records alone.
# One broker for the process: the routes that attach to and cancel runs must see
# the same runs the start route created. See services/run_broker.py. With
# RUNS_TABLE it also leases each run so other server tasks see it
# (services/run_leases.py).
run_repository = (
    RunRepository(table_name=RUNS_TABLE, region_name=AWS_REGION) if RUNS_TABLE else None
)
run_broker = RunBroker(
    leases=(
        RunLeases(run_repository, port=SERVER_PORT, lease_seconds=RUN_LEASE_SECONDS,
                  threads_table=thread_repository.table_name)
        if run_repository is not None
        else None
    ),
    heartbeat_seconds=RUN_HEARTBEAT_SECONDS,
)

streaming_service = StreamingService(
    thread_service=thread_service,
    agentcore_client=agentcore_client,
    artifact_service=artifact_service,
    mcp_apps_relay=shared_relay(),
    harness_output_service=harness_output_service,
    usage_service=usage_service,
    run_broker=run_broker,
)

# Same conditional construction as artifact_repository: without the table name the
# startup check would fail the container instead of reporting the feature as
# unconfigured.
knowledge_repository = (
    KnowledgeRepository(table_name=KNOWLEDGE_TABLE, region_name=AWS_REGION)
    if KNOWLEDGE_TABLE
    else None
)

knowledge_provisioner = KnowledgeProvisioner(
    repository=knowledge_repository,
    region=AWS_REGION,
    service_role_arn=KB_SERVICE_ROLE_ARN,
    gateway_role_arn=KB_GATEWAY_ROLE_ARN,
)

if knowledge_repository is not None:
    usage_service.knowledge_bases = knowledge_repository.all_records

knowledge_service = KnowledgeService(
    repository=knowledge_repository,
    provisioner=knowledge_provisioner,
    bucket=KNOWLEDGE_BUCKET,
    region=AWS_REGION,
    platform_source_bucket=KNOWLEDGE_PLATFORM_SOURCE_BUCKET,
    # The stored owner name is the UUID-valued username; listings resolve the
    # email through the directory below. A lambda because directory_service is
    # constructed further down, and is only needed per request.
    owner_names=lambda subs: directory_service.emails(subs),
)

# Per-user preferences: same conditional construction as artifact_repository.
# Without the table name the startup check would fail the container instead of
# reporting the feature as unconfigured. A degraded layout service operates in unpersisted mode.
prefs_repository = (
    PrefsRepository(table_name=PREFS_TABLE, region_name=AWS_REGION)
    if PREFS_TABLE
    else None
)

layout_service = LayoutService(repository=prefs_repository)

# Which sidebar menus a plain user sees; one platform-wide document in the same table.
nav_service = NavService(repository=prefs_repository)

# Teams: rows in their own table when TEAMS_TABLE is set (Organization page),
# else none.
team_repository = (
    TeamRepository(table_name=TEAMS_TABLE, region_name=AWS_REGION)
    if TEAMS_TABLE
    else None
)
team_service = TeamService(repository=team_repository)


def _fetch_gateway_tools():
    # Lazy: routes.org imports this module, and it owns the gateway walk.
    from routes.org import fetch_gateway_tools
    return fetch_gateway_tools()


# Gateway tool names (cached) and the admin's per-tool write / team-only marks.
gateway_tool_catalog = GatewayToolCatalog(fetch=_fetch_gateway_tools)
tool_attribute_service = ToolAttributeService(team_repository)
# Personal, time-limited grants of write / team-only tools. Shared and
# argument-conditioned tools never go through it (their rights come from Cedar).
tool_grant_service = ToolGrantService(
    team_repository, gateway_tool_catalog,
    shared_actions=TEAM_SHARED_ACTIONS,
    conditioned_actions=_config.TEAM_CONDITIONED_ACTIONS,
    max_days=_config.TOOL_GRANT_MAX_DAYS,
)
# Attached here because streaming_service is built above, before teams exist (module order).
streaming_service.team_service = team_service
# Daily cost limits (per person and per team), checked at the start of each
# turn. Needs both tables: the limits live with the teams, the spend in the
# usage ledger. Without either it is unconfigured and checks nothing.
budget_service = BudgetService(settings=team_repository, usage=usage_repository)
streaming_service.budget_service = budget_service
streaming_service.grounding_service = GroundingService(
    guardrail_id=_config.GROUNDING_GUARDRAIL_ID, guardrail_version=_config.GROUNDING_GUARDRAIL_VERSION
)

# Tool confirmation: a harness asks the person in the chat before it runs a tool
# its builder marked. The table is shared with the hook Lambda
# (infra/modules/tool_approval). Without the table or the Lambda's ARN the
# service is unconfigured: nothing is asked and no harness can be given
# confirm patterns.
from repositories.approval_repository import ApprovalRepository
from services.tool_approval_service import ToolApprovalService

approval_repository = (
    ApprovalRepository(table_name=_config.TOOL_APPROVAL_TABLE, region_name=AWS_REGION)
    if _config.TOOL_APPROVAL_TABLE
    else None
)
tool_approval_service = ToolApprovalService(
    repository=approval_repository, lambda_arn=_config.TOOL_APPROVAL_LAMBDA_ARN
)
streaming_service.tool_approval_service = tool_approval_service

import core.auth as _auth
_auth.entra_team_resolver = team_service.teams_for_entra_groups

from services.team_provisioner import TeamProvisioner, account_id_of

# Creates the Cognito group, IAM role and Cedar policies behind a team made on
# the Organization page. `enabled` is False without the boundary policy (then
# the page can list but not create teams).
team_provisioner = TeamProvisioner(
    boto3.client("cognito-idp", region_name=COGNITO_REGION),
    boto3.client("iam", region_name=AWS_REGION),
    boto3.client("bedrock-agentcore-control", region_name=AWS_REGION),
    user_pool_id=COGNITO_USER_POOL_ID,
    project=PLATFORM,
    region=AWS_REGION,
    account_id=account_id_of(TEAM_ROLE_BOUNDARY_ARN),
    boundary_arn=TEAM_ROLE_BOUNDARY_ARN,
    skills_bucket=SKILLS_BUCKET,
    policy_engine_id=POLICY_ENGINE_ID,
    gateway_arn=MCP_GATEWAY_ARN,
    shared_actions=TEAM_SHARED_ACTIONS,
    platform_role_names=PLATFORM_ROLE_NAMES,
)

audit_service = AuditService(repository=team_repository)

# The rate card an admin can read into and fill. Shares the usage service (the
# overlay lives in its table and it reprices) and the Price List client.
rate_card_service = RateCardService(
    usage=usage_service, pricing=pricing_service, offered_models=[BEDROCK_MODEL_ID, *ALLOWED_MODELS]
)

# The collector shares the usage repository and the pricing cache. It is only
# *constructed* here; `main.py`'s lifespan decides whether it runs, so importing
# this module never starts a background loop (tests import it too).
collector_service = (
    CollectorService(
        repository=usage_repository,
        cloudwatch=boto3.client("cloudwatch", region_name=AWS_REGION),
        pricing=pricing_service,
        registry=None,
        harness=None,
        region=AWS_REGION,
    )
    if usage_repository is not None
    else None
)
# sub -> email for the admin views that name people. The pool signs in by email,
# so the access token carries no email and the ledger (keyed by sub, on purpose)
# never saw one; the name is looked up at read time and cached. Without a pool id
# (local development) it resolves nothing and calls nothing.
# OIDC (Entra) sign-ins land here on login so the directory can name them too;
# None without the table, and then only the pool is consulted.
user_repository = (
    UserRepository(table_name=USERS_TABLE, region_name=AWS_REGION)
    if USERS_TABLE
    else None
)
# Cut-off times for tokens issued before someone lost standing (services/
# token_revocation.py). Lives in the users table; None without one.
token_revocations = (
    TokenRevocations(user_repository.table) if user_repository is not None else None
)

# Identity gate: for each running turn the server writes who is in the chat, and
# the gate Lambda on every gateway checks each tool call against it
# (infra/modules/identity_gate). Off skips pass issuance. Enforce requires the table.
from repositories.pass_repository import PassRepository
from services.turn_pass_service import TurnPassService, platform_gateways

pass_repository = (
    PassRepository(table_name=_config.TURN_PASS_TABLE, region_name=AWS_REGION)
    if _config.TURN_PASS_TABLE
    else None
)
turn_pass_service = TurnPassService(
    repository=pass_repository,
    mode=_config.IDENTITY_GATE_MODE,
    teams=team_service,
    knowledge=knowledge_service,
    platform_gateway_ids=platform_gateways(MCP_GATEWAY_ID or MCP_GATEWAY_ARN, _config.IDENTITY_GATE_PLATFORM_GATEWAYS),
    revocations=token_revocations,
    server_role=_config.IDENTITY_GATE_SERVER_ROLE,
    managed_gateway=MCP_GATEWAY_ID or MCP_GATEWAY_ARN,
    shared_actions=TEAM_SHARED_ACTIONS,
    conditioned_teams={
        action: _config.DEMO_EXPENSE_TEAMS if action == f"{_config.PLATFORM}-platform-tools___approve_expense" else []
        for action in _config.TEAM_CONDITIONED_ACTIONS
    },
    # Write / team-only marks and personal grants (decided in services/tool_access.py).
    tool_attributes=tool_attribute_service,
    tool_grants=tool_grant_service,
    policy_engine=bool(POLICY_ENGINE_ID),
    platform_roles=PLATFORM_ROLE_NAMES,
    registry_target=_config.REGISTRY_GATEWAY_TARGET,
)
streaming_service.turn_pass_service = turn_pass_service
# A gateway call this server signs (MCP app button, admin tool tester) gets a
# one-call pass naming the person who asked for it.
shared_relay().turn_pass_service = turn_pass_service

_cognito_client = boto3.client("cognito-idp", region_name=COGNITO_REGION)
directory_service = DirectoryService(
    cognito=_cognito_client,
    user_pool_id=COGNITO_USER_POOL_ID,
    users=user_repository,
)

# The Organization page's people list: the pool live (users + group members),
# Entra as recorded at login. Shares the cognito client with directory_service.
org_directory_service = OrgDirectoryService(
    cognito=_cognito_client,
    user_pool_id=COGNITO_USER_POOL_ID,
    users=user_repository,
    revocations=token_revocations,
    entra_teams=team_service.teams_for_entra_groups,
    # The teams table carries the directory version every task checks its
    # snapshot against (None without a table: one process, nothing to share).
    version=team_repository,
)
# Registry records are stamped with their registering user's e-mail; a Cognito
# access token only names the sub, so the directory resolves it.
set_owner_resolver(lambda sub: directory_service.emails([sub]).get(sub))

# Per-session runtime usage (vended USAGE_LOGS). Disabled — `enabled` False — until
# terraform provides the log group and delivery destination; the collector then
# stays metrics-only and the page reports session attribution as unavailable.
observability_service = ObservabilityService(
    logs=boto3.client("logs", region_name=AWS_REGION),
    log_group=USAGE_LOG_GROUP,
    destination_arn=USAGE_LOG_DESTINATION_ARN,
    project=PLATFORM,
    repository=usage_repository,
    runtime_rates=pricing_service.runtime_rates,
)

if collector_service is not None:
    # Lazily resolved like UsageService's own properties: a registry or harness
    # client failure at import must not take the server down with it.
    collector_service.registry = usage_service.registry
    collector_service.harness = usage_service.harness
    collector_service.billing = billing_service
    collector_service.reconciler = collector_service.reconcile
    collector_service.usage = usage_service
    collector_service.policy_gateway_ids = [MCP_GATEWAY_ID] if MCP_GATEWAY_ID else []
    if observability_service.enabled:
        collector_service.session_collector = observability_service.collect_sessions
        collector_service.usage_logs_ensurer = observability_service.ensure_usage_logs
        # A harness composed from the UI gets its delivery the moment its companion
        # runtime is READY, rather than on the collector's next pass.
        usage_service.harness.on_runtime_ready = observability_service.ensure_usage_logs


# ── App hosting ───────────────────────────────────────────────────────────────
# Who may open an app is decided by this server each time a browser asks for a
# pass, from the platform's own session. So it works with whichever sign-in the
# platform uses; nothing about the identity provider is configured here.
app_repository = (
    AppRepository(table_name=APPS_TABLE, region_name=AWS_REGION)
    if APPS_TABLE
    else None
)
app_site_store = AppSiteStore(
    bucket=APP_HOSTING_SITE_BUCKET,
    region=AWS_REGION,
    domain=APP_HOSTING_DOMAIN,
    kvs_arn=APP_HOSTING_KVS_ARN,
    key_pair_id=APP_HOSTING_KEY_PAIR_ID,
    signing_secret_arn=APP_HOSTING_SIGNING_SECRET_ARN,
    session_seconds=APP_HOSTING_SESSION_SECONDS,
)
if APP_HOSTING_ENABLED and not app_site_store.configured:
    logger.error("APP_HOSTING_ENABLED but the site store is not fully configured; app hosting stays off")
# The app builder: an agent that writes web apps (terraform: enable_app_builder).
# Unconfigured, no harness is ever its harness and the Apps page offers nothing.
from agents.harness_command_client import HarnessCommandClient
from services.app_builder_service import AppBuilderService
from services.harness_service import HarnessService

_app_builder_harness = HarnessService()
_app_builder_harness.teams = team_service
app_builder_service = AppBuilderService(
    harness=_app_builder_harness,
    commands=HarnessCommandClient(),
    artifacts=artifact_service,
    image_uri=_config.APP_BUILDER_IMAGE_URI,
    role_arn=_config.APP_BUILDER_ROLE_ARN,
    name=_config.APP_BUILDER_HARNESS_NAME,
    subnets=_config.APP_BUILDER_SUBNETS,
    security_groups=_config.APP_BUILDER_SECURITY_GROUPS,
)
harness_output_service.builder = app_builder_service
streaming_service.app_builder_service = app_builder_service

app_hosting_service = AppHostingService(
    repository=app_repository,
    store=app_site_store,
    bucket=APPS_BUCKET,
    region=AWS_REGION,
    enabled=APP_HOSTING_ENABLED,
    teams=team_service,
    # Cognito team membership is read live. OIDC uses the verified and mapped
    # groups on the request because the directory snapshot reflects past logins.
    team_member_subs=org_directory_service.member_subs,
    # Likewise the role and whether the account is still enabled.
    person=org_directory_service.get_user,
    people_known=lambda: org_directory_service.configured,
    audit=audit_service,
    emails=directory_service.emails,
    max_apps=APP_HOSTING_MAX_APPS,
    max_apps_per_user=APP_HOSTING_MAX_APPS_PER_USER,
    self_approval=APP_HOSTING_SELF_APPROVAL,
    thumbnailer=AppThumbnailer(region=AWS_REGION, enabled=APP_HOSTING_THUMBNAILS),
)


def verify_tables() -> None:
    """Probe every configured table once; raise on the first that is unusable.

    Called from the server's lifespan, not at import: importing this module makes
    no AWS call, so tests and scripts load it without credentials, while a task
    with a wrong table name or a missing DescribeTable grant still never comes up.
    """
    for repository in (
        thread_repository,
        artifact_repository,
        usage_repository,
        knowledge_repository,
        prefs_repository,
        team_repository,
        user_repository,
        run_repository,
        app_repository,
        approval_repository,
    ):
        if repository is not None:
            repository.verify()
