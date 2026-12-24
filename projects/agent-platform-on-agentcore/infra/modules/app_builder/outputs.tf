output "role_arn" {
  value = aws_iam_role.this.arn
}

output "harness_name" {
  value = local.harness_name
}

output "repository_url" {
  value = aws_ecr_repository.this.repository_url
}

output "image_uri" {
  value = "${aws_ecr_repository.this.repository_url}:${var.image_tag}"
}
