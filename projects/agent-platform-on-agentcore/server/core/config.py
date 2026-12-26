"""
Configuration settings for the FastAPI application
"""
import json
import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import List, Tuple

from dotenv import load_dotenv

logger = logging.getLogger(__name__)

# Load environment variables from .env file.
#
# override=True: locally, .env wins over values already exported in the shell
# (e.g. AWS_REGION). Without it a shell's AWS_REGION=us-east-1 silently overrode
# an .env pointing at ap-northeast-1 and the server failed at boot looking for
# the tables in the wrong region. Deployed containers (ECS) have no .env file,
# so load_dotenv is a no-op there and injected variables are unaffected.
env_path = Path(__file__).parent.parent / ".env"
load_dotenv(dotenv_path=env_path, override=True)

# AWS Configuration
AWS_REGION = os.getenv("AWS_REGION", "ap-northeast-1")

# Extra AWS regions to also scan when listing deployable AgentCore runtimes, so a
# runtime deployed in another region can be registered and chatted from this
# platform without moving it. Comma-separated; empty = this region only. The
# invoke region is always derived from each runtime ARN, never from this list.
AGENT_RUNTIME_DISCOVERY_REGIONS = [
    r.strip()
    for r in os.getenv("AGENT_RUNTIME_DISCOVERY_REGIONS", "").split(",")
    if r.strip()
]

# The value of the `Platform` cost-allocation tag put on every harness and every
# Terraform resource. Billing filters the AgentCore total on it, so the tag value
# and the filter must be one string — this is that string. Defaults to the project
# prefix; Terraform passes it as PLATFORM=var.project.
PLATFORM = os.getenv("PLATFORM", "bap")

# Worker threads for blocking calls: FastAPI's sync handlers and every
# `asyncio.to_thread`. Matches the DynamoDB client pool (repositories/base.py);
# beyond it threads would only queue for a connection. See main.lifespan.
BLOCKING_THREADS = int(os.getenv("BLOCKING_THREADS", "64"))

# Cognito authentication (password login + access-token verification). The
# pool id alone enables token verification; the client id enables the
# /api/auth/login password flow and so the "아이디 · 비밀번호" option on the
# login screen.
COGNITO_USER_POOL_ID = os.getenv("COGNITO_USER_POOL_ID", "")
COGNITO_USER_POOL_CLIENT_ID = os.getenv("COGNITO_USER_POOL_CLIENT_ID", "")
COGNITO_REGION = os.getenv("COGNITO_REGION", "ap-northeast-1")
# Local opt-out so the server runs without any identity provider. Never set this
# in a deployed environment — the Terraform server_env deliberately omits it.
AUTH_ENFORCED = os.getenv("AUTH_ENFORCED", "true").lower() != "false"


def _csv(name: str) -> List[str]:
    return [v.strip() for v in os.getenv(name, "").split(",") if v.strip()]


# ── OIDC login providers (Microsoft Entra ID and the like) ───────────────────
# Each provider is a login button next to (or instead of) the Cognito password
# form. The browser runs Authorization Code + PKCE against the provider and
# sends the id_token as the bearer; core/auth.py routes the token by `iss` to
# the provider and applies that provider's groups-claim / admin rules.
#
# Terraform injects OIDC_PROVIDERS_JSON, a JSON array of objects:
#   {id, label, issuer_url, audience, client_id, redirect_uris[], scopes,
#    groups_claim, required_group, admin_groups[], admin_emails[]}
# For a single provider the flat OIDC_* variables below do the same job (local
# .env). admin_groups / admin_emails are server-side only and never leave via
# /api/auth/config.
OIDC_ISSUER_URL = os.getenv("OIDC_ISSUER_URL", "")  # https://login.microsoftonline.com/<tenant>/v2.0
OIDC_AUDIENCE = os.getenv("OIDC_AUDIENCE", "")      # Entra: the Application (client) ID
OIDC_CLIENT_ID = os.getenv("OIDC_CLIENT_ID", "")
OIDC_REDIRECT_URIS = _csv("OIDC_REDIRECT_URIS")     # https://<host>/auth/callback[,http://localhost:3000/auth/callback]
OIDC_SCOPES = os.getenv("OIDC_SCOPES", "openid profile email offline_access")
OIDC_PROVIDER_ID = os.getenv("OIDC_PROVIDER_ID", "entra")
OIDC_PROVIDER_LABEL = os.getenv("OIDC_PROVIDER_LABEL", "Microsoft 계정 (Entra ID)")
OIDC_GROUPS_CLAIM = os.getenv("OIDC_GROUPS_CLAIM", "groups")
# Members of this group may sign in; everyone else gets 403. Empty = whole tenant.
OIDC_REQUIRED_GROUP = os.getenv("OIDC_REQUIRED_GROUP", "")
OIDC_ADMIN_GROUPS = _csv("OIDC_ADMIN_GROUPS")
OIDC_ADMIN_EMAILS = [e.lower() for e in _csv("OIDC_ADMIN_EMAILS")]
OIDC_EMAIL_CLAIM = os.getenv("OIDC_EMAIL_CLAIM", "email")
OIDC_NAME_CLAIM = os.getenv("OIDC_NAME_CLAIM", "name")
OIDC_JWKS_CACHE_TTL_SECONDS = int(os.getenv("OIDC_JWKS_CACHE_TTL_SECONDS", "3600"))
OIDC_DISCOVERY_URL_OVERRIDE = os.getenv("OIDC_DISCOVERY_URL_OVERRIDE", "")

# Who has signed in through an OIDC provider, recorded on first login. Cognito
# users are resolved to a name via ListUsers; Entra users have no pool, so
# without this table the admin Insights views could only show their sub.
USERS_TABLE = os.getenv("USERS_TABLE", "")


@dataclass(frozen=True)
class OIDCProvider:
    id: str
    label: str
    issuer_url: str
    audience: str = ""
    client_id: str = ""
    redirect_uris: Tuple[str, ...] = ()
    scopes: str = "openid profile email"
    groups_claim: str = "groups"
    required_group: str = ""
    admin_groups: Tuple[str, ...] = ()
    admin_emails: Tuple[str, ...] = ()  # stored lower-cased

    @property
    def issuer(self) -> str:
        """`iss` comparison key and verifier cache key. No trailing slash."""
        return self.issuer_url.rstrip("/")

    def redirect_uri_for(self, origin: str) -> str:
        """The registered callback whose scheme+host matches the request Origin,
        so production (https://<host>) and a local dev server
        (http://localhost:3000) can share one provider. No match falls back to
        the first URI: the IdP then rejects the redirect_uri mismatch loudly,
        which beats the server failing silently."""
        if not self.redirect_uris:
            return ""
        origin_norm = (origin or "").rstrip("/").lower()
        for uri in self.redirect_uris:
            scheme, sep, rest = uri.partition("://")
            if not sep:
                continue
            if f"{scheme}://{rest.split('/', 1)[0]}".lower() == origin_norm:
                return uri
        return self.redirect_uris[0]

    def groups_of(self, claims: dict) -> List[str]:
        value = claims.get(self.groups_claim)
        return [str(g) for g in value] if isinstance(value, list) else []

    def allows(self, groups: List[str]) -> bool:
        """required_group unset admits everyone; set, only its members."""
        return not self.required_group or self.required_group in groups

    def role_for(self, email: str, groups: List[str]) -> str:
        if (email or "").lower() in self.admin_emails:
            return "admin"
        if any(g in self.admin_groups for g in groups):
            return "admin"
        return "user"


def _provider_from_dict(p: dict) -> OIDCProvider:
    uris = p.get("redirect_uris")
    if not isinstance(uris, list):
        single = (p.get("redirect_uri") or "").strip()
        uris = [single] if single else []
    pid = (p.get("id") or "").strip()
    return OIDCProvider(
        id=pid,
        label=(p.get("label") or pid),
        issuer_url=(p.get("issuer_url") or "").strip(),
        audience=(p.get("audience") or ""),
        client_id=(p.get("client_id") or ""),
        redirect_uris=tuple(u.strip() for u in uris if isinstance(u, str) and u.strip()),
        scopes=(p.get("scopes") or "openid profile email"),
        groups_claim=(p.get("groups_claim") or "groups"),
        required_group=(p.get("required_group") or ""),
        admin_groups=tuple(g for g in (p.get("admin_groups") or []) if g),
        admin_emails=tuple(e.lower() for e in (p.get("admin_emails") or []) if e),
    )


def _load_oidc_providers() -> List[OIDCProvider]:
    """OIDC_PROVIDERS_JSON first; otherwise one provider from the flat OIDC_*
    variables when an issuer is set. Entries without an issuer or id are
    dropped rather than half-configured."""
    raw = os.getenv("OIDC_PROVIDERS_JSON", "").strip()
    providers: List[OIDCProvider] = []
    if raw:
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            data = []
        if isinstance(data, list):
            providers = [
                _provider_from_dict(p)
                for p in data
                if isinstance(p, dict) and (p.get("issuer_url") or "").strip() and (p.get("id") or "").strip()
            ]
    if not providers and OIDC_ISSUER_URL:
        providers = [
            OIDCProvider(
                id=OIDC_PROVIDER_ID or "oidc",
                label=OIDC_PROVIDER_LABEL,
                issuer_url=OIDC_ISSUER_URL,
                audience=OIDC_AUDIENCE,
                client_id=OIDC_CLIENT_ID,
                redirect_uris=tuple(OIDC_REDIRECT_URIS),
                scopes=OIDC_SCOPES,
                groups_claim=OIDC_GROUPS_CLAIM,
                required_group=OIDC_REQUIRED_GROUP,
                admin_groups=tuple(OIDC_ADMIN_GROUPS),
                admin_emails=tuple(OIDC_ADMIN_EMAILS),
            )
        ]
    return providers


OIDC_PROVIDERS: List[OIDCProvider] = _load_oidc_providers()

# DynamoDB Configuration
DYNAMODB_THREADS_TABLE = os.getenv("DYNAMODB_THREADS_TABLE", "bap-threads")

# Bedrock Configuration
BEDROCK_MODEL_ID = os.getenv("BEDROCK_MODEL_ID", "global.anthropic.claude-sonnet-5-5")

# Models a per-thread override may pick, for every agent (runtime or harness).
# The operator's ceiling: a team list (services/team_service.py) can only narrow
# it. Empty = model overrides are refused and each agent runs its own default.
# Use inference-profile ids (global.anthropic.…): Claude 5 foundation-model ids
# are rejected by ConverseStream with an on-demand-throughput error.
ALLOWED_MODELS = _csv("ALLOWED_MODELS")

# Bedrock Guardrail applied to every harness model call (id or ARN). The agent
# runtime carries its own GUARDRAIL_ID; a harness runs on AWS's side, so the
# server puts it in the model block it sends. Empty = harness calls unfiltered.
HARNESS_GUARDRAIL_ID = os.getenv("HARNESS_GUARDRAIL_ID", "").strip()
HARNESS_GUARDRAIL_VERSION = os.getenv("HARNESS_GUARDRAIL_VERSION", "").strip() or "DRAFT"

# A second guardrail that holds only a contextual grounding check. When set, a
# turn that retrieved from a knowledge base has its answer compared with what it
# retrieved (services/grounding_service.py). Empty = no check.
GROUNDING_GUARDRAIL_ID = os.getenv("GROUNDING_GUARDRAIL_ID", "").strip()
GROUNDING_GUARDRAIL_VERSION = os.getenv("GROUNDING_GUARDRAIL_VERSION", "").strip() or "DRAFT"

# Registry approval needs a second person by default (routes/registry.py). A
# deployment with one curator sets this, accepting that it has no review.
REGISTRY_ALLOW_SELF_APPROVAL = os.getenv("REGISTRY_ALLOW_SELF_APPROVAL", "").strip().lower() in ("1", "true", "yes", "on")
# The retired basic-chat path pinned this synthetic id onto its threads. Kept
# only to recognise those threads: the next turn moves them onto the default
# agent's record (services/agent_access.py). The usage rows that path wrote
# under this id were removed from the ledger on 2026-10-10 (32 test turns), so
# Insights no longer has to name it.
LEGACY_BASIC_CHAT_RECORD_ID = "__basic_chat__"
# Thread.metadata key holding the per-thread model / system-prompt override the
# web resends on every turn. The name predates overrides on runtime agents and
# stays so threads written under it keep their settings.
OVERRIDES_METADATA_KEY = "harness_overrides"
# Organization page (routes/org.py). The teams table holds what the IdP cannot:
# team metadata, the role/policy the server provisioned, Entra group mappings
# and the audit ledger. Empty = the page reports 501 and there are no teams.
TEAMS_TABLE = os.getenv("TEAMS_TABLE", "").strip()
# Chat runs across server tasks (services/run_leases.py): one lease row per
# thread with a turn in flight. Empty = one process, runs tracked in memory only,
# which is right for local development and wrong for more than one task.
RUNS_TABLE = os.getenv("RUNS_TABLE", "").strip()
# A holder renews its leases every heartbeat; a lease not renewed for
# RUN_LEASE_SECONDS (a task killed without shutting down) is free to claim.
RUN_LEASE_SECONDS = float(os.getenv("RUN_LEASE_SECONDS", "60"))

# Tool confirmation (services/tool_approval_service.py): the table the server
# shares with the hook Lambda, and the Lambda a harness with confirm patterns
# gets as its before_tool_call hook. Both empty = the feature is off: nothing
# is asked, and a harness cannot be given confirm patterns.
TOOL_APPROVAL_TABLE = os.getenv("TOOL_APPROVAL_TABLE", "").strip()
TOOL_APPROVAL_LAMBDA_ARN = os.getenv("TOOL_APPROVAL_LAMBDA_ARN", "").strip()

# Identity gate (services/turn_pass_service.py): for each running turn the
# server writes who is in the chat into TURN_PASS_TABLE, and the gate Lambda on
# every gateway checks each tool call against it (infra/modules/identity_gate).
# off = no passes are written. log_only = written, the gate only records what
# it would refuse. enforce = a turn does not start without its pass.
# An explicitly unauthenticated local server can run without the gateway.
IDENTITY_GATE_MODE = (os.getenv("IDENTITY_GATE_MODE") or ("enforce" if AUTH_ENFORCED else "off")).strip().lower()
TURN_PASS_TABLE = os.getenv("TURN_PASS_TABLE", "").strip()
# The roles a tool call must arrive under: the runtime's for a runtime agent,
# this server's task role for a call the server makes itself (an MCP app
# button, the admin tool tester). Names or ARNs.
IDENTITY_GATE_RUNTIME_ROLE = os.getenv("IDENTITY_GATE_RUNTIME_ROLE", "").strip()
IDENTITY_GATE_SERVER_ROLE = os.getenv("IDENTITY_GATE_SERVER_ROLE", "").strip()
# The gate Lambda, attached to each knowledge base gateway the server creates.
IDENTITY_GATE_LAMBDA_ARN = os.getenv("IDENTITY_GATE_LAMBDA_ARN", "").strip()
# Gateways every agent may reach besides MCP_GATEWAY_ID (ids or ARNs, comma-separated):
# the built-in tools gateway, which infra/builtin_tools_gateway/deploy.py makes.
IDENTITY_GATE_PLATFORM_GATEWAYS = os.getenv("IDENTITY_GATE_PLATFORM_GATEWAYS", "").strip()
RUN_HEARTBEAT_SECONDS = float(os.getenv("RUN_HEARTBEAT_SECONDS", "15"))
# The port other tasks reach this one on: uvicorn's (server/Dockerfile).
SERVER_PORT = int(os.getenv("SERVER_PORT", "8000"))
# Managed policy every server-made team role carries as its permissions
# boundary. Empty = the server cannot create roles, so it cannot create teams.
TEAM_ROLE_BOUNDARY_ARN = os.getenv("TEAM_ROLE_BOUNDARY_ARN", "").strip()
# Gateway policy engine the per-team Cedar policies are written to. Empty =
# teams are created without gateway policies ("정책 미연결" in the UI).
POLICY_ENGINE_ID = os.getenv("POLICY_ENGINE_ID", "").strip()
MCP_GATEWAY_ARN = os.getenv("MCP_GATEWAY_ARN", "").strip()
# Fully-qualified gateway actions (<target>___<tool>) every team role may call
# beyond its own tool list, e.g. the web-search connector's tool.
TEAM_SHARED_ACTIONS = _csv("TEAM_SHARED_ACTIONS")
# Tools whose Cedar policy (written outside the server, e.g. the demo amount cap)
# carries an argument condition. The server refuses them in a team's list: its
# generated policies have none.
TEAM_CONDITIONED_ACTIONS = _csv("TEAM_CONDITIONED_ACTIONS")
# Longest a personal grant of a write / team-only tool may last, in days
# (services/tool_grant_service.py).
TOOL_GRANT_MAX_DAYS = int(os.getenv("TOOL_GRANT_MAX_DAYS", "90") or "90")
# Role names (not ARNs) of the platform callers the gateway policy engine
# recognises — the same list Terraform's gateway_policies module gets. The
# platform forbid policy the server writes is conditioned on them.
PLATFORM_ROLE_NAMES = _csv("PLATFORM_ROLE_NAMES")
# The gateway target that carries the Agent Registry's tools, when it is on the
# gateway (infra: registry_target_name). Terraform forbids its tools to the
# platform roles, so a personal grant cannot open them on a platform agent.
REGISTRY_GATEWAY_TARGET = os.getenv("REGISTRY_GATEWAY_TARGET", "").strip()
DEMO_EXPENSE_TEAMS = _csv("DEMO_EXPENSE_TEAMS")

# AgentCore Agent Registry (created by infra/modules/agent_registry)
AGENT_REGISTRY_ID = os.getenv("AGENT_REGISTRY_ID", "")

# Whether to use the Agent Registry at all. "auto" (default): on when
# AGENT_REGISTRY_ID is set. "0"/"false": force off — records, chat binding and
# harness composition fall back to the deployed AgentCore resources themselves.
# "1"/"true": force on. A registry that is configured but answers with an AWS
# error degrades to the same fallback at read time (registry_service).
AP_USE_REGISTRY = os.getenv("AP_USE_REGISTRY", "auto").strip().lower()
# IAM role AWS Agent Registry assumes to SigV4-sign record synchronisation
# fetches against servers on AgentCore Runtime/Gateway (service `agent-registry`).
# The server task role needs iam:PassRole on it. Empty = the Register dialog
# offers only unauthenticated synchronisation.
REGISTRY_SYNC_ROLE_ARN = os.getenv("REGISTRY_SYNC_ROLE_ARN", "").strip()

# Managed Agent Harness (infra/modules/iam, infra/modules/s3_skills)
HARNESS_EXECUTION_ROLE_ARN = os.getenv("HARNESS_EXECUTION_ROLE_ARN", "")
SKILLS_BUCKET = os.getenv("SKILLS_BUCKET", "")

# Agent artifacts (infra/modules/s3_artifacts, infra/modules/dynamodb)
# Unset means artifacts still stream to the UI but are not persisted.
ARTIFACTS_BUCKET = os.getenv("ARTIFACTS_BUCKET", "")
ARTIFACTS_TABLE = os.getenv("ARTIFACTS_TABLE", "")

# Per-turn usage rollup (infra/modules/dynamodb). Unset means turns are not
# counted and the insights routes report themselves unconfigured, matching how
# knowledge reports 501 — the chat stream is never affected either way.
USAGE_TABLE = os.getenv("USAGE_TABLE", "")

# The calendar the usage counters bucket days in — an IANA name, e.g. Asia/Seoul.
# Defaults to UTC so nothing shifts on a redeploy. See core/clock.py for what
# changing it does to days that were already written.
USAGE_TIMEZONE = os.getenv("USAGE_TIMEZONE", "UTC")

# Per-user preferences (dashboard layout). Absent means the layout routes serve
# the default and accept no writes — the page still works, unpersisted.
PREFS_TABLE = os.getenv("PREFS_TABLE", "")
# The platform gateway whose policy-engine decision metrics Insights collects.
MCP_GATEWAY_ID = os.getenv("MCP_GATEWAY_ID", "").strip()

# Harness output sweep. A harness runs its tools inside AWS, so a file it produces
# stays in its sandbox; the server collects it after the turn (see
# services/harness_output_service.py). Unset means the feature is off, matching
# how artifact storage reports itself as unconfigured.
HARNESS_OUTPUT_SWEEP = os.getenv("HARNESS_OUTPUT_SWEEP", "true").lower() != "false"
HARNESS_OUTPUT_ROOTS = [
    path.strip()
    for path in os.getenv("HARNESS_OUTPUT_ROOTS", "/home").split(",")
    if path.strip()
]
# Only "output-shaped" files. Without this, a turn's helper scripts (.py, .xml,
# the node script that built the .docx) all land in the panel as artifacts.
HARNESS_OUTPUT_EXTENSIONS = [
    extension.strip().lower().lstrip(".")
    for extension in os.getenv(
        "HARNESS_OUTPUT_EXTENSIONS",
        "docx,xlsx,pptx,pdf,csv,md,html,png,jpg,svg,zip",
    ).split(",")
    if extension.strip()
]
HARNESS_OUTPUT_MAX_FILE_BYTES = int(
    os.getenv("HARNESS_OUTPUT_MAX_FILE_BYTES", str(50 * 1024 * 1024))
)
HARNESS_OUTPUT_MAX_FILES = int(os.getenv("HARNESS_OUTPUT_MAX_FILES", "10"))
HARNESS_OUTPUT_COMMAND_TIMEOUT = int(os.getenv("HARNESS_OUTPUT_COMMAND_TIMEOUT", "60"))

# Where the built-in-tools gateway Lambda writes browser screenshots
# (infra/builtin_tools_gateway — its own SCREENSHOT_BUCKET must name the same
# bucket). The server only reads it, to serve a screenshot back into the chat
# after the Lambda's presigned URL has expired — which widens the window from one
# hour to the bucket's 7-day expiry, not to forever. Unset -> that route reports
# 503 and the UI keeps whatever the live URL showed.
BROWSER_SCREENSHOT_BUCKET = os.getenv("BROWSER_SCREENSHOT_BUCKET", "")
# The stored tool names whose result may name an object in those buckets, as the
# gateway writes them: "<target>___<tool>". The default is the target the bridge
# Lambda is deployed under (infra/builtin_tools_gateway/deploy.py). Comma-separated;
# change it only if a stack deploys that target under another name.
BROWSER_SCREENSHOT_TOOLS = os.getenv(
    "BROWSER_SCREENSHOT_TOOLS", "builtin-tools___browser_screenshot"
)

# Knowledge bases (infra/modules/s3_knowledge, knowledge_roles, dynamodb).
# All four are required together; with any of them missing the knowledge routes
# return 501 rather than half-working.
KNOWLEDGE_BUCKET = os.getenv("KNOWLEDGE_BUCKET", "")
KNOWLEDGE_TABLE = os.getenv("KNOWLEDGE_TABLE", "")
KB_SERVICE_ROLE_ARN = os.getenv("KB_SERVICE_ROLE_ARN", "")
KB_GATEWAY_ROLE_ARN = os.getenv("KB_GATEWAY_ROLE_ARN", "")

# Buckets a user may attach as a knowledge base source, comma separated. Empty by
# default, which leaves upload-backed knowledge bases as the only kind. This
# mirrors the `source_buckets` Terraform variable that grants the kb-service role
# read access — a bucket named here but not there fails at sync time instead of at
# create time, so the two are meant to be changed together.
KNOWLEDGE_SOURCE_BUCKETS = [
    bucket.strip()
    for bucket in os.getenv("KNOWLEDGE_SOURCE_BUCKETS", "").split(",")
    if bucket.strip()
]
# The stack's own kb-source bucket, where managed S3 knowledge bases keep their
# per-user folders (users/{sub}/{kb_key}/). Distinct from
# KNOWLEDGE_SOURCE_BUCKETS: those are read-only external attachments an admin
# picks from, while this one the server also writes to. Unset -> ordinary users
# cannot create S3-backed knowledge bases (400 at create, not 501).
KNOWLEDGE_PLATFORM_SOURCE_BUCKET = os.getenv("KNOWLEDGE_PLATFORM_SOURCE_BUCKET", "")

# Route each harness's model call through a per-agent application inference
# profile so Bedrock model spend carries the AgentName tag (per-agent actual
# cost in Cost Explorer). Default off: turn on only after a live check confirms
# AgentCore Converse accepts an inference-profile ARN as modelId — otherwise
# harness creation would fail. See spec section G.
MODEL_COST_AIP_ENABLED = os.getenv("MODEL_COST_AIP_ENABLED", "false").lower() == "true"

# --- Insights collector & vended usage logs ----------------------------------
# The background collector reads CloudWatch's vended AgentCore quantities per day
# and writes priced day items into the usage table, so `/summary` never touches
# CloudWatch itself. Off in local dev by default: it needs the usage table, IAM
# for GetMetricData/GetProducts, and one process per stack (a DDB lease guards
# against two).
COLLECTOR_ENABLED = os.getenv("COLLECTOR_ENABLED", "false").lower() == "true"
COLLECTOR_INTERVAL_SECONDS = int(os.getenv("COLLECTOR_INTERVAL_SECONDS", "300"))
# Where AgentCore Runtime USAGE_LOGS (per-session vCPU/GB-hours) are delivered.
# Empty means session-level runtime attribution is off and the page says so.
USAGE_LOG_GROUP = os.getenv("USAGE_LOG_GROUP", "")
USAGE_LOG_DESTINATION_ARN = os.getenv("USAGE_LOG_DESTINATION_ARN", "")

# ── App hosting (static web bundles behind the platform's sign-in) ───────────
# Off unless every value is present: a hosted app is only ever served through
# the signed-cookie gate, and each of these is part of it.
#   APP_HOSTING_ENABLED             the switch (terraform: enable_app_hosting)
#   APPS_TABLE / APPS_BUCKET        the records and the validated bundles (zips)
#   APP_HOSTING_DOMAIN              apps are served at <app>.<this domain>
#   APP_HOSTING_SITE_BUCKET         unpacked content, read only by CloudFront
#   APP_HOSTING_KVS_ARN             CloudFront KeyValueStore: host label -> content prefix
#   APP_HOSTING_KEY_PAIR_ID         CloudFront public key id the cookies name
#   APP_HOSTING_SIGNING_SECRET_ARN  the private key (PEM) that signs them
#   APP_HOSTING_SESSION_SECONDS     how long a pass lasts (60-3600); also the longest
#                                   an already-open app stays open if revoking fails
APP_HOSTING_ENABLED = os.getenv("APP_HOSTING_ENABLED", "false").lower() == "true"
APPS_TABLE = os.getenv("APPS_TABLE", "").strip()
APPS_BUCKET = os.getenv("APPS_BUCKET", "").strip()
APP_HOSTING_DOMAIN = os.getenv("APP_HOSTING_DOMAIN", "").strip().lower()
APP_HOSTING_SITE_BUCKET = os.getenv("APP_HOSTING_SITE_BUCKET", "").strip()
APP_HOSTING_KVS_ARN = os.getenv("APP_HOSTING_KVS_ARN", "").strip()
APP_HOSTING_KEY_PAIR_ID = os.getenv("APP_HOSTING_KEY_PAIR_ID", "").strip()
APP_HOSTING_SIGNING_SECRET_ARN = os.getenv("APP_HOSTING_SIGNING_SECRET_ARN", "").strip()
APP_HOSTING_SESSION_SECONDS = int(os.getenv("APP_HOSTING_SESSION_SECONDS", "900"))
APP_HOSTING_MAX_APPS = int(os.getenv("APP_HOSTING_MAX_APPS", "20"))
APP_HOSTING_MAX_APPS_PER_USER = int(os.getenv("APP_HOSTING_MAX_APPS_PER_USER", "3"))
# Whether an admin may put their own app in front of the whole organisation
# without a second admin. Off: four eyes on every org-wide publish.
APP_HOSTING_SELF_APPROVAL = os.getenv("APP_HOSTING_SELF_APPROVAL", "false").lower() == "true"
APP_HOSTING_RECONCILE_SECONDS = int(os.getenv("APP_HOSTING_RECONCILE_SECONDS", "300"))
# A picture of each app's first screen for its card, taken in an AgentCore
# Browser session after each deploy (services/app_thumbnailer.py). On wherever
# app hosting is; "false" leaves every card with the drawn placeholder.
APP_HOSTING_THUMBNAILS = os.getenv("APP_HOSTING_THUMBNAILS", "true").lower() == "true"

# ── App builder (terraform: enable_app_builder) ──────────────────────────────
# The image an app-builder session works in and the role it runs as. Off unless
# both are set. Subnets and security groups are optional: without them the
# workspace is on AgentCore's own network, outside this VPC.
APP_BUILDER_IMAGE_URI = os.getenv("APP_BUILDER_IMAGE_URI", "").strip()
APP_BUILDER_ROLE_ARN = os.getenv("APP_BUILDER_ROLE_ARN", "").strip()
APP_BUILDER_HARNESS_NAME = os.getenv("APP_BUILDER_HARNESS_NAME", "").strip() or "app_builder"
APP_BUILDER_SUBNETS = [v.strip() for v in os.getenv("APP_BUILDER_SUBNETS", "").split(",") if v.strip()]
APP_BUILDER_SECURITY_GROUPS = [
    v.strip() for v in os.getenv("APP_BUILDER_SECURITY_GROUPS", "").split(",") if v.strip()
]
