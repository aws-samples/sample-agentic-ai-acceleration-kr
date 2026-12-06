output "bucket_name" {
  value = aws_s3_bucket.bundles.id
}

output "bucket_arn" {
  value = aws_s3_bucket.bundles.arn
}

output "site_bucket_name" {
  description = "Set as APP_HOSTING_SITE_BUCKET."
  value       = aws_s3_bucket.site.id
}

output "site_bucket_arn" {
  value = aws_s3_bucket.site.arn
}

output "kvs_arn" {
  description = "Set as APP_HOSTING_KVS_ARN."
  value       = aws_cloudfront_key_value_store.pointers.arn
}

output "key_pair_id" {
  description = "Set as APP_HOSTING_KEY_PAIR_ID."
  value       = aws_cloudfront_public_key.signing.id
}

output "signing_secret_arn" {
  description = "Set as APP_HOSTING_SIGNING_SECRET_ARN. The server reads the key from this ARN."
  value       = aws_secretsmanager_secret.signing.arn
}

output "distribution_id" {
  value = aws_cloudfront_distribution.apps.id
}

output "distribution_domain" {
  description = "Point *.<domain> at this (CNAME, or an alias record)."
  value       = aws_cloudfront_distribution.apps.domain_name
}
