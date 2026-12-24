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

  # No sensitive-information (PII) policy on purpose. ANONYMIZE masks only the
  # model's output, never the input (verified: an input with an email returns
  # action=NONE), so it cannot protect the prompt — and on the output it rewrites
  # every person name it sees, including the assistant's own ("저는 {NAME}이며…"),
  # which is noise, not safety. Content filters are the safety layer here.

  dynamic "cross_region_config" {
    for_each = var.tier == "STANDARD" ? [local.guardrail_profile] : []
    content {
      guardrail_profile_identifier = cross_region_config.value
    }
  }
}

# Standard routes evaluation within the region's geography, through the
# guardrail profile of that geography; Classic stays in the region and takes none.
data "aws_caller_identity" "current" {}
data "aws_partition" "current" {}

locals {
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
