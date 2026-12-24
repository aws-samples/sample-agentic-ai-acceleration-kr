variable "project" {
  type = string
}

variable "region" {
  type = string
}

variable "dynamodb_table_arn" {
  type = string
}

variable "skills_bucket_arn" {
  type = string
}

variable "artifacts_table_arn" {
  type = string
}

variable "artifacts_bucket_arn" {
  type = string
}

variable "app_builder_role_arn" {
  type        = string
  description = "Role of the app builder's harness, which the ECS task passes too. Empty = no app builder."
  default     = ""
}

variable "harness_execution_role_arn" {
  type        = string
  description = "Role the ECS task may pass to AgentCore when creating a harness."
}

variable "knowledge_bucket_arn" {
  type = string
}

variable "knowledge_table_arn" {
  type = string
}

variable "kb_service_role_arn" {
  type        = string
  description = "Role the ECS task may pass to Bedrock when creating a knowledge base."
}

variable "kb_gateway_role_arn" {
  type        = string
  description = "Role the ECS task may pass to AgentCore when creating a KB gateway."
}

variable "browser_screenshot_bucket_arn" {
  type        = string
  default     = ""
  description = "The built-in-tools gateway's screenshot bucket, created outside Terraform by infra/builtin_tools_gateway/deploy.py. Read-only, so the chat can re-fetch a screenshot after the Lambda's presigned URL expires. Empty skips the statement, which leaves the route reporting 503."
}

variable "knowledge_source_bucket_arn" {
  type        = string
  default     = ""
  description = "The platform's kb-source bucket, where managed S3 knowledge bases keep per-user folders. The server writes site uploads here; external source buckets deliberately get no grant. Empty skips the statement."
}

variable "usage_table_arn" {
  description = "Usage rollup table ARN"
  type        = string
}

variable "prefs_table_arn" {
  description = "Per-user preferences table ARN"
  type        = string
}

variable "users_table_arn" {
  description = "OIDC sign-in records table ARN (UpdateItem on login, Scan for the Insights directory)"
  type        = string
}

variable "user_pool_arn" {
  description = "Cognito user pool ARN. Grants the server ListUsers on it so the admin Insights views can show a sub as an email; empty grants nothing."
  type        = string
  default     = ""
}

variable "registry_sync_role_arn" {
  description = "Role AWS Agent Registry assumes to SigV4-sign record synchronisation fetches (module agent_registry's sync role). Grants the server iam:PassRole on it so a record can be registered with an IAM-authenticated source; empty grants nothing."
  type        = string
  default     = ""
}

variable "runs_table_arn" {
  description = "Chat run leases table ARN (server/services/run_leases.py)."
  type        = string
}

variable "teams_table_arn" {
  description = "Teams/audit table ARN (Organization page). Required: an empty string inside a `resources` list is an invalid ARN."
  type        = string
}

variable "team_role_boundary_arn" {
  description = "Managed policy the server must attach as the permissions boundary of every team role it creates. Empty grants no IAM write."
  type        = string
  default     = ""
}

variable "policy_engine_arn" {
  description = "AgentCore policy engine the server writes per-team Cedar policies to. Empty grants nothing (teams are created without gateway policies)."
  type        = string
  default     = ""
}

variable "create_org_policy" {
  description = "Create the Organization-page managed policy (team role creation, pool user/group writes, Cedar policies). A plain bool so `count` is known at plan time on a fresh state; the three ARN inputs only decide which statements the document carries."
  type        = bool
  default     = true
}

variable "gateway_arn" {
  description = "Platform MCP gateway ARN the per-team Cedar policies name as their resource. Needed with policy_engine_arn: creating a gateway-scoped policy also authorises bedrock-agentcore:ManageResourceScopedPolicy on the gateway. Empty skips the statement."
  type        = string
  default     = ""
}

variable "enable_app_hosting" {
  description = "Grant the server the app-hosting permissions. A plain bool so the managed policy's count is known at plan time; off creates nothing."
  type        = bool
  default     = false
}

variable "app_hosting_bucket_arn" {
  description = "Bundles bucket (modules/app_hosting): the validated zips."
  type        = string
  default     = ""
}

variable "app_hosting_site_bucket_arn" {
  description = "Site bucket (modules/app_hosting): unpacked content CloudFront serves."
  type        = string
  default     = ""
}

variable "app_hosting_table_arn" {
  description = "App hosting table (modules/dynamodb apps table)."
  type        = string
  default     = ""
}

variable "app_hosting_kvs_arn" {
  description = "CloudFront KeyValueStore mapping app hosts to content (modules/app_hosting)."
  type        = string
  default     = ""
}

variable "app_hosting_signing_secret_arn" {
  description = "Private key that signs the cookies (modules/app_hosting). The server reads its value and nothing else."
  type        = string
  default     = ""
}

variable "grounding_guardrail_arn" {
  description = "The grounding-check guardrail the server calls with ApplyGuardrail after a knowledge-base turn. Empty skips the statement."
  type        = string
  default     = ""
}

variable "tool_approvals_table_arn" {
  description = "Tool confirmation table ARN (modules/tool_approval): the server writes a harness's confirm patterns and the caller's decisions there."
  type        = string
}

variable "turn_passes_table_arn" {
  description = "Turn pass table ARN (modules/identity_gate): the server writes who is in the chat for each running turn, and removes it when the turn ends. Empty = the identity gate is off."
  type        = string
  default     = ""
}

variable "attach_turn_passes" {
  description = "Whether turn_passes_table_arn is set. Separate from the ARN because a new table's ARN is unknown until apply."
  type        = bool
  default     = false
}

variable "protect_platform_gateways" {
  description = "Deny the server UpdateGateway/DeleteGateway on gateway_arn and protected_gateway_ids. A plain bool so `count` is known at plan time; needs gateway_arn."
  type        = bool
  default     = false
}

variable "protected_gateway_ids" {
  description = "Ids of further gateways the server must never update or delete (the built-in tools gateways, deployed outside Terraform)."
  type        = list(string)
  default     = []
}
