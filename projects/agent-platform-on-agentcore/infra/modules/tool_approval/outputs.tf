output "table_name" {
  value = aws_dynamodb_table.approvals.name
}

output "table_arn" {
  value = aws_dynamodb_table.approvals.arn
}

output "lambda_arn" {
  description = "The before_tool_call hook target the server attaches to a harness with confirm patterns."
  value       = aws_lambda_function.hook.arn
}
