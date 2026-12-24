# Managed Agent Harness execution role.
#
# Assumed by AgentCore when running a harness session. Kept separate from the ECS
# task role in modules/iam: the task role *creates* harnesses, this role is what
# they *run as*. Its own module so it can be applied without the ECS stack.

data "aws_caller_identity" "current" {}

data "aws_iam_policy_document" "harness_assume" {
  statement {
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["bedrock-agentcore.amazonaws.com"]
    }

    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [data.aws_caller_identity.current.account_id]
    }

    condition {
      test     = "ArnLike"
      variable = "aws:SourceArn"
      values   = ["arn:aws:bedrock-agentcore:${var.region}:${data.aws_caller_identity.current.account_id}:*"]
    }
  }
}

resource "aws_iam_role" "harness_execution" {
  name               = "${var.project}-harness-execution"
  assume_role_policy = data.aws_iam_policy_document.harness_assume.json
}

data "aws_iam_policy_document" "harness_execution" {
  statement {
    sid    = "BedrockModelInvocation"
    effect = "Allow"
    actions = [
      "bedrock:InvokeModel",
      "bedrock:InvokeModelWithResponseStream",
    ]
    resources = var.allowed_model_arns
  }

  # The server adds `guardrailConfig` to every harness model call when a
  # guardrail is configured; Bedrock then evaluates it as this role. Without the
  # grant every such call is an AccessDenied, so the two are switched together.
  dynamic "statement" {
    for_each = var.guardrail_arn != "" ? [1] : []
    content {
      sid     = "ApplyGuardrail"
      effect  = "Allow"
      actions = ["bedrock:ApplyGuardrail"]
      resources = [
        var.guardrail_arn,
        # A Standard-tier guardrail is evaluated through its guardrail profile
        # in any destination region of the geography (modules/bedrock_guardrail).
        "arn:aws:bedrock:*:${data.aws_caller_identity.current.account_id}:guardrail-profile/*",
      ]
    }
  }

  # A harness whose builder marked tools for confirmation calls this function
  # as its `before_tool_call` hook, as this role. Without the grant the hook
  # fails and (failureMode deny) every tool call of that harness is refused.
  # In the boundary too, so team roles the server creates can carry it.
  dynamic "statement" {
    for_each = var.tool_approval_lambda_arn != "" ? [1] : []
    content {
      sid       = "ToolConfirmationHook"
      effect    = "Allow"
      actions   = ["lambda:InvokeFunction"]
      resources = [var.tool_approval_lambda_arn]
    }
  }

  statement {
    sid    = "ContainerImagePull"
    effect = "Allow"
    actions = [
      # The harness pulls its agent image from ECR Public at session start.
      "ecr-public:GetAuthorizationToken",
      "sts:GetServiceBearerToken",
    ]
    resources = ["*"]
  }

  # Writes are limited to the AgentCore log prefix. Unscoped, a session could write
  # into any log group in the account, including the server's own. The prefix is
  # the one the runtime role uses (/aws/bedrock-agentcore/runtimes/*), widened to
  # the whole AgentCore prefix so harness-owned groups are covered too. This
  # statement is also the permissions boundary for team roles (same document), so
  # both are narrowed together.
  statement {
    sid    = "ObservabilityLogWrite"
    effect = "Allow"
    actions = [
      "logs:CreateLogGroup",
      "logs:CreateLogStream",
      "logs:PutLogEvents",
      "logs:DescribeLogStreams",
    ]
    resources = ["arn:aws:logs:${var.region}:${data.aws_caller_identity.current.account_id}:log-group:/aws/bedrock-agentcore/*"]
  }

  # Read-only metadata. The runtime role grants the same action, on the account's
  # log-group ARN rather than "*".
  statement {
    sid       = "ObservabilityLogDescribe"
    effect    = "Allow"
    actions   = ["logs:DescribeLogGroups"]
    resources = ["*"]
  }

  statement {
    sid    = "ObservabilityMetricsTraces"
    effect = "Allow"
    actions = [
      "xray:PutTraceSegments",
      "xray:PutTelemetryRecords",
      "xray:GetSamplingRules",
      "xray:GetSamplingTargets",
      "cloudwatch:PutMetricData",
    ]
    resources = ["*"]
  }

  statement {
    sid    = "WorkloadIdentity"
    effect = "Allow"
    actions = [
      "bedrock-agentcore:GetWorkloadAccessToken",
      "bedrock-agentcore:GetWorkloadAccessTokenForJWT",
    ]
    resources = ["*"]
  }

  # A harness on an LLM endpoint (LiteLLM proxy, LLM gateway) fetches the
  # endpoint's API key as this role when it calls the model: GetResourceApiKey
  # through its workload identity, then the Secrets Manager secret AgentCore
  # keeps the key in. Scoped to the keys the server registers
  # (`<project>-llm-*`, services/llm_endpoint_service.py), not the whole vault.
  # Mirrored for team roles in services/team_provisioner.py.
  statement {
    sid     = "LlmEndpointApiKey"
    effect  = "Allow"
    actions = ["bedrock-agentcore:GetResourceApiKey"]
    resources = [
      "arn:aws:bedrock-agentcore:${var.region}:${data.aws_caller_identity.current.account_id}:token-vault/default",
      "arn:aws:bedrock-agentcore:${var.region}:${data.aws_caller_identity.current.account_id}:token-vault/default/apikeycredentialprovider/${var.project}-llm-*",
      "arn:aws:bedrock-agentcore:${var.region}:${data.aws_caller_identity.current.account_id}:workload-identity-directory/default",
      "arn:aws:bedrock-agentcore:${var.region}:${data.aws_caller_identity.current.account_id}:workload-identity-directory/default/workload-identity/*",
    ]
  }

  # Only when AgentCore Identity reads it on the role's behalf: code running
  # in the harness holds these credentials, and a direct GetSecretValue would
  # hand it the key.
  statement {
    sid       = "LlmEndpointApiKeySecret"
    effect    = "Allow"
    actions   = ["secretsmanager:GetSecretValue"]
    resources = ["arn:aws:secretsmanager:${var.region}:${data.aws_caller_identity.current.account_id}:secret:bedrock-agentcore-identity!default/apikey/${var.project}-llm-*"]

    condition {
      test     = "ForAnyValue:StringEquals"
      variable = "aws:CalledVia"
      values   = ["bedrock-agentcore.amazonaws.com"]
    }
  }

  # The session APIs alone are not enough for the *built-in* browser tool. It
  # drives the session over a CDP WebSocket rather than the InvokeBrowser API, and
  # opening that socket is its own action — without it the tool starts a session
  # and then dies on "403 Forbidden — User is not authorized to access automation
  # stream", which reaches the model as a failed tool call.
  #
  # Easy to miss because the tools this platform builds itself do not need it: the
  # built-in-tools gateway Lambda calls InvokeBrowser, which is covered above.
  #
  # ConnectBrowserLiveViewStream is deliberately *not* granted. That is the
  # watch-and-take-over stream, which nothing here consumes; adding it would hand
  # every harness the ability to open a viewer onto a live session.
  statement {
    sid    = "BuiltInTools"
    effect = "Allow"
    actions = [
      "bedrock-agentcore:StartBrowserSession",
      "bedrock-agentcore:StopBrowserSession",
      "bedrock-agentcore:GetBrowserSession",
      "bedrock-agentcore:ListBrowserSessions",
      "bedrock-agentcore:ConnectBrowserAutomationStream",
      "bedrock-agentcore:StartCodeInterpreterSession",
      "bedrock-agentcore:StopCodeInterpreterSession",
      "bedrock-agentcore:GetCodeInterpreterSession",
      "bedrock-agentcore:ListCodeInterpreterSessions",
      "bedrock-agentcore:InvokeCodeInterpreter",
    ]
    resources = ["*"]
  }

  # Not narrowed here on purpose: the server validates gateway ARNs at compose time,
  # and narrowing this resource in IAM could break agents that are already live.
  statement {
    sid       = "InvokeGateway"
    effect    = "Allow"
    actions   = ["bedrock-agentcore:InvokeGateway"]
    resources = ["*"]
  }

  statement {
    sid    = "AgentCoreMemory"
    effect = "Allow"
    actions = [
      # Managed memory is provisioned by the harness itself, but the running
      # session is what reads and writes the conversation's events — without
      # these a memoryful harness fails at invoke time rather than at create.
      "bedrock-agentcore:CreateEvent",
      # A guardrail that blocks a turn has the harness replace the offending
      # message in memory with the redacted one (delete, then create). Without
      # the delete the message stays, and every later turn of that
      # conversation is blocked again (seen live on bap, 2026-12-08).
      "bedrock-agentcore:DeleteEvent",
      "bedrock-agentcore:GetEvent",
      "bedrock-agentcore:ListEvents",
      "bedrock-agentcore:ListSessions",
      "bedrock-agentcore:RetrieveMemoryRecords",
      "bedrock-agentcore:GetMemoryRecord",
      "bedrock-agentcore:ListMemoryRecords",
    ]
    resources = ["*"]
  }

  statement {
    sid    = "SkillsBucketRead"
    effect = "Allow"
    actions = [
      "s3:GetObject",
      "s3:ListBucket",
    ]
    resources = [
      var.skills_bucket_arn,
      "${var.skills_bucket_arn}/*",
    ]
  }
}

resource "aws_iam_role_policy" "harness_execution" {
  name   = "${var.project}-harness-execution-policy"
  role   = aws_iam_role.harness_execution.id
  policy = data.aws_iam_policy_document.harness_execution.json
}

# The ceiling for roles the server creates at runtime (Organization page). Same
# document as the role above with allowed_model_arns = ["*"]; the server's inline
# policy may narrow models, never widen anything.
resource "aws_iam_policy" "boundary" {
  count  = var.create_boundary ? 1 : 0
  name   = "${var.project}-harness-boundary"
  policy = data.aws_iam_policy_document.harness_execution.json
}
