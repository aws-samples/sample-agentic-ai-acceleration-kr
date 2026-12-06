# App hosting: the AWS pieces that serve uploaded static web bundles behind the
# platform's sign-in.
#
#   browser ──► CloudFront  *.<domain>  ──► site bucket (OAC, private)
#                  │  only requests carrying cookies signed with this
#                  │  deployment's key are served
#                  └─ /__gate/enter ──► the platform server, which exchanges a
#                                       ticket for those cookies
#
# One distribution answers every app. An edge function turns the host's first
# label into a content prefix by looking it up in a KeyValueStore the server
# writes. Who may get cookies is decided by the server from its own records, so
# nothing here names a person or a group.
#
# The DynamoDB table (<project>-apps) lives in modules/dynamodb with the others.
# The task-role grants live in modules/iam. This module holds the rest.

terraform {
  required_providers {
    aws = {
      source = "hashicorp/aws"
      # CloudFront takes certificates from us-east-1 only, wherever the stack is.
      configuration_aliases = [aws.us_east_1]
    }
  }
}

data "aws_caller_identity" "current" {}

locals {
  account_id    = data.aws_caller_identity.current.account_id
  platform_host = trimsuffix(replace(var.platform_url, "https://", ""), "/")
  wildcard      = "*.${var.domain}"
  issue_cert    = var.certificate_arn == ""
  certificate   = local.issue_cert ? aws_acm_certificate_validation.wildcard[0].certificate_arn : var.certificate_arn
}

# ── certificate ──────────────────────────────────────────────────────────────
# Issued here unless one is handed in. Validation is by DNS, so it needs the
# zone: with neither a certificate nor a zone there is nothing to serve TLS with.
resource "aws_acm_certificate" "wildcard" {
  count             = local.issue_cert ? 1 : 0
  provider          = aws.us_east_1
  domain_name       = local.wildcard
  validation_method = "DNS"

  lifecycle {
    create_before_destroy = true

    precondition {
      condition     = var.zone_id != ""
      error_message = "Set app_hosting_zone_id (the certificate is issued and validated there), or bring a certificate with app_hosting_certificate_arn."
    }
  }
}

resource "aws_route53_record" "certificate" {
  for_each = local.issue_cert ? {
    for option in aws_acm_certificate.wildcard[0].domain_validation_options : option.domain_name => option
  } : {}

  zone_id         = var.zone_id
  name            = each.value.resource_record_name
  type            = each.value.resource_record_type
  records         = [each.value.resource_record_value]
  ttl             = 60
  allow_overwrite = true
}

resource "aws_acm_certificate_validation" "wildcard" {
  count                   = local.issue_cert ? 1 : 0
  provider                = aws.us_east_1
  certificate_arn         = aws_acm_certificate.wildcard[0].arn
  validation_record_fqdns = [for record in aws_route53_record.certificate : record.fqdn]
}

# ── bundles ──────────────────────────────────────────────────────────────────
# Uploaded bundles (zip) are the store of record: the site bucket below only holds
# what was unpacked from them. A bundle that is deleted is copied under deleted/ first, and that
# prefix expires after 90 days so an investigation still has it.
#
# Created by Terraform, never adopted: if another account already owns this name,
# CreateBucket fails instead of writing bundles into someone else's bucket.

resource "aws_s3_bucket" "bundles" {
  bucket = "${var.project}-app-bundles-${var.region}${var.bucket_suffix}"
  # Bundles are the record of what was published. Destroying them takes the same
  # deliberate step as the tables: `terraform apply -var allow_destroy=true` first.
  force_destroy = var.allow_destroy
}

resource "aws_s3_bucket_public_access_block" "bundles" {
  bucket                  = aws_s3_bucket.bundles.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_server_side_encryption_configuration" "bundles" {
  bucket = aws_s3_bucket.bundles.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_versioning" "bundles" {
  bucket = aws_s3_bucket.bundles.id

  versioning_configuration {
    status = "Enabled"
  }
}

# Replacing a bundle writes a new object version; the old one is kept for 90 days
# (noncurrent) so a rollback to the previous version stays possible.
resource "aws_s3_bucket_lifecycle_configuration" "bundles" {
  bucket     = aws_s3_bucket.bundles.id
  depends_on = [aws_s3_bucket_versioning.bundles]

  rule {
    id     = "expire-deleted"
    status = "Enabled"

    filter {
      prefix = "deleted/"
    }

    expiration {
      days = 90
    }
  }

  rule {
    id     = "expire-noncurrent-versions"
    status = "Enabled"

    filter {}

    noncurrent_version_expiration {
      noncurrent_days = 90
    }
  }
}

data "aws_iam_policy_document" "bundles_tls" {
  statement {
    sid     = "DenyInsecureTransport"
    effect  = "Deny"
    actions = ["s3:*"]

    principals {
      type        = "AWS"
      identifiers = ["*"]
    }

    resources = [
      aws_s3_bucket.bundles.arn,
      "${aws_s3_bucket.bundles.arn}/*",
    ]

    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }
}

resource "aws_s3_bucket_policy" "bundles" {
  bucket = aws_s3_bucket.bundles.id
  policy = data.aws_iam_policy_document.bundles_tls.json

  # The public-access block must exist first, or the policy write can race it.
  depends_on = [aws_s3_bucket_public_access_block.bundles]
}

# ── site bucket ──────────────────────────────────────────────────────────────
# Unpacked content, one immutable prefix per version (sites/<app>/<env>/v<n>-<sha>/).
# Everything in it can be rebuilt from the bundles bucket, so it is destroyed with
# the stack. Read by this distribution only.

resource "aws_s3_bucket" "site" {
  bucket        = "${var.project}-app-sites-${var.region}${var.bucket_suffix}"
  force_destroy = true
}

resource "aws_s3_bucket_public_access_block" "site" {
  bucket                  = aws_s3_bucket.site.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_server_side_encryption_configuration" "site" {
  bucket = aws_s3_bucket.site.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

data "aws_iam_policy_document" "site" {
  statement {
    sid     = "DenyInsecureTransport"
    effect  = "Deny"
    actions = ["s3:*"]

    principals {
      type        = "AWS"
      identifiers = ["*"]
    }

    resources = [aws_s3_bucket.site.arn, "${aws_s3_bucket.site.arn}/*"]

    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }

  statement {
    sid       = "CloudFrontRead"
    effect    = "Allow"
    actions   = ["s3:GetObject"]
    resources = ["${aws_s3_bucket.site.arn}/sites/*", "${aws_s3_bucket.site.arn}/__site/*"]

    principals {
      type        = "Service"
      identifiers = ["cloudfront.amazonaws.com"]
    }

    condition {
      test     = "StringEquals"
      variable = "AWS:SourceArn"
      values   = [aws_cloudfront_distribution.apps.arn]
    }
  }

  # With ListBucket a missing file is a 404. Without it S3 answers 403, which the
  # distribution would take for "no pass" and send the browser round to sign in again.
  statement {
    sid       = "CloudFrontList"
    effect    = "Allow"
    actions   = ["s3:ListBucket"]
    resources = [aws_s3_bucket.site.arn]

    principals {
      type        = "Service"
      identifiers = ["cloudfront.amazonaws.com"]
    }

    condition {
      test     = "StringEquals"
      variable = "AWS:SourceArn"
      values   = [aws_cloudfront_distribution.apps.arn]
    }
  }
}

resource "aws_s3_bucket_policy" "site" {
  bucket     = aws_s3_bucket.site.id
  policy     = data.aws_iam_policy_document.site.json
  depends_on = [aws_s3_bucket_public_access_block.site]
}

# The two pages the distribution answers with itself. Neither is behind the gate.
resource "aws_s3_object" "denied" {
  bucket        = aws_s3_bucket.site.id
  key           = "__site/denied.html"
  content       = templatefile("${path.module}/pages/denied.html", { platform_url = trimsuffix(var.platform_url, "/") })
  content_type  = "text/html; charset=utf-8"
  cache_control = "no-store"
}

resource "aws_s3_object" "not_found" {
  bucket        = aws_s3_bucket.site.id
  key           = "__site/404.html"
  content       = file("${path.module}/pages/404.html")
  content_type  = "text/html; charset=utf-8"
  cache_control = "no-store"
}

# ── signing key ──────────────────────────────────────────────────────────────
# CloudFront holds the public half and refuses any request whose cookies were not
# signed with the private half. The private half is made by scripts/signing_key.py
# on the machine running Terraform and goes straight into Secrets Manager: it is
# never an attribute of any resource, so it is NOT in Terraform state. Only the
# public half is read back.
#
# To rotate: raise `signing_key_generation` and apply. The script stores a new
# key, CloudFront gets its public half, and the server restarts on the new key
# id. Passes already handed out stop working; people are sent through the
# platform once. For a minute or two, while old server tasks drain, opening an
# app can fail and retry.

resource "aws_secretsmanager_secret" "signing" {
  name                    = "${var.project}-app-hosting-signing-key"
  description             = "Private key that signs the cookies CloudFront requires for hosted apps."
  recovery_window_in_days = 7
}

resource "terraform_data" "signing_key" {
  triggers_replace = [var.signing_key_generation, aws_secretsmanager_secret.signing.arn]

  provisioner "local-exec" {
    command = join(" ", [
      var.python_bin, "${path.module}/scripts/signing_key.py", "ensure",
      "--secret", aws_secretsmanager_secret.signing.arn,
      "--region", var.region,
      "--generation", var.signing_key_generation,
    ])
  }
}

data "external" "signing_public_key" {
  depends_on = [terraform_data.signing_key]

  program = [
    var.python_bin, "${path.module}/scripts/signing_key.py", "public",
    "--secret", aws_secretsmanager_secret.signing.arn,
    "--region", var.region,
  ]
}

resource "aws_cloudfront_public_key" "signing" {
  name_prefix = "${var.project}-apps-"
  encoded_key = data.external.signing_public_key.result.public_key
  comment     = "${var.project} app hosting: verifies the cookies the server signs"

  lifecycle {
    create_before_destroy = true
  }
}

resource "aws_cloudfront_key_group" "signing" {
  name  = "${var.project}-apps"
  items = [aws_cloudfront_public_key.signing.id]
}

# ── edge ─────────────────────────────────────────────────────────────────────
# host label -> content prefix. Written by the server; an app with no key here
# is not served, whatever is in the bucket.
resource "aws_cloudfront_key_value_store" "pointers" {
  name    = "${var.project}-apps"
  comment = "${var.project} app hosting: which content each app host serves"
}

resource "aws_cloudfront_function" "site" {
  name                         = "${var.project}-apps-site"
  runtime                      = "cloudfront-js-2.0"
  comment                      = "Maps an app host to its content prefix"
  publish                      = true
  code                         = file("${path.module}/functions/site.js")
  key_value_store_associations = [aws_cloudfront_key_value_store.pointers.arn]
}

resource "aws_cloudfront_function" "pages" {
  name    = "${var.project}-apps-pages"
  runtime = "cloudfront-js-2.0"
  comment = "Answers /__site/* with its two pages and nothing else"
  publish = true
  code    = file("${path.module}/functions/pages.js")
}

resource "aws_cloudfront_function" "gate" {
  name    = "${var.project}-apps-gate"
  runtime = "cloudfront-js-2.0"
  comment = "Forwards /__gate/enter to the platform and nothing else"
  publish = true
  code    = file("${path.module}/functions/gate.js")
}

resource "aws_cloudfront_origin_access_control" "site" {
  name                              = "${var.project}-apps"
  origin_access_control_origin_type = "s3"
  signing_behavior                  = "always"
  signing_protocol                  = "sigv4"
}

data "aws_cloudfront_cache_policy" "optimized" {
  name = "Managed-CachingOptimized"
}

data "aws_cloudfront_cache_policy" "disabled" {
  name = "Managed-CachingDisabled"
}

data "aws_cloudfront_origin_request_policy" "all_but_host" {
  name = "Managed-AllViewerExceptHostHeader"
}

# Sent with every page as real response headers. The same policy is also written
# into each HTML file at upload (server/services/app_bundle_service.py CSP), so a
# page is covered even if this distribution is misconfigured; the two must match
# (server/tests/test_app_bundle_service.py checks that). `frame-ancestors` can
# only be set here: no site, hosted app or not, may put an app in a frame.
resource "aws_cloudfront_response_headers_policy" "site" {
  name    = "${var.project}-apps"
  comment = "${var.project} app hosting: what a hosted page may load and reach"

  security_headers_config {
    content_security_policy {
      content_security_policy = "${var.content_security_policy}; frame-ancestors 'none'"
      override                = true
    }

    content_type_options {
      override = true
    }

    frame_options {
      frame_option = "DENY"
      override     = true
    }

    referrer_policy {
      referrer_policy = "same-origin"
      override        = true
    }

    strict_transport_security {
      access_control_max_age_sec = 31536000
      include_subdomains         = false
      override                   = true
    }
  }
}

resource "aws_cloudfront_distribution" "apps" {
  enabled         = true
  is_ipv6_enabled = true
  http_version    = "http2and3"
  comment         = "${var.project} app hosting (${local.wildcard})"
  price_class     = var.price_class
  aliases         = [local.wildcard]

  origin {
    origin_id                = "site"
    domain_name              = aws_s3_bucket.site.bucket_regional_domain_name
    origin_access_control_id = aws_cloudfront_origin_access_control.site.id
  }

  origin {
    origin_id   = "platform"
    domain_name = local.platform_host

    custom_origin_config {
      http_port              = 80
      https_port             = 443
      origin_protocol_policy = "https-only"
      origin_ssl_protocols   = ["TLSv1.2"]
    }
  }

  # Every app's content. CloudFront checks the cookies' signature before anything
  # else (measured: before the function runs), so an unsigned request never
  # reaches the bucket.
  default_cache_behavior {
    target_origin_id           = "site"
    viewer_protocol_policy     = "redirect-to-https"
    allowed_methods            = ["GET", "HEAD"]
    cached_methods             = ["GET", "HEAD"]
    compress                   = true
    cache_policy_id            = data.aws_cloudfront_cache_policy.optimized.id
    response_headers_policy_id = aws_cloudfront_response_headers_policy.site.id
    trusted_key_groups         = [aws_cloudfront_key_group.signing.id]

    function_association {
      event_type   = "viewer-request"
      function_arn = aws_cloudfront_function.site.arn
    }
  }

  # Where a ticket is exchanged for cookies. Reaches the platform server, which
  # answers on this host so the cookies it sets belong to this app alone.
  ordered_cache_behavior {
    path_pattern             = "/__gate/*"
    target_origin_id         = "platform"
    viewer_protocol_policy   = "https-only"
    allowed_methods          = ["GET", "HEAD"]
    cached_methods           = ["GET", "HEAD"]
    cache_policy_id          = data.aws_cloudfront_cache_policy.disabled.id
    origin_request_policy_id = data.aws_cloudfront_origin_request_policy.all_but_host.id

    function_association {
      event_type   = "viewer-request"
      function_arn = aws_cloudfront_function.gate.arn
    }
  }

  # The "no pass" and "no such file" pages. Unsigned by design, so the function
  # lets through nothing but those two objects.
  ordered_cache_behavior {
    path_pattern               = "/__site/*"
    target_origin_id           = "site"
    viewer_protocol_policy     = "redirect-to-https"
    allowed_methods            = ["GET", "HEAD"]
    cached_methods             = ["GET", "HEAD"]
    compress                   = true
    cache_policy_id            = data.aws_cloudfront_cache_policy.disabled.id
    response_headers_policy_id = aws_cloudfront_response_headers_policy.site.id

    function_association {
      event_type   = "viewer-request"
      function_arn = aws_cloudfront_function.pages.arn
    }
  }

  # No pass (or one that ran out): a page that takes the browser to the platform,
  # which decides and sends it back with a ticket.
  custom_error_response {
    error_code            = 403
    response_code         = 403
    response_page_path    = "/__site/denied.html"
    error_caching_min_ttl = 0
  }

  custom_error_response {
    error_code            = 404
    response_code         = 404
    response_page_path    = "/__site/404.html"
    error_caching_min_ttl = 0
  }

  restrictions {
    geo_restriction {
      restriction_type = "none"
    }
  }

  lifecycle {
    # An app's script can set cookies for any domain above its own host. Under
    # the platform's host that reaches the platform; and a platform host under
    # the apps domain would be answered by this distribution's wildcard.
    precondition {
      condition = (
        !endswith(".${var.domain}", ".${local.platform_host}") &&
        !endswith(".${local.platform_host}", ".${var.domain}")
      )
      error_message = "The apps domain must not be the platform's host or under it, and the platform's host must not be under the apps domain."
    }
  }

  viewer_certificate {
    acm_certificate_arn      = local.certificate
    ssl_support_method       = "sni-only"
    minimum_protocol_version = "TLSv1.2_2021"
  }
}

# Optional: the wildcard record, when the zone is in this account. Otherwise
# point *.<domain> at the `distribution_domain` output yourself.
resource "aws_route53_record" "wildcard" {
  for_each = var.zone_id != "" ? toset(["A", "AAAA"]) : toset([])
  zone_id  = var.zone_id
  name     = local.wildcard
  type     = each.key

  alias {
    name                   = aws_cloudfront_distribution.apps.domain_name
    zone_id                = aws_cloudfront_distribution.apps.hosted_zone_id
    evaluate_target_health = false
  }
}
