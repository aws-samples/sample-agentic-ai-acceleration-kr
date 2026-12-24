# The app builder: the image its sessions work in and the role they run as.
# The harness itself is made by the server when an administrator asks for it
# (server/services/app_builder_service.py), once the image has been pushed.
#
# Everyone who may chat with the builder can have it run any shell command, and
# a command can use this role's credentials. So the role is its own, not the
# shared harness role: it calls models, pulls its image, keeps its own
# conversation and writes logs. No gateway, browser, bucket or secret.

data "aws_caller_identity" "current" {}

locals {
  account = data.aws_caller_identity.current.account_id
  # AgentCore names a harness's Memory and workload identity after the harness,
  # which is what lets the statements below name only this one's.
  harness_name = "${replace(var.project, "-", "_")}_app_builder"
}

resource "aws_ecr_repository" "this" {
  name                 = "${var.project}/app-builder"
  image_tag_mutability = "IMMUTABLE"
  force_delete         = true

  image_scanning_configuration {
    scan_on_push = true
  }
}

resource "aws_ecr_lifecycle_policy" "this" {
  repository = aws_ecr_repository.this.name

  policy = jsonencode({
    rules = [{
      rulePriority = 1
      description  = "Keep last 10 images"
      selection = {
        tagStatus   = "any"
        countType   = "imageCountMoreThan"
        countNumber = 10
      }
      action = { type = "expire" }
    }]
  })
}

data "aws_iam_policy_document" "assume" {
  statement {
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["bedrock-agentcore.amazonaws.com"]
    }

    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account]
    }

    condition {
      test     = "ArnLike"
      variable = "aws:SourceArn"
      values   = ["arn:aws:bedrock-agentcore:${var.region}:${local.account}:*"]
    }
  }
}

resource "aws_iam_role" "this" {
  name               = "${var.project}-app-builder"
  assume_role_policy = data.aws_iam_policy_document.assume.json
}

data "aws_iam_policy_document" "this" {
  statement {
    sid     = "BedrockModelInvocation"
    actions = ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"]
    resources = [
      "arn:aws:bedrock:*::foundation-model/*",
      "arn:aws:bedrock:*:${local.account}:inference-profile/*",
      "arn:aws:bedrock:*:${local.account}:application-inference-profile/*",
    ]
  }

  # The server adds the guardrail to every harness model call (harness_role).
  dynamic "statement" {
    for_each = var.guardrail_arn != "" ? [1] : []
    content {
      sid     = "ApplyGuardrail"
      actions = ["bedrock:ApplyGuardrail"]
      resources = [
        var.guardrail_arn,
        "arn:aws:bedrock:*:${local.account}:guardrail-profile/*",
      ]
    }
  }

  statement {
    sid       = "BuilderImagePull"
    actions   = ["ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer"]
    resources = [aws_ecr_repository.this.arn]
  }

  # AgentCore's own harness image: ECR Public on the public network, a private
  # repository of the service's account in VPC mode.
  statement {
    sid       = "HarnessImagePull"
    actions   = ["ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer", "ecr:BatchCheckLayerAvailability"]
    resources = ["arn:aws:ecr:${var.region}:*:repository/harness-*"]
  }

  statement {
    sid       = "ImagePullTokens"
    actions   = ["ecr:GetAuthorizationToken", "ecr-public:GetAuthorizationToken", "sts:GetServiceBearerToken"]
    resources = ["*"]
  }

  statement {
    sid = "OwnConversationMemory"
    actions = [
      "bedrock-agentcore:CreateEvent",
      "bedrock-agentcore:DeleteEvent",
      "bedrock-agentcore:GetEvent",
      "bedrock-agentcore:ListEvents",
      "bedrock-agentcore:RetrieveMemoryRecords",
    ]
    resources = ["arn:aws:bedrock-agentcore:${var.region}:${local.account}:memory/${local.harness_name}-*"]
  }

  statement {
    sid = "OwnWorkloadIdentity"
    actions = [
      "bedrock-agentcore:GetWorkloadAccessToken",
      "bedrock-agentcore:GetWorkloadAccessTokenForJWT",
    ]
    resources = [
      "arn:aws:bedrock-agentcore:${var.region}:${local.account}:workload-identity-directory/default",
      "arn:aws:bedrock-agentcore:${var.region}:${local.account}:workload-identity-directory/default/workload-identity/harness_${local.harness_name}-*",
    ]
  }

  statement {
    sid = "LogWrite"
    actions = [
      "logs:CreateLogGroup",
      "logs:CreateLogStream",
      "logs:PutLogEvents",
      "logs:DescribeLogStreams",
    ]
    resources = ["arn:aws:logs:${var.region}:${local.account}:log-group:/aws/bedrock-agentcore/*"]
  }

  statement {
    sid       = "LogDescribe"
    actions   = ["logs:DescribeLogGroups"]
    resources = ["*"]
  }

  statement {
    sid = "Traces"
    actions = [
      "xray:PutTraceSegments",
      "xray:PutTelemetryRecords",
      "xray:GetSamplingRules",
      "xray:GetSamplingTargets",
    ]
    resources = ["*"]
  }

  statement {
    sid       = "Metrics"
    actions   = ["cloudwatch:PutMetricData"]
    resources = ["*"]

    condition {
      test     = "StringEquals"
      variable = "cloudwatch:namespace"
      values   = ["bedrock-agentcore"]
    }
  }
}

resource "aws_iam_role_policy" "this" {
  name   = "${var.project}-app-builder-policy"
  role   = aws_iam_role.this.id
  policy = data.aws_iam_policy_document.this.json
}
