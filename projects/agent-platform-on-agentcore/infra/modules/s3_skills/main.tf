# Agent skill bundles: the store of record, and what the harness fetches.
#
# A skill is a directory (SKILL.md plus optional references/, scripts/, assets/),
# and Agent Registry cannot hold one — its AGENT_SKILLS descriptor is two inline
# strings, and AWS documents the markdown as discovery metadata with "Registry
# does not support storing other agent skill files". The harness skill API, by
# contrast, takes awsSkills / git / s3 / filesystem sources and no inline option.
#
# So uploads land here under skills/<name>/, the registry record carries a pointer
# to that prefix, and the harness is composed against the prefix. Versioning is on
# because replacing a bundle overwrites and prunes objects in place.

resource "aws_s3_bucket" "skills" {
  bucket = "${var.project}-skills-${var.region}${var.bucket_suffix}"
}

resource "aws_s3_bucket_public_access_block" "skills" {
  bucket                  = aws_s3_bucket.skills.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_server_side_encryption_configuration" "skills" {
  bucket = aws_s3_bucket.skills.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_versioning" "skills" {
  bucket = aws_s3_bucket.skills.id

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
    resources = [aws_s3_bucket.skills.arn, "${aws_s3_bucket.skills.arn}/*"]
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
  bucket = aws_s3_bucket.skills.id
  policy = data.aws_iam_policy_document.tls_only.json

  # After the public access block, so the account's block settings are in force
  # before a policy is attached.
  depends_on = [aws_s3_bucket_public_access_block.skills]
}
