# Tool confirmation: a harness asks the person in the chat before it runs a tool
# its builder marked (server/services/tool_approval_service.py).
#
# The harness calls the Lambda below as a `before_tool_call` hook and waits on
# its answer; the Lambda waits on a row in this table that the server writes
# when the person clicks. The two never call each other, so the function needs
# no network path to the server and stays outside the VPC.

resource "aws_dynamodb_table" "approvals" {
  name         = "${var.project}-tool-approvals"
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

  # Questions, listening markers and per-conversation grants all lapse on their
  # own. Readers never trust the sweep (it can lag by days): each row carries
  # the time it stops counting.
  ttl {
    attribute_name = "expires_at"
    enabled        = true
  }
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
  name               = "${var.project}-tool-approval-hook"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume.json
}

resource "aws_iam_role_policy_attachment" "lambda_logs" {
  role       = aws_iam_role.lambda.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

data "aws_iam_policy_document" "lambda" {
  statement {
    sid    = "ApprovalRows"
    effect = "Allow"
    # No Delete and no Query: the hook reads three rows by key, writes one
    # question and may mark that question expired.
    actions = [
      "dynamodb:GetItem",
      "dynamodb:PutItem",
      "dynamodb:UpdateItem",
    ]
    resources = [aws_dynamodb_table.approvals.arn]
  }
}

resource "aws_iam_role_policy" "lambda" {
  name   = "${var.project}-tool-approval-hook"
  role   = aws_iam_role.lambda.id
  policy = data.aws_iam_policy_document.lambda.json
}

data "archive_file" "lambda" {
  type        = "zip"
  source_dir  = "${path.module}/lambda"
  output_path = "${path.module}/.build/hook.zip"
  excludes    = ["__pycache__", "tests", ".pytest_cache"]
}

resource "aws_lambda_function" "hook" {
  function_name = "${var.project}-tool-approval-hook"
  role          = aws_iam_role.lambda.arn
  handler       = "handler.lambda_handler"
  runtime       = "python3.13"
  # The hook waits for the person for as long as a harness hook may (900 s);
  # the function stops asking a little earlier (approval_core.deadline).
  timeout          = 900
  memory_size      = 128
  filename         = data.archive_file.lambda.output_path
  source_code_hash = data.archive_file.lambda.output_base64sha256

  environment {
    variables = {
      APPROVAL_TABLE = aws_dynamodb_table.approvals.name
    }
  }
}
