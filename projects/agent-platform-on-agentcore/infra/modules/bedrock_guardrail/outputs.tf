output "guardrail_id" {
  description = "Set this as GUARDRAIL_ID for the agent runtime."
  value       = aws_bedrock_guardrail.this.guardrail_id
}

output "guardrail_arn" {
  value = aws_bedrock_guardrail.this.guardrail_arn
}

output "guardrail_version" {
  description = "Set this as GUARDRAIL_VERSION; DRAFT tracks the latest edits."
  value       = aws_bedrock_guardrail.this.version
}

output "grounding_guardrail_arn" {
  description = "The grounding-check guardrail, or empty when grounding_threshold is 0."
  value       = try(aws_bedrock_guardrail.grounding[0].guardrail_arn, "")
}

output "grounding_guardrail_version" {
  value = try(aws_bedrock_guardrail.grounding[0].version, "")
}
