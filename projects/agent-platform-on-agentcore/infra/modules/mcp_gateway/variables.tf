variable "project" {
  type        = string
  description = "Project name prefix."
}

variable "region" {
  type        = string
  description = "AWS region hosting the gateway."
}

variable "web_search_backend" {
  type        = string
  description = "Web search on the gateway: agentcore (native AgentCore Web Search connector, no API key) or none."
  default     = "agentcore"

  validation {
    condition     = contains(["agentcore", "none"], var.web_search_backend)
    error_message = "web_search_backend must be one of: agentcore, none."
  }
}

variable "web_search_connector_version" {
  type        = string
  description = "Semantic version to pin the native web-search connector target to (e.g. 1.2.0, which adds request-level domain and published-date filters). Empty lets the gateway pick the connector's default version. Only used when web_search_backend = agentcore. Requires botocore >= 1.43.78 wherever terraform apply runs."
  default     = "1.2.0"
}

variable "runtime_mcp_servers" {
  type        = map(string)
  description = "MCP servers hosted on AgentCore Runtime to attach as gateway targets: target name => runtime ARN (e.g. { \"my-server\" = \"arn:aws:bedrock-agentcore:...:runtime/my_server-...\" }). Each becomes an mcpServer target signed with the gateway role. Empty attaches none."
  default     = {}
}

variable "registry_mcp_endpoint" {
  type        = string
  description = "AWS Agent Registry MCP endpoint (module agent_registry's mcp_endpoint) to attach as an mcpServer target named \"registry\", so every agent and harness on this gateway can search the catalog at run time (search/list/batch-get tools). Empty attaches nothing."
  default     = ""
}

variable "registry_arn" {
  type        = string
  description = "ARN of that registry; scopes the gateway role's InvokeRegistryMcp/Search/List/Get grants. Required when registry_mcp_endpoint is set."
  default     = ""
}

variable "attach_registry" {
  type        = bool
  description = "Create the \"registry\" target. Separate from registry_mcp_endpoint because that value comes from a data source that is unknown while the registry module is being (re)applied, and count cannot depend on an unknown."
  default     = false
}

variable "attach_policy_engine" {
  type        = bool
  description = "Whether policy_engine_arn is set. Separate from the ARN because a new engine's ARN is unknown until apply, and count cannot depend on an unknown (the first apply with enable_gateway_policy failed with \"Invalid count argument\")."
  default     = false
}

variable "policy_engine_arn" {
  type        = string
  description = "AgentCore policy engine to evaluate every tools/call on this gateway. Empty = no policy engine (every call allowed, as before)."
  default     = ""
}

variable "attach_interceptor" {
  type        = bool
  description = "Whether interceptor_lambda_arn is set. Separate from the ARN for the same reason as attach_policy_engine: a new function's ARN is unknown until apply."
  default     = false
}

variable "interceptor_lambda_arn" {
  type        = string
  description = "Lambda to run as this gateway's REQUEST interceptor on every inbound MCP request, with the request headers passed (the identity gate, modules/identity_gate). A gateway takes one. Empty = none."
  default     = ""
}

variable "policy_mode" {
  type        = string
  description = "LOG_ONLY records the decision every call would get; ENFORCE applies it. Ignored when policy_engine_arn is empty. Defaults to ENFORCE to match the standalone stack."
  default     = "ENFORCE"

  validation {
    condition     = contains(["LOG_ONLY", "ENFORCE"], var.policy_mode)
    error_message = "policy_mode must be LOG_ONLY or ENFORCE."
  }
}

variable "demo_tools" {
  type        = bool
  description = "Keep the workshop mock tools (approve_expense, lookup_salary) on the Lambda target. They return canned results, so they are dropped by default."
  default     = false
}

variable "runtime_mcp_listing_mode" {
  description = "tools/list handling for runtime_mcp_servers targets. DEFAULT serves the schema synchronised at creation (re-read with `scripts/gateway_target.py sync` after redeploying the server with new tools); DYNAMIC asks the server on every tools/list, which puts its microVM cold start into every agent session's tool load."
  type        = string
  default     = "DEFAULT"

  validation {
    condition     = contains(["DEFAULT", "DYNAMIC"], var.runtime_mcp_listing_mode)
    error_message = "runtime_mcp_listing_mode must be DEFAULT or DYNAMIC."
  }
}

variable "python_bin" {
  description = "Python interpreter for this module's local-exec helper scripts. Needs a boto3 new enough for the AgentCore APIs it calls (botocore >= 1.43); point at a venv python where the host's system python3 is older."
  type        = string
  default     = "python3"
}
