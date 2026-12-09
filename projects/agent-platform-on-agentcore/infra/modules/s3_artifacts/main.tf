# Artifacts produced by agents (documents, code, charts) that the chat UI renders
# in its side panel and users share by link.
#
# Versioning is on for recovery, but artifact versions the UI exposes are their
# own S3 objects (`v1.md`, `v2.md`) — sharing a presigned URL for a specific
# version must not depend on S3 object version ids.

resource "aws_s3_bucket" "artifacts" {
  bucket = "${var.project}-artifacts-${var.region}${var.bucket_suffix}"
}

resource "aws_s3_bucket_public_access_block" "artifacts" {
  bucket                  = aws_s3_bucket.artifacts.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_server_side_encryption_configuration" "artifacts" {
  bucket = aws_s3_bucket.artifacts.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_versioning" "artifacts" {
  bucket = aws_s3_bucket.artifacts.id

  versioning_configuration {
    status = "Enabled"
  }
}

# Refuse any request that does not arrive over TLS. Nothing in the stack reaches
# this bucket over plain HTTP; the policy stops a client configured with an http
# endpoint from sending data and request signatures in the clear.
data "aws_iam_policy_document" "tls_only" {
  statement {
    sid       = "DenyInsecureTransport"
    effect    = "Deny"
    actions   = ["s3:*"]
    resources = [aws_s3_bucket.artifacts.arn, "${aws_s3_bucket.artifacts.arn}/*"]
    principals {
      type        = "*"
      identifiers = ["*"]
    }
    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }
}

resource "aws_s3_bucket_policy" "tls_only" {
  bucket = aws_s3_bucket.artifacts.id
  policy = data.aws_iam_policy_document.tls_only.json

  # After the public access block, so the account's block settings are in force
  # before a policy is attached.
  depends_on = [aws_s3_bucket_public_access_block.artifacts]
}
