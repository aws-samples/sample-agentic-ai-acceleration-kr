# A self-contained environment: VPC, ALB, ECS services and every backing
# resource the platform needs, all named from `var.project`.
#
# The full stack: every resource is named from `var.project` (default `bap`), so
# the whole deployment shares one greppable prefix.

data "aws_caller_identity" "current" {}

locals {
  # New configurations can opt in without changing the names in existing state.
  bucket_suffix = var.bucket_suffix == "-<account-id>" ? "-${data.aws_caller_identity.current.account_id}" : var.bucket_suffix

  # Service discovery is per-VPC, but the namespace is a global name in Cloud
  # Map, so it is prefixed like everything else. Held here rather than read back
  # from the ecs module's output, which the module's own input cannot reference.
  namespace_name = "${var.project}.local"

  # The stack's own source bucket plus anything the operator added. Both the IAM
  # grant and the server's picker read this one list, so a bucket cannot be
  # offered in the UI without also being readable by Bedrock.
  knowledge_source_buckets = compact(concat(
    [module.s3_knowledge.source_bucket_name],
    var.knowledge_source_buckets,
  ))

  # TLS is on exactly when a certificate is named. Known at plan time (it is a
  # plain variable, not a resource attribute), which the listener counts need.
  https_enabled = var.certificate_arn != ""

  # What users type in the address bar. With TLS this must be a name the
  # certificate covers; without it the ALB's own DNS name is the only option.
  public_host = var.public_host != "" ? var.public_host : module.ecs.alb_dns_name

  # Login providers besides the Cognito password form. One Microsoft Entra ID
  # entry when `oidc_issuer_url` is set, nothing otherwise — the server then
  # offers only the password login. The browser does Authorization Code + PKCE
  # against the issuer and the server verifies the id_token with the audience
  # below; `admin_groups` / `admin_emails` are the server's role rules and are
  # never sent to the browser (/api/auth/config omits them).
  #
  # The callback must be registered on the Entra app as an SPA redirect URI.
  # With no explicit `oidc_redirect_uris` it is derived from public_host, which
  # needs TLS (Entra refuses http:// except localhost).
  oidc_redirect_uris = (
    length(var.oidc_redirect_uris) > 0
    ? var.oidc_redirect_uris
    : (var.public_host != "" ? ["https://${var.public_host}/auth/callback"] : [])
  )
  oidc_providers = var.oidc_issuer_url == "" ? [] : [
    {
      id             = "entra"
      label          = var.oidc_provider_label
      issuer_url     = var.oidc_issuer_url
      audience       = var.oidc_audience != "" ? var.oidc_audience : var.oidc_client_id
      client_id      = var.oidc_client_id
      redirect_uris  = local.oidc_redirect_uris
      scopes         = "openid profile email offline_access"
      groups_claim   = "groups"
      required_group = var.oidc_required_group
      admin_groups   = var.oidc_admin_groups
      admin_emails   = var.oidc_admin_emails
    },
  ]
}

module "network" {
  source            = "../../modules/network"
  project           = var.project
  azs               = var.azs
  alb_ingress_cidrs = var.alb_ingress_cidrs
  enable_https      = local.https_enabled
  hibernate         = var.hibernate
}

module "dynamodb" {
  source = "../../modules/dynamodb"

  # Unlike every other module, this one's names do not derive from `project`, so
  # they have to be namespaced by hand — `agent-artifacts` already exists in the
  # account and Terraform would fail trying to create it again.
  table_name           = "${var.project}-threads"
  artifacts_table_name = "${var.project}-artifacts"
  knowledge_table_name = "${var.project}-knowledge-bases"
  usage_table_name     = "${var.project}-usage"
  prefs_table_name     = "${var.project}-prefs"
  users_table_name     = "${var.project}-users"
  teams_table_name     = "${var.project}-teams"
  runs_table_name      = "${var.project}-runs"
  allow_destroy        = var.allow_destroy

  # App hosting's records; absent from the plan when the feature is off.
  enable_apps_table = var.enable_app_hosting
  apps_table_name   = "${var.project}-apps"
}

# App hosting (optional): the bundles and site buckets, the CloudFront
# distribution for *.<app_hosting_domain> and its signing key. Absent from the
# plan when enable_app_hosting = false. See infra/README.md "앱 호스팅".
module "app_hosting" {
  source          = "../../modules/app_hosting"
  count           = var.enable_app_hosting ? 1 : 0
  project         = var.project
  region          = var.region
  bucket_suffix   = local.bucket_suffix
  domain          = var.app_hosting_domain
  certificate_arn = var.app_hosting_certificate_arn
  # The platform's own address unless told otherwise.
  platform_url = (
    var.app_hosting_platform_url != "" ? var.app_hosting_platform_url
    : (var.public_host != "" && var.certificate_arn != "" ? "https://${var.public_host}" : "")
  )
  zone_id       = var.app_hosting_zone_id
  allow_destroy = var.allow_destroy

  python_bin             = var.registry_python_bin
  signing_key_generation = var.app_hosting_signing_key_generation

  providers = {
    aws           = aws
    aws.us_east_1 = aws.us_east_1
  }
}

module "ecr" {
  source = "../../modules/ecr"

  repositories = [
    "${var.project}/server",
    "${var.project}/web",
    "${var.project}/agent-runtime",
  ]
}

module "cognito" {
  source         = "../../modules/cognito"
  project        = var.project
  admin_email    = var.admin_email
  admin_password = var.admin_password
  user_email     = var.user_email
  user_password  = var.user_password
}

# Agent Registry. Off (enable_agent_registry=false) where an org SCP blocks the
# bedrock-agentcore registry actions — AGENT_REGISTRY_ID then wires empty and
# auto-registration is off. Replaces commenting the module out by hand.
module "agent_registry" {
  count         = var.enable_agent_registry ? 1 : 0
  source        = "../../modules/agent_registry"
  project       = var.project
  region        = var.region
  auto_approval = var.registry_auto_approval
  python_bin    = var.registry_python_bin
  # Empty map = the module's default schema (owner/team/tier).
  custom_metadata_schema = length(var.registry_custom_metadata_schema) > 0 ? var.registry_custom_metadata_schema : null
  kms_key_arn            = var.registry_kms_key_arn
  approval_email         = var.alert_email
}

locals {
  registry_mcp_endpoint = var.enable_agent_registry && var.registry_tool_on_gateway ? module.agent_registry[0].mcp_endpoint : ""
  registry_arn          = var.enable_agent_registry ? module.agent_registry[0].registry_arn : ""
  registry_sync_role    = var.enable_agent_registry ? module.agent_registry[0].sync_role_arn : ""
  # One list for the gateway policies and the server task: the server writes the
  # platform forbid and narrows personal grants with these same values, so a
  # second copy could drift from what the Cedar permit recognises.
  platform_role_names = concat([
    "${var.project}-agent-runtime",
    module.harness_role.role_name,
    # The server itself lists and calls this gateway (MCP Apps discovery, the
    # admin tool tester) with its task role; without a permit ENFORCE empties
    # its tools/list.
    "${var.project}-ecs-task",
  ], var.extra_platform_role_names)
  # Same condition as mcp_gateway's attach_registry: the forbid may only name
  # tools the gateway actually has.
  registry_target_name = var.enable_agent_registry && var.registry_tool_on_gateway ? "registry" : ""
}

# The activation status is account-global: two states declaring the same keys
# would fight over one resource, so a second stack in the same account sets
# activate_cost_allocation_tags = false.
module "cost_allocation_tags" {
  source = "../../modules/cost_allocation_tags"
  count  = var.activate_cost_allocation_tags ? 1 : 0
}

module "bedrock_guardrail" {
  source  = "../../modules/bedrock_guardrail"
  project = var.project
  region  = var.region
  tier    = var.guardrail_tier

  pii_block_entities = var.guardrail_pii_block
  pii_mask_entities  = var.guardrail_pii_mask
  pii_block_patterns = var.guardrail_pii_patterns
  denied_topics      = var.guardrail_denied_topics

  grounding_threshold = var.guardrail_grounding_threshold
  python_bin          = var.registry_python_bin
}

module "policy_engine" {
  source  = "../../modules/policy_engine"
  count   = var.enable_gateway_policy ? 1 : 0
  project = var.project
}

# Identity gate: the pass table and the Lambda every gateway runs as its REQUEST
# interceptor. The server writes who is in the chat for each running turn; the
# Lambda checks each tool call against it (see the module).
module "identity_gate" {
  count              = var.identity_gate_mode == "off" ? 0 : 1
  source             = "../../modules/identity_gate"
  project            = var.project
  mode               = var.identity_gate_mode
  service_role_names = var.identity_gate_service_role_names
  log_retention_days = var.identity_gate_log_retention_days
}

locals {
  identity_gate_on         = var.identity_gate_mode != "off"
  identity_gate_lambda_arn = local.identity_gate_on ? module.identity_gate[0].lambda_arn : ""
  identity_gate_table_arn  = local.identity_gate_on ? module.identity_gate[0].table_arn : ""
  identity_gate_table_name = local.identity_gate_on ? module.identity_gate[0].table_name : ""
}

module "mcp_gateway" {
  source                   = "../../modules/mcp_gateway"
  python_bin               = var.registry_python_bin
  project                  = var.project
  region                   = var.region
  web_search_backend       = var.web_search_backend
  runtime_mcp_servers      = var.runtime_mcp_servers
  runtime_mcp_listing_mode = var.runtime_mcp_listing_mode
  attach_registry          = var.enable_agent_registry && var.registry_tool_on_gateway
  registry_mcp_endpoint    = local.registry_mcp_endpoint
  registry_arn             = local.registry_arn
  attach_policy_engine     = var.enable_gateway_policy
  policy_engine_arn        = var.enable_gateway_policy ? module.policy_engine[0].engine_arn : ""
  policy_mode              = var.policy_mode
  demo_tools               = var.demo_tools
  attach_interceptor       = local.identity_gate_on
  interceptor_lambda_arn   = local.identity_gate_lambda_arn
}

module "s3_skills" {
  source        = "../../modules/s3_skills"
  project       = var.project
  region        = var.region
  bucket_suffix = local.bucket_suffix
}

module "s3_artifacts" {
  source        = "../../modules/s3_artifacts"
  project       = var.project
  region        = var.region
  bucket_suffix = local.bucket_suffix
}

module "s3_knowledge" {
  source        = "../../modules/s3_knowledge"
  project       = var.project
  region        = var.region
  bucket_suffix = local.bucket_suffix
}

module "knowledge_roles" {
  source               = "../../modules/knowledge_roles"
  project              = var.project
  region               = var.region
  knowledge_bucket_arn = module.s3_knowledge.bucket_arn
  source_buckets       = local.knowledge_source_buckets
  # Every knowledge base gateway runs the identity gate with this role.
  attach_identity_gate     = local.identity_gate_on
  identity_gate_lambda_arn = local.identity_gate_lambda_arn
}

# Tool confirmation: the table and hook Lambda behind "ask me before this tool
# runs" on a harness. Always created: neither costs anything until a builder
# marks a tool.
module "tool_approval" {
  source  = "../../modules/tool_approval"
  project = var.project
}

module "harness_role" {
  source                   = "../../modules/harness_role"
  project                  = var.project
  region                   = var.region
  skills_bucket_arn        = module.s3_skills.bucket_arn
  create_boundary          = true
  guardrail_arn            = var.harness_guardrail ? module.bedrock_guardrail.guardrail_arn : ""
  tool_approval_lambda_arn = module.tool_approval.lambda_arn
}

# The app builder's image repository and its own narrow role (docs/app-builder.md).
module "app_builder" {
  source        = "../../modules/app_builder"
  count         = var.enable_app_builder ? 1 : 0
  project       = var.project
  region        = var.region
  image_tag     = var.app_builder_image_tag
  model_ids     = concat([var.bedrock_model_id], var.allowed_models)
  cost_profiles = var.enable_model_cost_aip
  guardrail_arn = var.harness_guardrail ? module.bedrock_guardrail.guardrail_arn : ""
}

resource "terraform_data" "app_builder_settings" {
  count = var.enable_app_builder ? 1 : 0

  lifecycle {
    precondition {
      condition     = var.enable_app_hosting
      error_message = "enable_app_builder needs enable_app_hosting = true: that is where what it builds is published."
    }
    precondition {
      condition     = (length(var.app_builder_subnet_ids) == 0) == (length(var.app_builder_security_group_ids) == 0)
      error_message = "Set app_builder_subnet_ids and app_builder_security_group_ids together."
    }
  }
}

module "gateway_policies" {
  source = "../../modules/gateway_policies"
  count  = var.enable_gateway_policy ? 1 : 0
  # A policy naming a tool fails validation until the target carries it.
  depends_on           = [module.mcp_gateway.tools_ready]
  project              = var.project
  policy_engine_id     = module.policy_engine[0].engine_id
  gateway_arn          = module.mcp_gateway.gateway_arn
  target_name          = "${var.project}-platform-tools"
  account_id           = data.aws_caller_identity.current.account_id
  platform_role_names  = local.platform_role_names
  registry_target_name = local.registry_target_name
  # Workshop demo: the amount cap on approve_expense, by role name. Team roles
  # themselves are the Organization page's (`<project>-harness-<team>`).
  demo_expense_role_names = var.demo_tools ? [for t in var.demo_expense_teams : "${var.project}-harness-${t}"] : []
}

# Execution role for the hand-deployed agent runtimes (agent-runtime/scripts/
# deploy.sh with EXECUTION_ROLE set). Mirrors the AgentCore toolkit's managed
# policy plus the InvokeGateway grant the toolkit omits — see the module.
module "agent_runtime_role" {
  source  = "../../modules/agent_runtime_role"
  project = var.project
  region  = var.region
}

# Per-session runtime usage: the log group and delivery destination the server
# points every runtime's USAGE_LOGS at. See modules/observability.
module "observability" {
  source  = "../../modules/observability"
  project = var.project
}

module "iam" {
  source                      = "../../modules/iam"
  project                     = var.project
  region                      = var.region
  dynamodb_table_arn          = module.dynamodb.table_arn
  skills_bucket_arn           = module.s3_skills.bucket_arn
  artifacts_table_arn         = module.dynamodb.artifacts_table_arn
  artifacts_bucket_arn        = module.s3_artifacts.bucket_arn
  harness_execution_role_arn  = module.harness_role.role_arn
  app_builder_role_arn        = var.enable_app_builder ? module.app_builder[0].role_arn : ""
  knowledge_bucket_arn        = module.s3_knowledge.bucket_arn
  knowledge_table_arn         = module.dynamodb.knowledge_table_arn
  kb_service_role_arn         = module.knowledge_roles.kb_service_role_arn
  kb_gateway_role_arn         = module.knowledge_roles.kb_gateway_role_arn
  knowledge_source_bucket_arn = module.s3_knowledge.source_bucket_arn
  # Comma-separated when the stack runs more than one built-in-tools gateway.
  browser_screenshot_bucket_arn = join(",", [
    for name in split(",", var.browser_screenshot_bucket) :
    "arn:aws:s3:::${trimspace(name)}" if trimspace(name) != ""
  ])
  grounding_guardrail_arn  = module.bedrock_guardrail.grounding_guardrail_arn
  usage_table_arn          = module.dynamodb.usage_table_arn
  prefs_table_arn          = module.dynamodb.prefs_table_arn
  users_table_arn          = module.dynamodb.users_table_arn
  teams_table_arn          = module.dynamodb.teams_table_arn
  runs_table_arn           = module.dynamodb.runs_table_arn
  tool_approvals_table_arn = module.tool_approval.table_arn
  attach_turn_passes       = local.identity_gate_on
  # The server attaches the gate to knowledge gateways; it must not be able to
  # take it off the platform ones.
  protect_platform_gateways = true
  protected_gateway_ids     = var.identity_gate_platform_gateway_ids
  turn_passes_table_arn     = local.identity_gate_table_arn
  team_role_boundary_arn    = module.harness_role.boundary_arn
  policy_engine_arn         = var.enable_gateway_policy ? module.policy_engine[0].engine_arn : ""
  gateway_arn               = module.mcp_gateway.gateway_arn
  user_pool_arn             = module.cognito.user_pool_arn
  registry_sync_role_arn    = local.registry_sync_role

  # App hosting grants (modules/iam task_apps). All empty when the feature is off.
  enable_app_hosting             = var.enable_app_hosting
  app_hosting_bucket_arn         = var.enable_app_hosting ? module.app_hosting[0].bucket_arn : ""
  app_hosting_site_bucket_arn    = var.enable_app_hosting ? module.app_hosting[0].site_bucket_arn : ""
  app_hosting_table_arn          = var.enable_app_hosting ? module.dynamodb.apps_table_arn : ""
  app_hosting_kvs_arn            = var.enable_app_hosting ? module.app_hosting[0].kvs_arn : ""
  app_hosting_signing_secret_arn = var.enable_app_hosting ? module.app_hosting[0].signing_secret_arn : ""
}

locals {
  # Server settings for app hosting, merged into server_env only when enabled, so
  # an existing deployment's task definition is unchanged. The signing key is
  # passed by ARN only: its value is read by the server at runtime, never placed
  # in the task definition.
  app_hosting_env = var.enable_app_hosting ? {
    APP_HOSTING_ENABLED            = "true"
    APPS_TABLE                     = module.dynamodb.apps_table_name
    APPS_BUCKET                    = module.app_hosting[0].bucket_name
    APP_HOSTING_DOMAIN             = var.app_hosting_domain
    APP_HOSTING_SITE_BUCKET        = module.app_hosting[0].site_bucket_name
    APP_HOSTING_KVS_ARN            = module.app_hosting[0].kvs_arn
    APP_HOSTING_KEY_PAIR_ID        = module.app_hosting[0].key_pair_id
    APP_HOSTING_SIGNING_SECRET_ARN = module.app_hosting[0].signing_secret_arn
    APP_HOSTING_SESSION_SECONDS    = tostring(var.app_hosting_session_seconds)
    APP_HOSTING_MAX_APPS           = tostring(var.app_hosting_max_apps)
    APP_HOSTING_MAX_APPS_PER_USER  = tostring(var.app_hosting_max_apps_per_user)
    APP_HOSTING_SELF_APPROVAL      = tostring(var.app_hosting_self_approval)
  } : {}

  app_builder_env = var.enable_app_builder ? {
    APP_BUILDER_IMAGE_URI       = module.app_builder[0].image_uri
    APP_BUILDER_ROLE_ARN        = module.app_builder[0].role_arn
    APP_BUILDER_HARNESS_NAME    = module.app_builder[0].harness_name
    APP_BUILDER_SUBNETS         = join(",", var.app_builder_subnet_ids)
    APP_BUILDER_SECURITY_GROUPS = join(",", var.app_builder_security_group_ids)
  } : {}
}

locals {
  server_env = merge({
    AWS_REGION             = var.region
    PLATFORM               = var.project
    MODEL_COST_AIP_ENABLED = tostring(var.enable_model_cost_aip)
    DYNAMODB_THREADS_TABLE = module.dynamodb.table_name
    BEDROCK_MODEL_ID       = var.bedrock_model_id
    # Per-thread model overrides may pick only these; the server refuses any other.
    ALLOWED_MODELS              = join(",", var.allowed_models)
    COGNITO_USER_POOL_CLIENT_ID = module.cognito.client_id
    COGNITO_USER_POOL_ID        = module.cognito.user_pool_id
    COGNITO_REGION              = var.region
    # OIDC login providers (Microsoft Entra ID). Empty array = password login
    # only. The server routes each bearer token by `iss` to Cognito or to one
    # of these (server/core/auth.py).
    OIDC_PROVIDERS_JSON             = jsonencode(local.oidc_providers)
    USERS_TABLE                     = module.dynamodb.users_table_name
    AGENT_RUNTIME_ARN               = var.agent_runtime_arn
    AGENT_RUNTIME_DISCOVERY_REGIONS = var.agent_runtime_discovery_regions
    AGENT_REGISTRY_ID               = var.enable_agent_registry ? module.agent_registry[0].registry_id : ""
    # Offered by the Register dialog as the IAM credential for record sync.
    REGISTRY_SYNC_ROLE_ARN     = local.registry_sync_role
    HARNESS_EXECUTION_ROLE_ARN = module.harness_role.role_arn
    # The guardrail the server adds to every harness model call. Empty = none.
    HARNESS_GUARDRAIL_ID      = var.harness_guardrail ? module.bedrock_guardrail.guardrail_arn : ""
    HARNESS_GUARDRAIL_VERSION = var.harness_guardrail ? module.bedrock_guardrail.guardrail_version : ""
    # The grounding-check guardrail the server applies after a knowledge-base
    # turn. Empty = no check.
    GROUNDING_GUARDRAIL_ID      = module.bedrock_guardrail.grounding_guardrail_arn
    GROUNDING_GUARDRAIL_VERSION = module.bedrock_guardrail.grounding_guardrail_version
    # Registry approval takes a second admin unless the operator opts out.
    REGISTRY_ALLOW_SELF_APPROVAL = tostring(var.registry_allow_self_approval)
    # Organization page: teams the server creates at runtime live here; the
    # server fences their roles with the boundary and writes their Cedar
    # policies to the engine (empty when the stack has none).
    TEAMS_TABLE = module.dynamodb.teams_table_name
    # Chat runs across server tasks: which task holds the turn on a thread, so a
    # second request is refused and a reattach or Stop reaches it.
    RUNS_TABLE = module.dynamodb.runs_table_name
    # Tool confirmation: where the server and the hook Lambda meet, and the
    # function a harness with confirm patterns gets as its before_tool_call hook.
    TOOL_APPROVAL_TABLE      = module.tool_approval.table_name
    TOOL_APPROVAL_LAMBDA_ARN = module.tool_approval.lambda_arn
    # Identity gate: the server writes who is in the chat for each running turn
    # (TURN_PASS_TABLE) and binds it to the role the tool calls must come from.
    # The Lambda's ARN is for the knowledge base gateways the server creates.
    IDENTITY_GATE_MODE              = var.identity_gate_mode
    TURN_PASS_TABLE                 = local.identity_gate_table_name
    IDENTITY_GATE_LAMBDA_ARN        = local.identity_gate_lambda_arn
    IDENTITY_GATE_RUNTIME_ROLE      = var.identity_gate_runtime_role_name != "" ? var.identity_gate_runtime_role_name : module.agent_runtime_role.role_name
    IDENTITY_GATE_SERVER_ROLE       = "${var.project}-ecs-task"
    IDENTITY_GATE_PLATFORM_GATEWAYS = join(",", var.identity_gate_platform_gateway_ids)
    TEAM_ROLE_BOUNDARY_ARN          = module.harness_role.boundary_arn
    POLICY_ENGINE_ID                = var.enable_gateway_policy ? module.policy_engine[0].engine_id : ""
    MCP_GATEWAY_ARN                 = module.mcp_gateway.gateway_arn
    # Actions the server adds to every team's Cedar policy. Default: the
    # web-search connector's tool, which exists only with the agentcore backend.
    TEAM_SHARED_ACTIONS = join(",", length(var.team_shared_actions) > 0 ? [
      for a in var.team_shared_actions : a
      if var.web_search_backend == "agentcore" || !startswith(a, "${var.project}-web-search___")
    ] : (var.web_search_backend == "agentcore" ? ["${var.project}-web-search___WebSearch"] : []))
    # Tools whose terraform Cedar policy carries an argument condition (the
    # demo expense amount cap). The server refuses them in a team's tool list
    # because its generated policies have no conditions.
    TEAM_CONDITIONED_ACTIONS = var.demo_tools && length(var.demo_expense_teams) > 0 ? "${var.project}-platform-tools___approve_expense" : ""
    DEMO_EXPENSE_TEAMS       = join(",", var.demo_expense_teams)
    # Personal tool grants: the longest one an admin may give, and the two
    # values the server needs to write the platform forbid and narrow a grant —
    # the same ones the gateway policies above use.
    TOOL_GRANT_MAX_DAYS     = tostring(var.tool_grant_max_days)
    PLATFORM_ROLE_NAMES     = join(",", local.platform_role_names)
    REGISTRY_GATEWAY_TARGET = local.registry_target_name
    MCP_GATEWAY_ID          = module.mcp_gateway.gateway_id
    SKILLS_BUCKET           = module.s3_skills.bucket_name
    ARTIFACTS_BUCKET        = module.s3_artifacts.bucket_name
    ARTIFACTS_TABLE         = module.dynamodb.artifacts_table_name
    USAGE_TABLE             = module.dynamodb.usage_table_name
    PREFS_TABLE             = module.dynamodb.prefs_table_name
    # The insights collector runs inside the server task (one per stack; a DDB
    # lease guards a second replica) and reads per-session usage from the
    # vended log group below.
    COLLECTOR_ENABLED         = "true"
    USAGE_LOG_GROUP           = module.observability.log_group_name
    USAGE_LOG_DESTINATION_ARN = module.observability.destination_arn
    BROWSER_SCREENSHOT_BUCKET = var.browser_screenshot_bucket
    KNOWLEDGE_BUCKET          = module.s3_knowledge.bucket_name
    KNOWLEDGE_TABLE           = module.dynamodb.knowledge_table_name
    KB_SERVICE_ROLE_ARN       = module.knowledge_roles.kb_service_role_arn
    KB_GATEWAY_ROLE_ARN       = module.knowledge_roles.kb_gateway_role_arn
    # Same list the kb-service role was granted above, so the buckets the UI
    # offers are exactly the ones Bedrock can read.
    KNOWLEDGE_SOURCE_BUCKETS = join(",", local.knowledge_source_buckets)
    # The stack's own source bucket, which managed S3 knowledge bases write to.
    KNOWLEDGE_PLATFORM_SOURCE_BUCKET = module.s3_knowledge.source_bucket_name
  }, local.app_hosting_env, local.app_builder_env)
}

module "ecs" {
  source             = "../../modules/ecs"
  project            = var.project
  region             = var.region
  vpc_id             = module.network.vpc_id
  public_subnet_ids  = module.network.public_subnet_ids
  private_subnet_ids = module.network.private_subnet_ids
  alb_sg_id          = module.network.alb_sg_id
  web_sg_id          = module.network.web_sg_id
  server_sg_id       = module.network.server_sg_id
  execution_role_arn = module.iam.execution_role_arn
  task_role_arn      = module.iam.task_role_arn
  web_task_role_arn  = module.iam.web_task_role_arn
  server_image       = var.server_image
  web_image          = var.web_image
  desired_count      = var.desired_count
  server_cpu         = var.server_cpu
  server_memory      = var.server_memory
  web_cpu            = var.web_cpu
  web_memory         = var.web_memory
  web_tasks          = var.web_tasks
  server_tasks       = var.server_tasks
  enable_https       = local.https_enabled
  certificate_arn    = var.certificate_arn
  enable_http2       = var.alb_enable_http2

  namespace_name = local.namespace_name

  server_env = local.server_env

  web_env = {
    # The web container proxies API calls at runtime rather than baking in a
    # destination; see web/src/middleware.ts.
    BACKEND_ORIGIN = "http://server.${local.namespace_name}:8000"
    # An https page cannot embed an http sandbox (mixed content), so with TLS the
    # sandbox moves to :8443 on the same host — a different port is still a
    # different browser origin, and one certificate covers both.
    SANDBOX_ORIGIN = (
      local.https_enabled
      ? "https://${local.public_host}:8443"
      : "http://${module.ecs.alb_dns_name}:8081"
    )
  }
}

# The plan stops here rather than quietly building an HTTP-only platform. A
# variable validation cannot read a second variable on the Terraform versions
# this stack supports (>= 1.6), so the rule lives on a resource that holds nothing.
resource "terraform_data" "transport_security" {
  lifecycle {
    precondition {
      condition     = var.certificate_arn != "" || var.allow_insecure_http
      error_message = "certificate_arn is empty, so the ALB would serve plain HTTP. Set certificate_arn (and public_host) for HTTPS, or allow_insecure_http = true for a demo on a trusted network."
    }
  }
}

module "waf" {
  source     = "../../modules/waf"
  count      = var.enable_waf ? 1 : 0
  project    = var.project
  alb_arn    = module.ecs.alb_arn
  rate_limit = var.waf_rate_limit
}

module "alarms" {
  source                  = "../../modules/alarms"
  project                 = var.project
  alert_email             = var.alarm_notification_email == "" ? var.alert_email : var.alarm_notification_email
  alb_arn_suffix          = module.ecs.alb_arn_suffix
  target_group_arn_suffix = module.ecs.target_group_arn_suffix
  usage_table_name        = module.dynamodb.usage_table_name
}
