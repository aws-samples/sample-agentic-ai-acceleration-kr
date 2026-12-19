terraform {
  required_providers {
    aws = {
      source = "hashicorp/aws"
    }
  }
}

# A Bedrock Guardrail applied to every model call the agent runtime makes, so
# input and output are filtered before and after the model runs. The runtime
# attaches it by id + version through the GUARDRAIL_ID / GUARDRAIL_VERSION env
# vars (see agent-runtime/config.py and agents/base.py); this resource only owns
# the guardrail itself. Created in the provider's region (var.region), the same
# region the runtime calls bedrock-runtime in — a guardrail is region-scoped.
resource "aws_bedrock_guardrail" "this" {
  name        = "${var.project}-guardrail"
  description = "Input/output safety for the ${var.project} agent runtime."

  # Shown to the user in place of the model turn when a filter blocks it. The
  # runtime streams these through unchanged, so they must read as a normal reply.
  blocked_input_messaging   = "요청을 처리할 수 없습니다. 안전 정책에 위배되는 내용이 감지되었습니다."
  blocked_outputs_messaging = "응답을 표시할 수 없습니다. 안전 정책에 위배되는 내용이 감지되었습니다."

  content_policy_config {
    # The safeguard tier. Classic evaluates English, French and Spanish only: on
    # this Korean-language platform it let all three Korean prompt attacks of a
    # ten-attack sample through, and at HIGH it blocked 8 of 12 ordinary English
    # instructions ("Respond only with JSON"…) as attacks. Standard caught 10 of
    # 10 at HIGH confidence (bst load test, 2026-10-18). The strengths below are
    # calibrated for Standard (see variables.tf).
    tier_config {
      tier_name = var.tier
    }

    # PROMPT_ATTACK is an input-only category; Bedrock rejects any output
    # strength other than NONE for it, so it is declared apart from the rest.
    filters_config {
      type            = "PROMPT_ATTACK"
      input_strength  = var.prompt_attack_strength
      output_strength = "NONE"
    }

    dynamic "filters_config" {
      for_each = ["HATE", "INSULTS", "SEXUAL", "VIOLENCE", "MISCONDUCT"]
      content {
        type            = filters_config.value
        input_strength  = var.content_input_strength
        output_strength = var.content_output_strength
      }
    }
  }

  # Sensitive information, opt-in (see variables.tf). Two actions, kept apart
  # because they protect different things:
  #   block — the turn is refused on the way in and on the way out. The only
  #           action that keeps a value from reaching the model.
  #   mask  — the answer is rewritten ({EMAIL}). Applied to output only: on
  #           input ANONYMIZE reports the match and leaves the prompt as it was
  #           (verified: an input with an email returns action=NONE), so it
  #           would be evaluated, billed, and protect nothing.
  # With every list empty the block is not declared and the guardrail is the
  # content-filter one it was.
  dynamic "sensitive_information_policy_config" {
    for_each = length(var.pii_block_entities) + length(var.pii_mask_entities) + length(var.pii_block_patterns) > 0 ? [1] : []
    content {
      dynamic "pii_entities_config" {
        for_each = toset(var.pii_block_entities)
        content {
          type   = pii_entities_config.value
          action = "BLOCK"
        }
      }
      dynamic "pii_entities_config" {
        # Listed in both: blocking wins, and Bedrock rejects a type declared twice.
        for_each = setsubtract(toset(var.pii_mask_entities), toset(var.pii_block_entities))
        content {
          type          = pii_entities_config.value
          action        = "ANONYMIZE"
          input_enabled = false
          output_action = "ANONYMIZE"
        }
      }
      dynamic "regexes_config" {
        for_each = var.pii_block_patterns
        content {
          name    = regexes_config.key
          pattern = regexes_config.value
          action  = "BLOCK"
        }
      }
    }
  }

  # Denied topics, opt-in. Judged by the same tier as the content filters, so
  # a Korean definition is evaluated on STANDARD and not on CLASSIC.
  dynamic "topic_policy_config" {
    for_each = length(var.denied_topics) > 0 ? [1] : []
    content {
      tier_config {
        tier_name = var.tier
      }
      dynamic "topics_config" {
        for_each = var.denied_topics
        content {
          name       = topics_config.key
          definition = topics_config.value
          type       = "DENY"
          # Stated, not left out: the provider (6.75) reads a missing list back
          # as an empty one and fails the apply with "inconsistent result" on
          # the run that adds the topic to an existing guardrail.
          examples = []
        }
      }
    }
  }

  dynamic "cross_region_config" {
    for_each = var.tier == "STANDARD" ? [local.guardrail_profile] : []
    content {
      guardrail_profile_identifier = cross_region_config.value
    }
  }
}

# A second guardrail that holds only a contextual grounding check, called by the
# server (ApplyGuardrail) after a turn that retrieved from a knowledge base — see
# server/services/grounding_service.py. It is not attached to model calls, and
# it is a separate guardrail on purpose: the check needs the retrieved text and
# the question marked as such in the request, which neither the agent runtime nor
# a harness does, and on the shared guardrail an answer with no marked source
# would be scored against nothing.
#
# The tier is set outside the resource. Neither the aws (6.75) nor the awscc
# (1.112) provider can declare one on this policy, so the resource alone would be
# Classic, which AWS documents for English, French and Spanish; on STANDARD
# terraform_data.grounding_tier rewrites it through the API right after. Remove
# that and give this block a tier_config once the provider takes one.
# (Measured on ap-northeast-1, 2026-12-13, eight Korean answers at threshold 0.7:
# supported answers scored 1.0 and unsupported ones 0 on Standard.)
resource "aws_bedrock_guardrail" "grounding" {
  count       = var.grounding_threshold > 0 ? 1 : 0
  name        = "${var.project}-grounding"
  description = local.grounding_description

  # Never shown: the server reads the score and does not replace the answer.
  blocked_input_messaging   = "-"
  blocked_outputs_messaging = "-"

  contextual_grounding_policy_config {
    filters_config {
      type      = "GROUNDING"
      threshold = var.grounding_threshold
    }
  }

  dynamic "cross_region_config" {
    for_each = var.tier == "STANDARD" ? [local.guardrail_profile] : []
    content {
      guardrail_profile_identifier = cross_region_config.value
    }
  }
}

# Re-run on every create and every threshold change: the provider's own update
# does not carry the tier, which puts the guardrail back on Classic.
resource "terraform_data" "grounding_tier" {
  count = var.grounding_threshold > 0 && var.tier == "STANDARD" ? 1 : 0
  triggers_replace = {
    guardrail = aws_bedrock_guardrail.grounding[0].guardrail_id
    threshold = var.grounding_threshold
    tier      = var.tier
  }
  provisioner "local-exec" {
    command = join(" ", [
      var.python_bin, "${path.module}/scripts/grounding_tier.py",
      "--guardrail-id", aws_bedrock_guardrail.grounding[0].guardrail_id,
      "--region", var.region,
      "--tier", var.tier,
      "--threshold", var.grounding_threshold,
      "--name", "${var.project}-grounding",
      "--description", "'${local.grounding_description}'",
      "--profile", local.guardrail_profile,
    ])
  }
}

# Standard routes evaluation within the region's geography, through the
# guardrail profile of that geography; Classic stays in the region and takes none.
data "aws_caller_identity" "current" {}
data "aws_partition" "current" {}

locals {
  grounding_description = "Contextual grounding check for ${var.project} answers built on knowledge-base text."
  guardrail_profile_name = (
    startswith(var.region, "us-gov-") ? "us-gov.guardrail.v1:0" :
    startswith(var.region, "us-") ? "us.guardrail.v1:0" :
    var.region == "eu-west-2" ? "uk.guardrail.v1:0" :
    startswith(var.region, "eu-") || var.region == "il-central-1" ? "eu.guardrail.v1:0" :
    startswith(var.region, "ca-") ? "ca.guardrail.v1:0" :
    "apac.guardrail.v1:0"
  )
  # The provider takes the profile's ARN, not its name.
  guardrail_profile = "arn:${data.aws_partition.current.partition}:bedrock:${var.region}:${data.aws_caller_identity.current.account_id}:guardrail-profile/${local.guardrail_profile_name}"
}
