output "execution_role_arn" {
  value = aws_iam_role.execution.arn
}

output "task_role_arn" {
  value = aws_iam_role.task.arn
}

output "web_task_role_arn" {
  description = "Task role for the web container. Has no policies; see the iam module's web_task role."
  value       = aws_iam_role.web_task.arn
}
