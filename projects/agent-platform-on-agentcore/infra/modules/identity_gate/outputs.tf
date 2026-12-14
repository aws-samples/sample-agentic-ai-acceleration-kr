output "table_name" {
  value = aws_dynamodb_table.passes.name
}

output "table_arn" {
  value = aws_dynamodb_table.passes.arn
}

output "lambda_arn" {
  description = "The REQUEST interceptor every gateway of the platform attaches."
  value       = aws_lambda_function.gate.arn
}

output "lambda_name" {
  value = aws_lambda_function.gate.function_name
}

output "log_group_name" {
  description = "One JSON line per tool call: the person, the tool and the decision."
  value       = aws_cloudwatch_log_group.gate.name
}
