variable "project" {
  type = string
}

variable "region" {
  description = "Stack region: the buckets and the signing-key secret live here."
  type        = string
}

variable "bucket_suffix" {
  description = "Optional suffix appended to bucket names for global uniqueness (e.g. -<account_id>). Empty keeps the bare <project>-<purpose>-<region> name."
  type        = string
  default     = ""
}

variable "domain" {
  description = "Apps are served at <app>.<domain> (and <app>--preview.<domain>). A domain of your own, used for nothing else."
  type        = string

  validation {
    condition     = var.domain != ""
    error_message = "app_hosting_domain is required when enable_app_hosting = true."
  }
}

variable "certificate_arn" {
  description = "ACM certificate in us-east-1 covering *.<domain>. Empty = issue one here and validate it through `zone_id` (which must then be set)."
  type        = string
  default     = ""
}

variable "platform_url" {
  description = "Where people reach the platform (https://...). The sign-in round trip goes there, and /__gate/enter is forwarded to it."
  type        = string

  validation {
    condition     = can(regex("^https://[^/]+/?$", var.platform_url))
    error_message = "App hosting needs the platform's https address: set public_host (with certificate_arn), or app_hosting_platform_url."
  }
}

variable "zone_id" {
  description = "Route 53 hosted zone that holds <domain>. Set: the wildcard record is created here, and so is the certificate when certificate_arn is empty. Empty = bring both yourself."
  type        = string
  default     = ""
}

variable "price_class" {
  type    = string
  default = "PriceClass_200"
}

variable "content_security_policy" {
  description = "Must equal CSP in server/services/app_bundle_service.py."
  type        = string
  default     = "default-src 'self' 'unsafe-inline' data: blob:; connect-src 'self'; worker-src 'none'; form-action 'self'; base-uri 'self'; object-src 'none'"
}

variable "allow_destroy" {
  description = "Let `terraform destroy` empty and remove the bundles bucket."
  type        = bool
  default     = false
}

variable "python_bin" {
  description = "Python with boto3, on the machine running Terraform. Runs scripts/signing_key.py (which also needs the `openssl` command)."
  type        = string
  default     = "python3"
}

variable "signing_key_generation" {
  description = "Raise by one to rotate the cookie-signing key."
  type        = number
  default     = 1
}
