variable "project" {
  description = "Project prefix for resource names."
  type        = string
}

variable "mode" {
  description = "log_only: every call is judged and logged but goes on. enforce: a call without a valid pass is refused."
  type        = string
  default     = "log_only"

  validation {
    condition     = contains(["log_only", "enforce"], var.mode)
    error_message = "mode must be log_only or enforce."
  }
}

variable "service_role_names" {
  description = "Names of IAM roles that may call a gateway without a person (no pass). Logged as `service`."
  type        = list(string)
  default     = []
}

variable "log_retention_days" {
  description = "How long the per-call record (who, which tool, allowed or not) is kept."
  type        = number
  default     = 90
}
