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
