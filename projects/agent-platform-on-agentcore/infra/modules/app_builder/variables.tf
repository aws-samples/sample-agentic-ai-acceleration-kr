variable "project" {
  type = string
}

variable "region" {
  type = string
}

variable "image_tag" {
  description = "Tag of the builder image in this module's repository."
  type        = string
}

variable "guardrail_arn" {
  description = "Bedrock Guardrail the server attaches to harness model calls. Empty = none."
  type        = string
  default     = ""
}

variable "model_ids" {
  description = "Models the builder may run on: the deployment's default and the ones a thread may pick."
  type        = list(string)
}

variable "cost_profiles" {
  description = "The server routes agents through application inference profiles (enable_model_cost_aip)."
  type        = bool
  default     = false
}
