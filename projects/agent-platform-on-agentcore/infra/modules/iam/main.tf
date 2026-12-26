data "aws_caller_identity" "current" {}

data "aws_iam_policy_document" "assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ecs-tasks.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "execution" {
  name               = "${var.project}-ecs-execution"
  assume_role_policy = data.aws_iam_policy_document.assume.json
}

resource "aws_iam_role_policy_attachment" "execution" {
  role       = aws_iam_role.execution.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy"
}

resource "aws_iam_role" "task" {
  name               = "${var.project}-ecs-task"
  assume_role_policy = data.aws_iam_policy_document.assume.json
}

# Task role for the web container only. The web container is the internet-facing
# Next.js proxy and makes no AWS calls, so this role carries no policies: a
# compromise of the web container then gets no AWS permissions at all, instead
# of the server's full set. The trust is pinned to this account so a role from
# another account's ECS cannot be made to assume it. Nothing here needs ECS Exec
# (no service sets enable_execute_command); if that is ever turned on, the
# ssmmessages channel actions must be granted to this role.
data "aws_iam_policy_document" "assume_web" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ecs-tasks.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [data.aws_caller_identity.current.account_id]
    }
  }
}

resource "aws_iam_role" "web_task" {
  name               = "${var.project}-ecs-web-task"
  assume_role_policy = data.aws_iam_policy_document.assume_web.json
}

data "aws_iam_policy_document" "task" {
  statement {
    sid    = "Bedrock"
    effect = "Allow"
    actions = [
      "bedrock:InvokeModel",
      "bedrock:InvokeModelWithResponseStream",
    ]
    resources = ["*"]
  }

  statement {
    sid    = "DynamoDB"
    effect = "Allow"
    actions = [
      # Repositories probe their table at import time (see
      # repositories/base.py), so without DescribeTable the container exits
      # before it ever serves a request.
      "dynamodb:DescribeTable",
      "dynamodb:GetItem",
      # The thread listing scans a projection and then batch-gets only the page
      # (thread_repository._get_many). Without this the repository's ClientError
      # handler turns the denial into an empty list: an empty sidebar, no error.
      "dynamodb:BatchGetItem",
      "dynamodb:PutItem",
      "dynamodb:UpdateItem",
      "dynamodb:DeleteItem",
      "dynamodb:Query",
      "dynamodb:Scan",
    ]
    resources = [
      var.dynamodb_table_arn,
      "${var.dynamodb_table_arn}/index/*",
      var.artifacts_table_arn,
      "${var.artifacts_table_arn}/index/*",
      var.knowledge_table_arn,
      "${var.knowledge_table_arn}/index/*",
      var.usage_table_arn,
      "${var.usage_table_arn}/index/*",
      var.users_table_arn,
      var.teams_table_arn,
      var.runs_table_arn,
      var.tool_approvals_table_arn,
    ]
  }

  statement {
    sid    = "CloudWatchRead"
    effect = "Allow"
    actions = [
      # ListMetrics is not optional here: vended AgentCore series are only
      # queryable with the exact dimension set AWS emits, and partial sets
      # return no datapoints at all. The service discovers the sets first and
      # replays them into GetMetricData, so losing ListMetrics does not make the
      # dashboard wrong — it makes it silently empty.
      "cloudwatch:GetMetricData",
      "cloudwatch:ListMetrics",
      # Span drill-down. StartQuery/GetQueryResults run Logs Insights against
      # whichever span destination this Region uses; DescribeLogGroups is what
      # discovers which of the two exists, and without it the service cannot
      # tell "no spans" from "wrong log group".
      "logs:StartQuery",
      "logs:GetQueryResults",
      "logs:DescribeLogGroups",
      # Describe alarms for sync_agent_alarms.py to check existing alarms.
      "cloudwatch:DescribeAlarms",
    ]
    # Neither action supports resource-level permissions; both are scoped by
    # condition or not at all, which is why this is "*" rather than an ARN list.
    resources = ["*"]
  }

  statement {
    sid    = "CostExplorerRead"
    effect = "Allow"
    actions = [
      # Cost Explorer has no resource-level ARNs, so this cannot be narrowed.
      # It is a read of the account's own bill, filtered in the caller to the
      # AgentCore service.
      "ce:GetCostAndUsage",
    ]
    resources = ["*"]
  }

  statement {
    sid    = "PriceListRead"
    effect = "Allow"
    # The published AgentCore rate card (Runtime vCPU/GB-hour, Gateway per
    # invocation, Memory per event). Free to call; without it the collector
    # prices runtime hours from the pinned constants and says so.
    actions   = ["pricing:GetProducts"]
    resources = ["*"]
  }

  statement {
    sid    = "VendedUsageLogDelivery"
    effect = "Allow"
    # Per-runtime USAGE_LOGS delivery: the server creates a delivery source per
    # runtime and joins it to the stack's destination (modules/observability).
    # Delivery APIs carry no resource ARNs; the AgentCore action is the one the
    # source creation checks against the runtime being delivered from.
    actions = [
      "logs:PutDeliverySource",
      "logs:GetDeliverySource",
      "logs:DescribeDeliverySources",
      "logs:CreateDelivery",
      "logs:GetDelivery",
      "logs:DescribeDeliveries",
      "logs:GetDeliveryDestination",
      "logs:DescribeDeliveryDestinations",
      # The V2 delivery API is backed by the older log-delivery calls and the
      # log group's resource policy; CreateDelivery needs these too.
      "logs:CreateLogDelivery",
      "logs:GetLogDelivery",
      "logs:UpdateLogDelivery",
      "logs:ListLogDeliveries",
      "logs:PutResourcePolicy",
      "logs:DescribeResourcePolicies",
      "bedrock-agentcore:AllowVendedLogDeliveryForResource",
    ]
    resources = ["*"]
  }

  statement {
    sid    = "AgentCoreVersionHistory"
    effect = "Allow"
    # The backfill reads each runtime's and harness's version list to recover
    # which model an agent ran on a given day.
    actions = [
      "bedrock-agentcore:ListAgentRuntimeVersions",
      "bedrock-agentcore:ListHarnessVersions",
    ]
    resources = ["*"]
  }

  statement {
    sid    = "InferenceProfileManage"
    effect = "Allow"
    actions = [
      "bedrock:CreateInferenceProfile",
      "bedrock:GetInferenceProfile",
      "bedrock:ListInferenceProfiles",
      "bedrock:TagResource",
      "bedrock:ListTagsForResource",
    ]
    resources = ["*"]
  }

  statement {
    sid = "InsightsAlarmWrite"
    actions = [
      "cloudwatch:PutMetricAlarm",
      "cloudwatch:DeleteAlarms",
    ]
    # Scoped to the prefix `sync_agent_alarms.py` owns. This is a shared account
    # with other people's AgentCore workloads; the script must be structurally
    # unable to delete an alarm it did not create.
    resources = [
      "arn:aws:cloudwatch:${var.region}:${data.aws_caller_identity.current.account_id}:alarm:ap-insights-*",
    ]
  }

  statement {
    sid       = "Cognito"
    effect    = "Allow"
    actions   = ["cognito-idp:InitiateAuth"]
    resources = ["*"]
  }

  # The server compares an answer with the knowledge-base text it used
  # (services/grounding_service.py), on a guardrail of its own.
  dynamic "statement" {
    for_each = var.grounding_guardrail_arn != "" ? [var.grounding_guardrail_arn] : []
    content {
      sid     = "GroundingCheck"
      effect  = "Allow"
      actions = ["bedrock:ApplyGuardrail"]
      # The guardrail, and the guardrail profile a Standard-tier one is
      # evaluated through (any destination region of the geography).
      resources = [statement.value, "arn:aws:bedrock:*:${data.aws_caller_identity.current.account_id}:guardrail-profile/*"]
    }
  }

  # The pool signs in by email, so tokens carry only the sub and the usage ledger
  # is keyed by it. Naming a person on the admin Insights views is a read-time
  # ListUsers (`sub = "…"` filter) against this one pool.
  dynamic "statement" {
    for_each = var.user_pool_arn != "" ? [var.user_pool_arn] : []
    content {
      sid       = "CognitoDirectory"
      effect    = "Allow"
      actions   = ["cognito-idp:ListUsers"]
      resources = [statement.value]
    }
  }

  statement {
    sid    = "AgentCore"
    effect = "Allow"
    actions = [
      "bedrock-agentcore:InvokeAgentRuntime",
      "bedrock-agentcore:ListAgentRuntimes",
      "bedrock-agentcore:GetAgentRuntime",
      # Gateways are registered as composable MCP records, so the registry
      # views list and describe them alongside the runtimes.
      "bedrock-agentcore:ListGateways",
      "bedrock-agentcore:GetGateway",
      # The "connect and view tool list" surface signs a SigV4 tools/list to an
      # AWS_IAM gateway with THIS role's credentials, so it needs InvokeGateway.
      # Without it the call returns a bare 403 (the runtime and harness execution
      # roles already have it, which is why agents reach the gateway but the
      # server UI 403s).
      "bedrock-agentcore:InvokeGateway",
    ]
    resources = ["*"]
  }

  statement {
    # The first CreateHarness (or CreateAgentRuntime) in an account makes
    # AgentCore create its runtime-identity service-linked role with the
    # caller's permissions. In an account that has never used AgentCore that
    # caller is this task role, and without the permission the web UI fails
    # with "Failed creating service linked role ... 403". Accounts that already
    # used AgentCore (the author's, most dev accounts) have the role and never
    # hit it, which is why a fresh-account rehearsal was the first to see it.
    # Scoped to that one service-linked role; it grants nothing else in IAM.
    sid       = "AgentCoreServiceLinkedRole"
    effect    = "Allow"
    actions   = ["iam:CreateServiceLinkedRole"]
    resources = ["arn:aws:iam::*:role/aws-service-role/runtime-identity.bedrock-agentcore.amazonaws.com/*"]
    condition {
      test     = "StringEquals"
      variable = "iam:AWSServiceName"
      values   = ["runtime-identity.bedrock-agentcore.amazonaws.com"]
    }
  }

  statement {
    sid    = "AgentRegistry"
    effect = "Allow"
    # Agent Registry moved to its own `agent-registry` namespace on 2026-08-06;
    # the `bedrock-agentcore:*Registry*` preview actions stop working when that
    # namespace shuts down on 2026-10-30 (AWS registry-faq).
    actions = [
      "agent-registry:CreateRegistry",
      "agent-registry:GetRegistry",
      "agent-registry:UpdateRegistry",
      "agent-registry:ListRegistries",
      "agent-registry:DeleteRegistry",
      "agent-registry:CreateRegistryRecord",
      "agent-registry:GetRegistryRecord",
      "agent-registry:UpdateRegistryRecord",
      "agent-registry:ListRegistryRecords",
      "agent-registry:DeleteRegistryRecord",
      "agent-registry:SubmitRegistryRecordForApproval",
      "agent-registry:UpdateRegistryRecordStatus",
      "agent-registry:SearchDiscoverableRegistryRecords",
      "agent-registry:ListDiscoverableRegistryRecords",
      # Also authorises BatchGetDiscoverableRegistryRecord, which has no action
      # of its own (each requested record is checked against this one).
      "agent-registry:GetDiscoverableRegistryRecord",
      "agent-registry:BatchGetDiscoverableRegistryRecord",
      # The registry's own MCP endpoint (search/list/batch-get as MCP tools).
      "agent-registry:InvokeRegistryMcp",
      # Sync-created records carry the Platform cost-allocation tag.
      "agent-registry:TagResource",
      "agent-registry:UntagResource",
      "agent-registry:ListTagsForResource",
    ]
    resources = ["arn:aws:agent-registry:${var.region}:${data.aws_caller_identity.current.account_id}:*"]
  }

  # Registering a record whose descriptor source is signed with IAM hands the
  # sync role to AgentCore Identity, which does the fetch on the registry's
  # behalf — hence PassedToService is bedrock-agentcore, not agent-registry
  # (AWS registry-sync-records). Without this the create fails with
  # AccessDenied on iam:PassRole.
  dynamic "statement" {
    for_each = var.registry_sync_role_arn != "" ? [var.registry_sync_role_arn] : []
    content {
      sid       = "AgentRegistrySyncPassRole"
      effect    = "Allow"
      actions   = ["iam:PassRole"]
      resources = [statement.value]
      condition {
        test     = "StringEquals"
        variable = "iam:PassedToService"
        values   = ["bedrock-agentcore.amazonaws.com", "agent-registry.amazonaws.com"]
      }
    }
  }

  statement {
    sid    = "AgentCoreHarness"
    effect = "Allow"
    actions = [
      "bedrock-agentcore:CreateHarness",
      "bedrock-agentcore:GetHarness",
      "bedrock-agentcore:GetHarnessEndpoint",
      "bedrock-agentcore:ListHarnesses",
      "bedrock-agentcore:UpdateHarness",
      "bedrock-agentcore:DeleteHarness",
      "bedrock-agentcore:InvokeHarness",
      # Harness APIs authorize against the underlying runtime and memory
      # resources as well as the harness itself.
      "bedrock-agentcore:CreateAgentRuntime",
      "bedrock-agentcore:UpdateAgentRuntime",
      "bedrock-agentcore:DeleteAgentRuntime",
      # CreateHarness builds a companion runtime and gives it a DEFAULT endpoint,
      # both authorized against the caller.
      "bedrock-agentcore:CreateAgentRuntimeEndpoint",
      "bedrock-agentcore:UpdateAgentRuntimeEndpoint",
      "bedrock-agentcore:DeleteAgentRuntimeEndpoint",
      "bedrock-agentcore:CreateMemory",
      "bedrock-agentcore:UpdateMemory",
      "bedrock-agentcore:DeleteMemory",
      # CreateHarness polls the memory it just created until it is ACTIVE, so the
      # read actions are needed too — without GetMemory, harness creation fails
      # with AccessDenied *after* the memory exists, leaving it orphaned.
      "bedrock-agentcore:GetMemory",
      "bedrock-agentcore:ListMemories",
      # CreateHarness is called with cost-allocation tags (Platform/AgentName,
      # see harness_service), which authorizes TagResource against the harness
      # AND the companion runtime/memory the tags propagate to — hence "*", not
      # just harness/*. Without it CreateHarness fails with AccessDeniedException.
      "bedrock-agentcore:TagResource",
      "bedrock-agentcore:UntagResource",
      "bedrock-agentcore:ListTagsForResource",
    ]
    resources = ["*"]
  }

  statement {
    sid = "EvaluationsRead"
    actions = [
      "bedrock-agentcore:ListEvaluators",
      "bedrock-agentcore:GetEvaluator",
      "bedrock-agentcore:ListBatchEvaluations",
      "bedrock-agentcore:GetBatchEvaluation",
    ]
    resources = ["*"]
  }

  statement {
    sid = "EvaluationsRun"
    actions = [
      # Charged per judge model call, so the route behind this is admin-only.
      "bedrock-agentcore:StartBatchEvaluation",
      "bedrock-agentcore:StopBatchEvaluation",
    ]
    resources = ["*"]
  }

  statement {
    # StartBatchEvaluation writes its per-turn results to CloudWatch Logs *as the
    # caller* (forward access session), creating the results log group on first
    # use. Without this the call is rejected with "FAS credentials do not have
    # permission to create CloudWatch log groups" even though the
    # bedrock-agentcore actions above are granted.
    sid = "EvaluationsResultsLogs"
    actions = [
      "logs:CreateLogGroup",
      "logs:PutRetentionPolicy",
      "logs:CreateLogStream",
      "logs:PutLogEvents",
      "logs:DescribeLogStreams",
    ]
    resources = [
      "arn:aws:logs:${var.region}:${data.aws_caller_identity.current.account_id}:log-group:/aws/bedrock-agentcore/evaluations/*",
      "arn:aws:logs:${var.region}:${data.aws_caller_identity.current.account_id}:log-group:/aws/bedrock-agentcore/evaluations/*:log-stream:*",
    ]
  }

  statement {
    sid    = "PrefsTableWrite"
    effect = "Allow"
    actions = [
      # Per-user preferences (dashboard layout, etc.). One keyed get and one
      # keyed put — the access pattern is deterministic and small. Query, Scan and
      # DeleteItem are excluded; a narrower grant is a cheap guard against a later
      # Scan that would be a mistake.
      "dynamodb:GetItem",
      "dynamodb:PutItem",
      # Required, and not optional: `DynamoDBRepository.__init__` calls
      # `_ensure_table_exists()`, which is `table.load()`, which is DescribeTable.
      # Without it the repository raises at **import** time and the whole server
      # crash-loops — measured on 2026-08-16, when task definition 37 started
      # zero tasks and the previous revision kept serving.
      "dynamodb:DescribeTable",
    ]
    resources = [
      var.prefs_table_arn,
    ]
  }

  statement {
    sid    = "AgentCoreHarnessCommand"
    effect = "Allow"
    actions = [
      # Runs a shell command inside a harness session's own container, which is
      # the only way a file the agent produced can reach the user: a harness
      # executes its tools inside AWS, so nothing it writes passes through this
      # server. See services/harness_output_service.py.
      #
      # Scoped to harnesses on purpose. This action also accepts a plain runtime
      # ARN, and the server has no reason to run commands inside ordinary runtime
      # agents' containers.
      #
      # Deliberately NOT granted to the harness execution role: an agent able to
      # run commands in its own container makes `allowedTools` meaningless. No
      # route exposes command execution either — the only command strings are
      # constants in services/harness_sandbox_scripts.py and the app builder's
      # two programs (services/app_builder_service.py).
      "bedrock-agentcore:InvokeAgentRuntimeCommand",
    ]
    resources = [
      "arn:aws:bedrock-agentcore:${var.region}:${data.aws_caller_identity.current.account_id}:harness/*",
    ]
  }

  statement {
    sid       = "PassHarnessExecutionRole"
    effect    = "Allow"
    actions   = ["iam:PassRole"]
    resources = compact([var.harness_execution_role_arn, var.app_builder_role_arn])

    condition {
      test     = "StringEquals"
      variable = "iam:PassedToService"
      values   = ["bedrock-agentcore.amazonaws.com"]
    }
  }


  statement {
    sid    = "SkillsBucketWrite"
    effect = "Allow"
    actions = [
      "s3:PutObject",
      "s3:GetObject",
      "s3:DeleteObject",
      "s3:ListBucket",
    ]
    resources = [
      var.skills_bucket_arn,
      "${var.skills_bucket_arn}/*",
    ]
  }

  statement {
    sid    = "ArtifactsBucketWrite"
    effect = "Allow"
    actions = [
      "s3:PutObject",
      "s3:GetObject",
      "s3:DeleteObject",
      "s3:ListBucket",
    ]
    resources = [
      var.artifacts_bucket_arn,
      "${var.artifacts_bucket_arn}/*",
    ]
  }

  statement {
    sid    = "KnowledgeBases"
    effect = "Allow"
    actions = [
      "bedrock:CreateKnowledgeBase",
      "bedrock:GetKnowledgeBase",
      "bedrock:ListKnowledgeBases",
      "bedrock:DeleteKnowledgeBase",
      "bedrock:CreateDataSource",
      "bedrock:GetDataSource",
      "bedrock:ListDataSources",
      "bedrock:DeleteDataSource",
      "bedrock:IngestKnowledgeBaseDocuments",
      "bedrock:GetKnowledgeBaseDocuments",
      "bedrock:ListKnowledgeBaseDocuments",
      "bedrock:DeleteKnowledgeBaseDocuments",
      # IngestKnowledgeBaseDocuments starts an ingestion job of its own, and the
      # authorization for that is checked against the caller: without this an
      # upload fails with AccessDeniedException on StartIngestionJob.
      "bedrock:StartIngestionJob",
      # Syncing a bucket-backed knowledge base: the job is read to report progress
      # and to avoid starting a second one, and stopped so a knowledge base can be
      # deleted mid-sync. Missing these fails quietly — the sync itself runs, but
      # the panel reports no progress at all.
      "bedrock:ListIngestionJobs",
      "bedrock:GetIngestionJob",
      "bedrock:StopIngestionJob",
    ]
    # CreateKnowledgeBase has no resource to scope to — the knowledge base does
    # not exist yet — and the per-KB boundary is the server's ownership check.
    resources = ["*"]
  }

  # Turn passes (modules/identity_gate): no Query and no Scan — the server
  # reads and writes one row by key.
  dynamic "statement" {
    for_each = var.attach_turn_passes ? [1] : []
    content {
      sid    = "TurnPasses"
      effect = "Allow"
      actions = [
        "dynamodb:GetItem",
        "dynamodb:PutItem",
        "dynamodb:UpdateItem",
        "dynamodb:DeleteItem",
      ]
      resources = [var.turn_passes_table_arn]
    }
  }

  statement {
    sid    = "KnowledgeGateways"
    effect = "Allow"
    actions = [
      "bedrock-agentcore:CreateGateway",
      # Attaching the identity gate to a knowledge gateway made before the gate
      # existed is an UpdateGateway (GetGateway is granted with the registry's).
      "bedrock-agentcore:UpdateGateway",
      "bedrock-agentcore:DeleteGateway",
      "bedrock-agentcore:CreateGatewayTarget",
      "bedrock-agentcore:GetGatewayTarget",
      "bedrock-agentcore:ListGatewayTargets",
      "bedrock-agentcore:DeleteGatewayTarget",
      # Creating a gateway implicitly creates a workload identity in the
      # account's single identity directory, and deleting one removes it.
      # Without these the CreateGateway call fails with a 403 from
      # AgentCredentialProvider, not from the gateway API itself.
      "bedrock-agentcore:CreateWorkloadIdentity",
      "bedrock-agentcore:GetWorkloadIdentity",
      "bedrock-agentcore:DeleteWorkloadIdentity",
    ]
    resources = ["*"]
  }

  statement {
    sid       = "PassKnowledgeServiceRole"
    effect    = "Allow"
    actions   = ["iam:PassRole"]
    resources = [var.kb_service_role_arn]

    condition {
      test     = "StringEquals"
      variable = "iam:PassedToService"
      values   = ["bedrock.amazonaws.com"]
    }
  }

  statement {
    sid       = "PassKnowledgeGatewayRole"
    effect    = "Allow"
    actions   = ["iam:PassRole"]
    resources = [var.kb_gateway_role_arn]

    condition {
      test     = "StringEquals"
      variable = "iam:PassedToService"
      values   = ["bedrock-agentcore.amazonaws.com"]
    }
  }

  statement {
    sid    = "KnowledgeBucketWrite"
    effect = "Allow"
    actions = [
      "s3:PutObject",
      "s3:GetObject",
      "s3:DeleteObject",
      "s3:ListBucket",
    ]
    resources = [
      var.knowledge_bucket_arn,
      "${var.knowledge_bucket_arn}/*",
    ]
  }

  # Managed S3 sources: the server puts site uploads under users/{sub}/{kb_key}/
  # and deletes that prefix with the knowledge base. External source buckets are
  # read by the kb-service role only — the server never writes to them, and the
  # absence of a grant here is what enforces that.
  dynamic "statement" {
    for_each = var.knowledge_source_bucket_arn != "" ? [1] : []
    content {
      sid    = "KnowledgeSourceBucketWrite"
      effect = "Allow"
      actions = [
        "s3:PutObject",
        "s3:GetObject",
        "s3:DeleteObject",
        "s3:ListBucket",
      ]
      resources = [
        var.knowledge_source_bucket_arn,
        "${var.knowledge_source_bucket_arn}/*",
      ]
    }
  }

  # Browser screenshots, read only. The bucket belongs to the built-in-tools
  # gateway (infra/builtin_tools_gateway/deploy.py), whose Lambda writes the PNGs;
  # the server only reads one back when a stored thread is reopened and the
  # Lambda's presigned URL has expired. No write and no list: the key is looked up
  # in the thread, never discovered by scanning the bucket, and a grant to list
  # would expose the session labels of every other caller.
  dynamic "statement" {
    for_each = var.browser_screenshot_bucket_arn != "" ? [1] : []
    content {
      sid       = "BrowserScreenshotsRead"
      effect    = "Allow"
      actions   = ["s3:GetObject"]
      resources = [for arn in split(",", var.browser_screenshot_bucket_arn) : "${arn}/screenshots/*"]
      # The bucket is named in tfvars, not created here; only ours under that name.
      condition {
        test     = "StringEquals"
        variable = "s3:ResourceAccount"
        values   = [data.aws_caller_identity.current.account_id]
      }
    }
  }
}

# Organization-page grants (team roles, pool writes, Cedar policies) live in
# their own policy: the task role's inline policy is at IAM's 10240-byte limit
# and PutRolePolicy fails with LimitExceeded when these are appended to it
# (observed 2026-10-10 on the live apply).
data "aws_iam_policy_document" "task_org" {
  statement {
    sid       = "InspectStoppedOrgWriter"
    actions   = ["ecs:DescribeTasks"]
    resources = ["arn:aws:ecs:${var.region}:${data.aws_caller_identity.current.account_id}:task/${var.project}-cluster/*"]
  }

  # Roles the Organization page creates for teams at runtime. Three fences, all
  # required: the path (only roles under /<project>/teams/), the permissions
  # boundary (only with the harness boundary attached, so the role can never
  # exceed the default harness role), and PassRole restricted to AgentCore.
  dynamic "statement" {
    for_each = var.team_role_boundary_arn != "" ? [var.team_role_boundary_arn] : []
    content {
      sid    = "TeamRolesCreate"
      effect = "Allow"
      actions = [
        "iam:CreateRole",
        "iam:PutRolePolicy",
        "iam:PutRolePermissionsBoundary",
      ]
      resources = ["arn:aws:iam::${data.aws_caller_identity.current.account_id}:role/${var.project}/teams/*"]
      condition {
        test     = "StringEquals"
        variable = "iam:PermissionsBoundary"
        values   = [statement.value]
      }
    }
  }

  dynamic "statement" {
    for_each = var.team_role_boundary_arn != "" ? [1] : []
    content {
      sid    = "TeamRolesManage"
      effect = "Allow"
      actions = [
        "iam:GetRole",
        "iam:GetRolePolicy",
        "iam:ListRolePolicies",
        "iam:DeleteRolePolicy",
        "iam:DeleteRole",
        "iam:TagRole",
      ]
      resources = ["arn:aws:iam::${data.aws_caller_identity.current.account_id}:role/${var.project}/teams/*"]
    }
  }

  dynamic "statement" {
    for_each = var.team_role_boundary_arn != "" ? [1] : []
    content {
      sid       = "PassTeamRoles"
      effect    = "Allow"
      actions   = ["iam:PassRole"]
      resources = ["arn:aws:iam::${data.aws_caller_identity.current.account_id}:role/${var.project}/teams/*"]
      condition {
        test     = "StringEquals"
        variable = "iam:PassedToService"
        values   = ["bedrock-agentcore.amazonaws.com"]
      }
    }
  }

  # Organization page: users and group membership in the pool. Pool settings
  # themselves (UpdateUserPool, clients) are deliberately not granted.
  dynamic "statement" {
    for_each = var.user_pool_arn != "" ? [var.user_pool_arn] : []
    content {
      sid    = "CognitoOrgManagement"
      effect = "Allow"
      actions = [
        "cognito-idp:ListGroups",
        "cognito-idp:GetGroup",
        "cognito-idp:CreateGroup",
        "cognito-idp:UpdateGroup",
        "cognito-idp:DeleteGroup",
        "cognito-idp:ListUsersInGroup",
        "cognito-idp:AdminListGroupsForUser",
        "cognito-idp:AdminAddUserToGroup",
        "cognito-idp:AdminRemoveUserFromGroup",
        "cognito-idp:AdminCreateUser",
        "cognito-idp:AdminGetUser",
        "cognito-idp:AdminDeleteUser",
        "cognito-idp:AdminDisableUser",
        "cognito-idp:AdminEnableUser",
        "cognito-idp:AdminResetUserPassword",
        # Revokes refresh tokens when an admin disables, deletes or demotes a user,
        # so the user's existing sessions end instead of living until expiry.
        "cognito-idp:AdminUserGlobalSignOut",
      ]
      resources = [statement.value]
    }
  }

  # A Cedar policy whose statement names a gateway resource is "resource
  # scoped": CreatePolicy/UpdatePolicy then also authorise
  # ManageResourceScopedPolicy against that gateway (live 2026-10-10: the
  # engine grant alone left CreatePolicy with AccessDenied on the gateway ARN).
  dynamic "statement" {
    for_each = var.policy_engine_arn != "" && var.gateway_arn != "" ? [var.gateway_arn] : []
    content {
      sid       = "TeamCedarGatewayScope"
      effect    = "Allow"
      actions   = ["bedrock-agentcore:ManageResourceScopedPolicy"]
      resources = [statement.value]
    }
  }

  # Per-team Cedar policies on the gateway policy engine.
  dynamic "statement" {
    for_each = var.policy_engine_arn != "" ? [var.policy_engine_arn] : []
    content {
      sid    = "TeamCedarPolicies"
      effect = "Allow"
      actions = [
        "bedrock-agentcore:CreatePolicy",
        "bedrock-agentcore:UpdatePolicy",
        "bedrock-agentcore:DeletePolicy",
        "bedrock-agentcore:GetPolicy",
        "bedrock-agentcore:ListPolicies",
      ]
      resources = [statement.value, "${statement.value}/*"]
    }
  }
}

# A customer managed policy, not a second inline one: IAM's 10240-byte limit is
# the sum of all inline policies on the role, so splitting inline changed
# nothing (LimitExceeded again, 2026-10-10). Managed policies have their own
# 6144-character limit and do not count toward the inline total.
resource "aws_iam_policy" "task_org" {
  # A plain input, not a test on the three ARNs: those are module outputs that
  # are unknown at plan time on a fresh state, and `count` on an unknown value
  # fails with "Invalid count argument" (hit on a new-account rehearsal).
  count  = var.create_org_policy ? 1 : 0
  name   = "${var.project}-ecs-task-org-policy"
  policy = data.aws_iam_policy_document.task_org.json
}

resource "aws_iam_role_policy_attachment" "task_org" {
  count      = length(aws_iam_policy.task_org)
  role       = aws_iam_role.task.name
  policy_arn = aws_iam_policy.task_org[0].arn
}

# Keep the two scoped thread persistence grants outside the main inline policy,
# which approaches IAM's role-wide size limit on fully configured deployments.
data "aws_iam_policy_document" "task_thread_state" {
  statement {
    sid       = "RunLeaseFence"
    actions   = ["dynamodb:ConditionCheckItem"]
    resources = [var.runs_table_arn]
  }

  statement {
    sid       = "ThreadSnapshotVersions"
    actions   = ["s3:GetObjectVersion", "s3:DeleteObjectVersion"]
    resources = ["${var.artifacts_bucket_arn}/thread-state/*"]
  }
}

resource "aws_iam_policy" "task_thread_state" {
  name   = "${var.project}-ecs-task-thread-state"
  policy = data.aws_iam_policy_document.task_thread_state.json
}

resource "aws_iam_role_policy_attachment" "task_thread_state" {
  role       = aws_iam_role.task.name
  policy_arn = aws_iam_policy.task_thread_state.arn
}

resource "aws_iam_role_policy" "task" {
  name   = "${var.project}-ecs-task-policy"
  role   = aws_iam_role.task.id
  policy = data.aws_iam_policy_document.task.json
}

# App hosting. One managed policy, like task_org above, and only when
# enable_app_hosting. The server writes content and the host pointers and reads
# the signing key; it cannot change the distribution, its functions or its keys.
data "aws_iam_policy_document" "task_apps" {
  count = var.enable_app_hosting ? 1 : 0

  # Unpacked content, under sites/ only. The pages the distribution answers with
  # itself (__site/) are Terraform's.
  statement {
    sid    = "AppSiteContent"
    effect = "Allow"
    actions = [
      "s3:GetObject",
      "s3:PutObject",
      "s3:DeleteObject",
    ]
    resources = ["${var.app_hosting_site_bucket_arn}/sites/*"]
  }

  statement {
    sid       = "AppSiteContentList"
    effect    = "Allow"
    actions   = ["s3:ListBucket"]
    resources = [var.app_hosting_site_bucket_arn]

    condition {
      test     = "StringLike"
      variable = "s3:prefix"
      values   = ["sites/*"]
    }
  }

  # Which content each app host serves. Data-plane actions on this one store.
  statement {
    sid    = "AppHostPointers"
    effect = "Allow"
    actions = [
      "cloudfront-keyvaluestore:DescribeKeyValueStore",
      "cloudfront-keyvaluestore:GetKey",
      "cloudfront-keyvaluestore:ListKeys",
      "cloudfront-keyvaluestore:PutKey",
      "cloudfront-keyvaluestore:DeleteKey",
    ]
    resources = [var.app_hosting_kvs_arn]
  }

  # The key the server signs passes with.
  statement {
    sid       = "AppSigningKeyRead"
    effect    = "Allow"
    actions   = ["secretsmanager:GetSecretValue"]
    resources = [var.app_hosting_signing_secret_arn]
  }

  # Bundles: read to serve and check, write to upload, delete to move to deleted/.
  statement {
    sid    = "AppBundlesBucket"
    effect = "Allow"
    actions = [
      "s3:GetObject",
      "s3:PutObject",
      "s3:DeleteObject",
    ]
    resources = ["${var.app_hosting_bucket_arn}/*"]
  }

  statement {
    sid       = "AppBundlesBucketList"
    effect    = "Allow"
    actions   = ["s3:ListBucket"]
    resources = [var.app_hosting_bucket_arn]
  }

  # The picture on each app's card (services/app_thumbnailer.py): the uploaded
  # page is opened in an AgentCore Browser session, never in the server, and
  # photographed over the automation stream. The live-view stream (watching or
  # taking over a session) is not granted; nothing here needs it. Stored next
  # to the bundles under thumbs/, which AppBundlesBucket already covers.
  statement {
    sid    = "AppThumbnailBrowser"
    effect = "Allow"
    actions = [
      "bedrock-agentcore:StartBrowserSession",
      "bedrock-agentcore:StopBrowserSession",
      "bedrock-agentcore:ConnectBrowserAutomationStream",
    ]
    resources = [
      "arn:aws:bedrock-agentcore:${var.region}:aws:browser/aws.browser.v1",
      "arn:aws:bedrock-agentcore:${var.region}:${data.aws_caller_identity.current.account_id}:browser/aws.browser.v1",
    ]
  }

  # The records. The server calls GetItem, PutItem, DeleteItem and Scan, and never
  # Query or UpdateItem, so neither is granted. DescribeTable is for the startup check.
  statement {
    sid    = "AppsTable"
    effect = "Allow"
    actions = [
      "dynamodb:DescribeTable",
      "dynamodb:GetItem",
      "dynamodb:PutItem",
      "dynamodb:DeleteItem",
      "dynamodb:Scan",
    ]
    resources = [var.app_hosting_table_arn]
  }
}

# The team-membership read behind each pass (ListUsersInGroup on the pool) is
# already in task_org above: CognitoOrgManagement.

# The server may update and delete gateways because knowledge gateways are its
# to manage, and those carry no naming rule a resource ARN could match. The
# gateways it must never rewrite are named instead: an UpdateGateway on one of
# them could take the identity gate (or the policy engine) off it. A managed
# policy of its own: the inline task policy is close to IAM's 10,240-byte limit.
data "aws_iam_policy_document" "task_gateway_guard" {
  statement {
    sid    = "ProtectPlatformGateways"
    effect = "Deny"
    actions = [
      "bedrock-agentcore:UpdateGateway",
      "bedrock-agentcore:DeleteGateway",
    ]
    resources = concat(
      var.gateway_arn != "" ? [var.gateway_arn] : [],
      [for id in var.protected_gateway_ids :
      "arn:aws:bedrock-agentcore:${var.region}:${data.aws_caller_identity.current.account_id}:gateway/${id}"],
    )
  }
}

resource "aws_iam_policy" "task_gateway_guard" {
  count  = var.protect_platform_gateways ? 1 : 0
  name   = "${var.project}-ecs-task-gateway-guard"
  policy = data.aws_iam_policy_document.task_gateway_guard.json
}

resource "aws_iam_role_policy_attachment" "task_gateway_guard" {
  count      = var.protect_platform_gateways ? 1 : 0
  role       = aws_iam_role.task.name
  policy_arn = aws_iam_policy.task_gateway_guard[0].arn
}

resource "aws_iam_policy" "task_apps" {
  count  = var.enable_app_hosting ? 1 : 0
  name   = "${var.project}-ecs-task-apps-policy"
  policy = data.aws_iam_policy_document.task_apps[0].json
}

resource "aws_iam_role_policy_attachment" "task_apps" {
  count      = var.enable_app_hosting ? 1 : 0
  role       = aws_iam_role.task.name
  policy_arn = aws_iam_policy.task_apps[0].arn
}

data "aws_iam_policy_document" "task_llm_endpoints" {
  # LLM endpoints (services/llm_endpoint_service.py): an admin registers a
  # LiteLLM proxy or LLM gateway with its API key, and the server stores the key
  # as an AgentCore Identity API key credential provider named `<project>-llm-*`.
  # AgentCore keeps the key in a Secrets Manager secret it creates with the
  # caller's credentials, hence the secret actions on the same prefix. Listing
  # cannot be scoped; the server filters by prefix and tags.
  #
  # A managed policy of its own: the role's inline policy is at IAM's
  # 10,240-byte aggregate limit (PutRolePolicy LimitExceeded, bap 2026-12-12).
  statement {
    sid    = "LlmEndpointKeys"
    effect = "Allow"
    actions = [
      "bedrock-agentcore:CreateApiKeyCredentialProvider",
      "bedrock-agentcore:GetApiKeyCredentialProvider",
      "bedrock-agentcore:UpdateApiKeyCredentialProvider",
      "bedrock-agentcore:DeleteApiKeyCredentialProvider",
      "bedrock-agentcore:CreateTokenVault",
      "bedrock-agentcore:GetTokenVault",
    ]
    resources = [
      "arn:aws:bedrock-agentcore:${var.region}:${data.aws_caller_identity.current.account_id}:token-vault/default",
      "arn:aws:bedrock-agentcore:${var.region}:${data.aws_caller_identity.current.account_id}:token-vault/default/apikeycredentialprovider/${var.project}-llm-*",
    ]
  }

  statement {
    sid       = "LlmEndpointKeysList"
    effect    = "Allow"
    actions   = ["bedrock-agentcore:ListApiKeyCredentialProviders"]
    resources = ["*"]
  }

  statement {
    sid    = "LlmEndpointKeySecrets"
    effect = "Allow"
    actions = [
      "secretsmanager:CreateSecret",
      "secretsmanager:PutSecretValue",
      "secretsmanager:UpdateSecret",
      "secretsmanager:DeleteSecret",
      "secretsmanager:DescribeSecret",
      "secretsmanager:TagResource",
    ]
    resources = ["arn:aws:secretsmanager:${var.region}:${data.aws_caller_identity.current.account_id}:secret:bedrock-agentcore-identity!default/apikey/${var.project}-llm-*"]
  }
}

resource "aws_iam_policy" "task_llm_endpoints" {
  name   = "${var.project}-ecs-task-llm-endpoints-policy"
  policy = data.aws_iam_policy_document.task_llm_endpoints.json
}

resource "aws_iam_role_policy_attachment" "task_llm_endpoints" {
  role       = aws_iam_role.task.name
  policy_arn = aws_iam_policy.task_llm_endpoints.arn
}
