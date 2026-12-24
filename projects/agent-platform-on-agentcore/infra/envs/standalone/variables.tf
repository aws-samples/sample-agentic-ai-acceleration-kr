variable "project" {
  description = "Name prefix for every resource in this environment."
  type        = string
  default     = "bap"
}

variable "cost_center" {
  description = "CostCenter tag applied to every resource for billing allocation."
  type        = string
  default     = "bap"
}

variable "enable_model_cost_aip" {
  description = <<-EOT
    Route each harness's model call through a per-agent application inference
    profile so Bedrock model spend is attributable per agent (AgentName tag),
    which fills the per-agent model cost on /insights with actual billed dollars.

    Off by default: turn on only after confirming AgentCore accepts an inference
    profile ARN as modelId (see docs/superpowers live-verification). Any AIP
    failure falls back to the base model id, so harness creation is never blocked.
    Sets the server's MODEL_COST_AIP_ENABLED.
  EOT
  type        = bool
  default     = false
}

variable "region" {
  type    = string
  default = "ap-northeast-1"
}

variable "azs" {
  description = "ALB requires two AZs, so both subnet lists are two long."
  type        = list(string)
  default     = ["ap-northeast-1a", "ap-northeast-1c"]
}

variable "bedrock_model_id" {
  type    = string
  default = "global.anthropic.claude-sonnet-5-5"
}

# Models a per-thread override may pick, for every agent (runtime or harness),
# in picker order. The server refuses any other; a team's list can only narrow
# this one. Empty list = no model override is offered. Use inference-profile
# ids (global.*): Claude 5 foundation-model ids are rejected by ConverseStream
# with an on-demand-throughput ValidationException.
variable "allowed_models" {
  type        = list(string)
  description = "Models a per-thread override may pick, for every agent, in picker order. Empty disables model overrides."
  default = [
    "global.anthropic.claude-sonnet-5-5",
    "global.anthropic.claude-opus-5-5",
    "global.anthropic.claude-haiku-5-5",
  ]
}

variable "admin_email" {
  type = string
}

variable "admin_password" {
  type      = string
  sensitive = true
}

variable "user_email" {
  type = string
}

variable "user_password" {
  type      = string
  sensitive = true
}

variable "server_image" {
  description = <<-EOT
    Full ECR image URI for the server, with tag.

    Defaults to a public placeholder because the ECR repositories are created by
    this same apply: on the first run there is nothing to reference yet. Push the
    real images, then set this and re-apply.
  EOT
  type        = string
  default     = "public.ecr.aws/docker/library/busybox:latest"
  # `server_image = ""` is a value, not "unset": it passed plan and failed the
  # apply at RegisterTaskDefinition. Remove the line to get the placeholder.
  validation {
    condition     = trimspace(var.server_image) != ""
    error_message = "server_image is empty. Remove the line from terraform.tfvars to use the placeholder, or set a full image URI."
  }
}

variable "web_image" {
  description = "Full ECR image URI for web, with tag. See `server_image` for why it starts as a placeholder."
  type        = string
  default     = "public.ecr.aws/docker/library/busybox:latest"
  validation {
    condition     = trimspace(var.web_image) != ""
    error_message = "web_image is empty. Remove the line from terraform.tfvars to use the placeholder, or set a full image URI."
  }
}

variable "agent_runtime_arn" {
  description = "Default AgentCore runtime the chat invokes. Optional: the UI can also pick one from the registry."
  type        = string
  default     = ""
}

variable "registry_auto_approval" {
  description = <<-EOT
    Approve registry records on creation. Off by default: a record published
    to the registry is then DRAFT until an admin approves it, so a new stack does
    not put unreviewed agents or MCP servers in front of every user. Turning it
    on in a running stack also changes approval for records created afterwards
    (the module re-applies it to the existing registry on the next apply).
  EOT
  type        = bool
  default     = false
}

variable "activate_cost_allocation_tags" {
  description = <<-EOT
    Hold `Platform`/`AgentName` Active as cost allocation tags, which is what
    gives /insights per-agent billed cost. Turn this off for the very first apply
    into a fresh account: Billing rejects a key it has not yet seen on billed
    usage, and that lags up to 24 hours after the first harness runs.
  EOT
  type        = bool
  default     = true
}

variable "web_search_backend" {
  description = "Web search on the MCP gateway: agentcore (native AgentCore Web Search connector, default) or none."
  type        = string
  default     = "agentcore"
}

variable "runtime_mcp_listing_mode" {
  description = "tools/list handling for runtime_mcp_servers targets: DEFAULT (synchronised schema; run `infra/modules/mcp_gateway/scripts/gateway_target.py sync` after redeploying a server with new tools) or DYNAMIC (asks the server every time — its cold start then sits in every agent session's tool load)."
  type        = string
  default     = "DEFAULT"
}

variable "runtime_mcp_servers" {
  description = "MCP servers on AgentCore Runtime to attach to the MCP gateway: target name => runtime ARN. e.g. { \"my-server\" = \"<runtime ARN>\" }."
  type        = map(string)
  default     = {}
}

variable "desired_count" {
  description = "Tasks per service. 0 parks the environment without destroying it."
  type        = number
  default     = 1
}

# Task sizes. The defaults suit a pilot. Load-tested 2026-10-18 at 1,000 users
# (88k threads, 90 days of ledger): one 512-CPU server saturated at ~50 req/s
# and one 256-CPU web proxy at the same point. The server is one Python process,
# so a task gets the most out of 1024 CPU; beyond that it scales out
# (server_tasks; chat runs are leased across tasks). The web proxy is stateless
# and scales out too (web_tasks).
variable "server_cpu" {
  description = "Server task CPU units (512 = 0.5 vCPU). 1024 for an organisation-wide rollout."
  type        = number
  default     = 512
}

variable "server_memory" {
  description = "Server task memory (MiB)."
  type        = number
  default     = 1024
}

variable "web_cpu" {
  description = "Web task CPU units."
  type        = number
  default     = 256
}

variable "web_memory" {
  description = "Web task memory (MiB)."
  type        = number
  default     = 512
}

variable "web_tasks" {
  description = "Web tasks (stateless proxy, scales out). Ignored while desired_count = 0."
  type        = number
  default     = 1
}

variable "server_tasks" {
  description = "Server tasks. Two also keep chat up while one is replaced by a deploy. Ignored while desired_count = 0."
  type        = number
  default     = 1
}

variable "knowledge_source_buckets" {
  description = <<-EOT
    Existing buckets users may attach as knowledge base sources, by name.

    Empty leaves uploads as the only kind of knowledge base. Each name here grants
    the kb-service role read access and appears in the UI's bucket picker, so a new
    bucket is a deploy — see modules/knowledge_roles for why that is preferred over
    letting the server edit IAM at runtime.
  EOT
  type        = list(string)
  default     = []
}

variable "browser_screenshot_bucket" {
  description = <<-EOT
    The built-in-tools gateway's screenshot bucket, by name.

    Created outside Terraform by infra/builtin_tools_gateway/deploy.py, which prints
    it on `up` (it is named "<project>-builtin-tools-<account>"). Setting it lets the
    chat re-render a browser screenshot after the Lambda's presigned URL has expired;
    empty leaves that route reporting 503 and the image simply stops loading after an
    hour. A stack with more than one such gateway (one per `--project`) lists every
    bucket, comma-separated.
  EOT
  type        = string
  default     = ""
}

variable "alert_email" {
  type        = string
  default     = ""
  description = "Default email for CloudWatch alarms and enabled registry approval notifications. Empty disables email subscriptions."
}

variable "alarm_notification_email" {
  type        = string
  default     = ""
  nullable    = false
  description = "CloudWatch alarm email override. Leave empty to use alert_email."
}

variable "alb_ingress_cidrs" {
  description = "CIDRs allowed inbound to the ALB (443 and 8443 with TLS; 80 and 8081 without). No default: who may reach the platform is decided at install time, not inherited. Office or VPN ranges, e.g. [\"203.0.113.0/24\"]; [\"0.0.0.0/0\"] opens it to the internet and has to be written out."
  type        = list(string)
  validation {
    condition     = length(var.alb_ingress_cidrs) > 0 && alltrue([for c in var.alb_ingress_cidrs : can(cidrhost(c, 0))])
    error_message = "alb_ingress_cidrs needs at least one CIDR block, e.g. [\"203.0.113.0/24\"]."
  }
}

variable "allow_insecure_http" {
  description = "Deploy without a certificate, on plain HTTP. false (default) refuses the plan until certificate_arn is set: sign-in tokens and every conversation would cross the network unencrypted. true is for a short-lived demo on a network you trust."
  type        = bool
  default     = false
}

variable "certificate_arn" {
  description = <<-EOT
    ACM certificate ARN for the ALB, in this region. Setting it turns on TLS:
    :443 (web) and :8443 (MCP Apps sandbox) listeners, :80 redirecting to :443,
    and the sandbox origin moving to https. Empty keeps the HTTP-only ALB.

    Browser features that need a secure context (PKCE, clipboard, randomUUID)
    and IdPs that refuse http redirect URIs both need this. Pair it with
    public_host so the sandbox origin is a name the certificate covers.
  EOT
  type        = string
  default     = ""
}

variable "public_host" {
  description = "Hostname users open (a DNS name pointing at the ALB that the certificate covers). Used for the https sandbox origin; empty falls back to the ALB DNS name, which no certificate covers."
  type        = string
  default     = ""
}

variable "alb_enable_http2" {
  description = "ALB HTTP/2. Set false behind corporate SSL-inspection proxies that break h2 framing (static chunks fail with ERR_HTTP2_PROTOCOL_ERROR); the ALB then serves HTTP/1.1."
  type        = bool
  default     = true
}

variable "enable_agent_registry" {
  description = "Create the AgentCore Agent Registry. Set false where an org SCP blocks the bedrock-agentcore registry actions; AGENT_REGISTRY_ID is then empty and auto-registration is off."
  type        = bool
  default     = true
}

variable "bucket_suffix" {
  description = "Optional suffix for S3 bucket global uniqueness, passed to the s3 modules. Empty keeps the bare <project>-<purpose>-<region> names; set e.g. -<account_id> for a stack whose bare names collide."
  type        = string
  default     = ""
}

variable "agent_runtime_discovery_regions" {
  description = "Comma-separated extra AWS regions whose AgentCore runtimes are also offered when registering an agent (e.g. \"ap-northeast-2\"). Empty = this region only. Invocation always targets the region in each runtime ARN."
  type        = string
  default     = ""
}

variable "registry_custom_metadata_schema" {
  description = "Custom metadata schema for registry records: record type (DEFAULT, MCP, AGENT, SKILL, CUSTOM, GATEWAY) => JSON Schema string. Empty uses the module default (owner, team, tier enum; all optional, owner filled by the server). AWS only lets a schema grow, so never remove or retype a saved field."
  type        = map(string)
  default     = {}
}

variable "registry_kms_key_arn" {
  description = "Customer managed KMS key for the registry. Creation-time only: set it before the first apply; an existing registry keeps its key."
  type        = string
  default     = ""
}

variable "registry_tool_on_gateway" {
  description = "Attach the registry's MCP endpoint to the platform gateway as the \"registry\" target, so agents and harnesses can search the catalog at run time. Every agent session's tools/list then handshakes with that rate-limited endpoint: at 300 concurrent new chats it answered 429 to a third of them (2026-10-18; the runtime keeps the other targets' tools). With enable_gateway_policy the platform roles are forbidden these tools anyway, so turn this off unless teams use them."
  type        = bool
  default     = true
}

variable "registry_python_bin" {
  description = "Python interpreter for the local-exec helper scripts in the agent_registry and mcp_gateway modules (needs botocore >= 1.43: agent-registry-control, Gateway connector targets). Defaults to system python3; override with a venv python where that is too old."
  type        = string
  default     = "python3"
}

# ── Microsoft Entra ID login (optional second identity provider) ─────────────
# Leave `oidc_issuer_url` empty and the login screen offers only the Cognito
# password form. Fill these from the Entra app registration (an SPA platform
# with https://<public_host>/auth/callback as redirect URI, and the `groups`
# claim added to the ID token) and both logins appear side by side.

variable "oidc_issuer_url" {
  description = "Entra OIDC issuer. Must be the v2.0 endpoint: https://login.microsoftonline.com/<tenant-id>/v2.0. Empty = no Entra login."
  type        = string
  default     = ""
}

variable "oidc_client_id" {
  description = "Entra Application (client) ID used for the browser PKCE login."
  type        = string
  default     = ""
}

variable "oidc_audience" {
  description = "Expected `aud` of the id_token. Defaults to oidc_client_id, which is what Entra puts there."
  type        = string
  default     = ""
}

variable "oidc_redirect_uris" {
  description = "Callback URLs registered on the Entra app, e.g. [\"https://agents.example.com/auth/callback\", \"http://localhost:3000/auth/callback\"]. Empty derives https://<public_host>/auth/callback. The server hands each browser the one matching its Origin."
  type        = list(string)
  default     = []
}

variable "oidc_provider_label" {
  description = "Button text on the login screen."
  type        = string
  default     = "Microsoft 계정 (Entra ID)"
}

variable "oidc_required_group" {
  description = "Only members of this Entra group (display name or object id, as the groups claim emits it) may sign in; others get 403. Empty admits the whole tenant."
  type        = string
  default     = ""
}

variable "oidc_admin_groups" {
  description = "Entra groups whose members get the admin role (the Cognito equivalent is the `admin` group)."
  type        = list(string)
  default     = []
}

variable "oidc_admin_emails" {
  description = "Admin mailboxes matched against the signed email claim only when email_verified is true. Use oidc_admin_groups for issuers without that claim."
  type        = list(string)
  default     = []
}

# ────── Hibernation and destruction safeguards ─────────────────────────────

variable "hibernate" {
  description = "Delete NAT gateway and EIP, removing private-subnet egress. Must be paired with desired_count=0 or tasks lose egress."
  type        = bool
  default     = false
}

variable "allow_destroy" {
  description = "Disable DynamoDB deletion protection (and let the app-hosting bundles bucket be emptied) before running destroy. Apply this first: `terraform apply -var allow_destroy=true`, then `terraform destroy`."
  type        = bool
  default     = false
}

variable "enable_gateway_policy" {
  type        = bool
  description = "Create an AgentCore policy engine and attach it to the Lambda tools gateway. Terraform writes the platform permit; the Organization page writes each team's policies at runtime. On by default: without it a team's tool list is a UI setting the gateway does not enforce. A stack that had it off gets the engine on its next apply — list any extra gateway caller in extra_platform_role_names first, or start with policy_mode = \"LOG_ONLY\"."
  default     = true
}

variable "policy_mode" {
  type        = string
  description = "Gateway policy mode when enable_gateway_policy: ENFORCE (deny) by default, or LOG_ONLY (observe, record decisions only). Start a stack in LOG_ONLY only to watch which calls would be denied before enforcing."
  default     = "ENFORCE"
}

variable "identity_gate_mode" {
  type        = string
  description = "Verify the caller's turn pass on gateway tool calls. enforce refuses invalid passes. Explicitly select log_only to observe decisions, or off to disable the gate."
  default     = "enforce"

  validation {
    condition     = contains(["off", "log_only", "enforce"], var.identity_gate_mode)
    error_message = "identity_gate_mode must be off, log_only or enforce."
  }
}

variable "identity_gate_service_role_names" {
  type        = list(string)
  description = "Names of IAM roles that may call a gateway with no person behind the call (a scheduled job, for example). Recorded as `service`. Empty: every call needs a person."
  default     = []
}

variable "identity_gate_log_retention_days" {
  type        = number
  description = "Days the identity gate keeps its per-call record (who, which tool, allowed or not)."
  default     = 90
}

variable "identity_gate_platform_gateway_ids" {
  type        = list(string)
  description = "Gateways every agent may reach besides the Lambda tool gateway: the built-in tools gateway (infra/builtin_tools_gateway/deploy.py prints its id). Without it, a runtime whose MCP_GATEWAY_URL is that gateway has every tool call recorded as gateway_not_allowed, and refused under enforce."
  default     = []
}

variable "identity_gate_runtime_role_name" {
  type        = string
  description = "Name of the IAM role the runtime agents run as, which a runtime turn's tool calls must arrive under. Empty = <project>-agent-runtime (modules/agent_runtime_role). Set it when the runtimes were deployed with another role, e.g. the toolkit's AmazonBedrockAgentCoreSDKRuntime-*."
  default     = ""
}

variable "team_shared_actions" {
  type        = list(string)
  description = "Fully-qualified Cedar actions (<target>___<tool>) every team role may call on the MCP gateway beyond its own tools; the server adds them to each team's policies (TEAM_SHARED_ACTIONS). Empty = the web-search connector's tool (<project>-web-search___WebSearch) when web_search_backend = agentcore, else none. Every entry must exist on the gateway: an unknown action fails the policy."
  default     = []
}

variable "extra_platform_role_names" {
  type        = list(string)
  description = "Additional IAM role names allowed to call every gateway tool under the policy engine, e.g. a hand-deployed runtime that runs as the toolkit's AmazonBedrockAgentCoreSDKRuntime-* role instead of <project>-agent-runtime. Under ENFORCE a caller without a permit sees no tools."
  default     = []
}

variable "tool_grant_max_days" {
  type        = number
  description = "Longest a personal grant of a write or team-only tool may last, in days (TOOL_GRANT_MAX_DAYS on the server)."
  default     = 90
  validation {
    condition     = var.tool_grant_max_days >= 1
    error_message = "tool_grant_max_days must be at least 1."
  }
}

variable "demo_tools" {
  type        = bool
  description = "Workshop mock tools (approve_expense, lookup_salary, create_ticket) on the Lambda tools target. They return canned results; leave off outside the workshop."
  default     = false
}

variable "demo_expense_teams" {
  type        = list(string)
  description = "With demo_tools: team names whose harness role (`<project>-harness-<team>`, made by the Organization page) may call approve_expense below the amount cap. Empty = no cap policy. After a fresh install with demo_tools on, an admin marks approve_expense and lookup_salary team-only on the Organization page (조직 → 도구); until then those two mock tools are open to platform agents."
  default     = []
}

variable "harness_guardrail" {
  description = "Attach the stack's Bedrock Guardrail to every harness (composed agent) model call, as the agent runtime already does. Terraform grants bedrock:ApplyGuardrail to the platform harness role and the team-role boundary in the same apply, and the server rewrites each team role's policy when it starts, so no team has to be re-saved. Set false to run harnesses without a guardrail."
  type        = bool
  default     = true
}

variable "registry_allow_self_approval" {
  description = "Let the person who registered a registry record also approve it. The default (false) requires a second admin. Set true only on a deployment with a single curator."
  type        = bool
  default     = false
}

variable "guardrail_tier" {
  description = "Bedrock Guardrail safeguard tier. STANDARD evaluates Korean (CLASSIC: English, French, Spanish only) and is routed within the region's geography (us/eu/apac guardrail profile)."
  type        = string
  default     = "STANDARD"
}

# Sensitive information and denied topics on the stack's guardrail. All empty by
# default: these are the organisation's rules, and nothing here was calibrated.
# The guardrail is shared by the agent runtime and every harness, so a policy
# set here applies to both.
variable "guardrail_pii_block" {
  description = "PII entity types that block a turn when they appear in the question or the answer, e.g. [\"CREDIT_DEBIT_CARD_NUMBER\", \"AWS_SECRET_KEY\"]. The only setting that keeps a value from reaching the model."
  type        = list(string)
  default     = []
}

variable "guardrail_pii_mask" {
  description = "PII entity types masked in the answer, e.g. [\"EMAIL\", \"PHONE\"] (shown as {EMAIL}). Answers only: the model still receives the original. Harness agents only: the runtime agent runs the guardrail asynchronously, where Bedrock does not mask. NAME masks every person name, the assistant's own included."
  type        = list(string)
  default     = []
}

variable "guardrail_pii_patterns" {
  description = "Custom patterns that block a turn, name = regular expression. For identifiers with no built-in type, e.g. { \"kr-rrn\" = \"\\\\d{6}-[1-4]\\\\d{6}\" } for a resident registration number."
  type        = map(string)
  default     = {}
}

variable "guardrail_grounding_threshold" {
  description = "Check answers that used a knowledge base against the text they retrieved: a grounding score below this (0.01 to 0.99) puts a caution under the answer. 0 (default) turns the check off; 0.7 is a reasonable start. The answer is not blocked. Each check is billed as a guardrail call."
  type        = number
  default     = 0
}

variable "guardrail_denied_topics" {
  description = "Subjects the assistants refuse, name = definition, e.g. { \"Investment advice\" = \"특정 종목의 매수나 매도를 권하는 조언\" }. The name is ASCII (letters, digits, spaces, -_!?.); the definition may be Korean and is judged on the STANDARD tier."
  type        = map(string)
  default     = {}
}


# ── App hosting ──────────────────────────────────────────────────────────────
# Static web bundles people upload, each served on its own host under a domain
# of yours, behind the platform's sign-in. With the domain's Route 53 zone in
# this account, two values are enough: app_hosting_domain and
# app_hosting_zone_id (the certificate and the wildcard record are made for
# you; the platform's address comes from public_host). Without the zone, bring
# the certificate and create the DNS record yourself. See infra/README.md.

variable "enable_app_hosting" {
  description = "Host uploaded static web bundles behind the platform's sign-in. Needs app_hosting_domain and either app_hosting_zone_id or app_hosting_certificate_arn; the platform must be on https. Off leaves the plan unchanged."
  type        = bool
  default     = false
}

variable "app_hosting_domain" {
  description = "Apps are served at <app>.<this domain>, e.g. apps.example.com. Use a domain that hosts nothing else: every app can set cookies for it."
  type        = string
  default     = ""

  validation {
    condition     = var.app_hosting_domain == "" || can(regex("^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$", var.app_hosting_domain))
    error_message = "app_hosting_domain must be a lowercase host name such as apps.example.com (no scheme, no wildcard)."
  }
}

variable "app_hosting_certificate_arn" {
  description = "ACM certificate covering *.<app_hosting_domain>, in us-east-1 (CloudFront takes no other region). Empty = issue one through app_hosting_zone_id."
  type        = string
  default     = ""

  validation {
    condition     = var.app_hosting_certificate_arn == "" || can(regex("^arn:aws[a-z-]*:acm:us-east-1:", var.app_hosting_certificate_arn))
    error_message = "app_hosting_certificate_arn must be an ACM certificate in us-east-1."
  }
}

variable "app_hosting_platform_url" {
  description = "Where people reach this platform, e.g. https://platform.example.com. An app sends the browser there to be let in. Empty = https://<public_host>."
  type        = string
  default     = ""

  validation {
    condition     = var.app_hosting_platform_url == "" || can(regex("^https://[^/]+/?$", var.app_hosting_platform_url))
    error_message = "app_hosting_platform_url must be https://<host> with no path."
  }
}

variable "app_hosting_zone_id" {
  description = "Route 53 hosted zone holding app_hosting_domain. Set: the wildcard record and (without app_hosting_certificate_arn) the certificate are created there. Empty = bring a certificate and point *.<domain> at the app_hosting_distribution_domain output yourself."
  type        = string
  default     = ""
}

variable "app_hosting_session_seconds" {
  description = "How long a pass to an app lasts (60-3600) before the browser quietly fetches a new one. Also the longest an already-open app stays open if revoking passes fails."
  type        = number
  default     = 900

  validation {
    condition     = var.app_hosting_session_seconds >= 60 && var.app_hosting_session_seconds <= 3600
    error_message = "app_hosting_session_seconds must be between 60 and 3600."
  }
}

variable "app_hosting_max_apps" {
  description = "Most hosted apps the platform will hold at once."
  type        = number
  default     = 20

  validation {
    condition     = var.app_hosting_max_apps >= 1
    error_message = "app_hosting_max_apps must be at least 1."
  }
}

variable "app_hosting_max_apps_per_user" {
  description = "Most hosted apps one person may own."
  type        = number
  default     = 3

  validation {
    condition     = var.app_hosting_max_apps_per_user >= 1
    error_message = "app_hosting_max_apps_per_user must be at least 1."
  }
}

variable "app_hosting_signing_key_generation" {
  description = "Raise by one to rotate the key that signs app passes. Everyone is sent through the platform once."
  type        = number
  default     = 1
}

variable "app_hosting_self_approval" {
  description = "Let the person who uploaded an app also approve it. false (default) means a second person must approve."
  type        = bool
  default     = false
}

variable "enable_waf" {
  description = "Put an AWS WAF web ACL on the ALB: a per-IP rate limit, Amazon's IP reputation list and the known-bad-inputs rule group. On by default; a web ACL is billed monthly and per request, so a demo that does not need it sets false."
  type        = bool
  default     = true
}

variable "waf_rate_limit" {
  description = "With enable_waf: requests one IP address may send in five minutes before WAF blocks it. An office behind one NAT address shares this budget, so size it for the whole office."
  type        = number
  default     = 2000
}

# ── App builder ──────────────────────────────────────────────────────────────
# An agent that writes web apps in the chat (docs/app-builder.md). Two applies:
# the first makes the image repository, then push the image, then an
# administrator creates the agent on the Apps page.

variable "enable_app_builder" {
  description = "Offer the app builder agent. Needs enable_app_hosting: that is where what it builds is published. Off leaves the plan unchanged."
  type        = bool
  default     = false
}

variable "app_builder_image_tag" {
  description = "Tag of the image in <project>/app-builder. Tags there are immutable: push a new one and change this to update."
  type        = string
  default     = "v1"
}

variable "app_builder_subnet_ids" {
  description = "Run builder sessions in these subnets instead of AgentCore's own network, e.g. behind a Network Firewall that lists what they may reach. Inside a VPC they can also reach whatever the security groups allow there. Set together with app_builder_security_group_ids."
  type        = list(string)
  default     = []
}

variable "app_builder_security_group_ids" {
  description = "Security groups for app_builder_subnet_ids."
  type        = list(string)
  default     = []
}
