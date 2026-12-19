# Identity gate: every Gateway tool call is checked against the person in the chat.
#
# A tool call reaches a gateway under the agent's role, which is the same for
# everyone talking to that agent. The platform server therefore writes a pass
# for each running turn (session -> person, the gateways and tools that person
# may reach) into the table below, and the Lambda below, attached to every
# gateway as its REQUEST interceptor, reads it for each `tools/call`
# (server/services/turn_pass_service.py, lambda/gate_core.py).
#
# The server and the Lambda never call each other. Agent roles (runtime,
# harness, team) get no access to this table at all: a pass an agent could write
# would prove nothing.

resource "aws_dynamodb_table" "passes" {
  name         = "${var.project}-turn-passes"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "pk"
  range_key    = "sk"

  attribute {
    name = "pk"
    type = "S"
  }

  attribute {
    name = "sk"
    type = "S"
  }

  # PASS# rows live for a minute and are renewed while the turn runs; KEY# rows
  # for as long as the conversation is used. The gate never trusts the sweep
  # (it can lag by days): it compares `expires_at` itself.
  ttl {
    attribute_name = "expires_at"
    enabled        = true
  }
}

resource "aws_cloudwatch_log_group" "gate" {
  name              = "/aws/lambda/${var.project}-identity-gate"
  retention_in_days = var.log_retention_days
}

data "aws_iam_policy_document" "lambda_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "lambda" {
  name               = "${var.project}-identity-gate"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume.json
}

data "aws_iam_policy_document" "lambda" {
  statement {
    sid       = "WriteItsLog"
    effect    = "Allow"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.gate.arn}:*"]
  }

  statement {
    sid    = "ReadPasses"
    effect = "Allow"
    # Read one row by key, nothing else. The pass keys (KEY# rows) are out of
    # reach: the gate compares a hash and never needs the key itself.
    actions   = ["dynamodb:GetItem"]
    resources = [aws_dynamodb_table.passes.arn]

    condition {
      test     = "ForAllValues:StringLike"
      variable = "dynamodb:LeadingKeys"
      values   = ["PASS#*"]
    }
  }
}

resource "aws_iam_role_policy" "lambda" {
  name   = "${var.project}-identity-gate"
  role   = aws_iam_role.lambda.id
  policy = data.aws_iam_policy_document.lambda.json
}

data "archive_file" "lambda" {
  type        = "zip"
  source_dir  = "${path.module}/lambda"
  output_path = "${path.module}/.build/gate.zip"
  excludes    = ["__pycache__", "tests", ".pytest_cache"]
}

resource "aws_lambda_function" "gate" {
  function_name = "${var.project}-identity-gate"
  role          = aws_iam_role.lambda.arn
  handler       = "handler.lambda_handler"
  runtime       = "python3.13"
  # The gateway waits on this for every tool call: one table read, then out.
  timeout          = 5
  memory_size      = 256
  filename         = data.archive_file.lambda.output_path
  source_code_hash = data.archive_file.lambda.output_base64sha256

  environment {
    variables = {
      PASS_TABLE    = aws_dynamodb_table.passes.name
      GATE_MODE     = var.mode
      SERVICE_ROLES = join(",", var.service_role_names)
    }
  }

  # The function logs into the group above; created first so the retention
  # applies from the first line and Lambda does not create its own.
  depends_on = [aws_cloudwatch_log_group.gate, aws_iam_role_policy.lambda]
}
