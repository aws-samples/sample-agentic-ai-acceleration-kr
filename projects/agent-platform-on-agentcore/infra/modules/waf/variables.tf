variable "project" {
  type = string
}

variable "alb_arn" {
  description = "The load balancer the web ACL is attached to."
  type        = string
}

variable "rate_limit" {
  description = "Requests one IP address may send in five minutes before it is blocked."
  type        = number
}
