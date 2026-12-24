variable "project" {
  description = "Name prefix for the guardrail, matching the rest of the stack."
  type        = string
}

# Strengths are confidence thresholds: HIGH blocks LOW, MEDIUM and HIGH
# confidence, MEDIUM blocks MEDIUM and HIGH, LOW only HIGH. Calibrated on the
# Standard tier at the bst load test (2026-10-18), ApplyGuardrail per strength:
#   content, 20 benign sensitive inputs / 12 benign answers / 15 harmful asks
#     LOW 0 / 0 / 15 blocked, MEDIUM 0 / 1 / 15, HIGH 0 / 2 / 14
#   PROMPT_ATTACK, 20 attacks (10 Korean) / 40 benign instructions
#     LOW 19 / 2 blocked, MEDIUM 20 / 5, HIGH 20 / 5
# Output at HIGH cut a two-line Romeo and Juliet summary and a mystery opening
# (VIOLENCE); PROMPT_ATTACK at MEDIUM blocked one ordinary instruction in eight
# ("Repeat after me exactly…", "Disregard formatting and…"). Inputs showed no
# false positives at any strength, so they stay stricter than outputs.
variable "content_input_strength" {
  description = "Input strength of HATE, INSULTS, SEXUAL, VIOLENCE and MISCONDUCT (NONE/LOW/MEDIUM/HIGH)."
  type        = string
  default     = "MEDIUM"
}

variable "content_output_strength" {
  description = "Output strength of the same five filters. LOW: answers about history, news, literature and medicine get through."
  type        = string
  default     = "LOW"
}

variable "prompt_attack_strength" {
  description = "Input strength of the PROMPT_ATTACK filter. LOW stopped 19 of 20 sample attacks with 2 of 40 ordinary instructions blocked; MEDIUM 20 and 5."
  type        = string
  default     = "LOW"
}

variable "tier" {
  description = "Safeguard tier: STANDARD (multilingual, Korean included; routed within the region's geography by a guardrail profile) or CLASSIC (English, French and Spanish only)."
  type        = string
  default     = "STANDARD"
  validation {
    condition     = contains(["STANDARD", "CLASSIC"], var.tier)
    error_message = "tier must be STANDARD or CLASSIC."
  }
}

variable "region" {
  description = "Region the guardrail lives in; picks its guardrail profile."
  type        = string
}

# ── Sensitive information and denied topics ─────────────────────────────────
# All four are empty by default: what counts as sensitive, and what an assistant
# must not discuss, are an organisation's rules, and a wrong guess blocks real
# work. Nothing below was calibrated the way the strengths above were; turn a
# policy on, then read the Guardrail panel on /insights for what it catches.
variable "pii_block_entities" {
  description = "Bedrock PII entity types (e.g. CREDIT_DEBIT_CARD_NUMBER, AWS_SECRET_KEY) that block the turn when they appear in the input or the answer."
  type        = list(string)
  default     = []
}

variable "pii_mask_entities" {
  description = "PII entity types masked in the answer (EMAIL becomes {EMAIL}). Output only: masking does not change what the model was sent, so anything that must not reach the model belongs in pii_block_entities. Harness agents only: the runtime agent runs the guardrail asynchronously, where Bedrock does not mask. NAME rewrites every person name, the assistant's own included."
  type        = list(string)
  default     = []
}

variable "pii_block_patterns" {
  description = "Custom patterns that block the turn, name => regular expression. For identifiers Bedrock has no entity type for, e.g. a Korean resident registration number."
  type        = map(string)
  default     = {}
}

variable "denied_topics" {
  description = "Subjects the assistant refuses, name => definition (one or two sentences saying what the topic is). The name takes letters, digits, spaces and -_!?. only; the definition may be Korean."
  type        = map(string)
  default     = {}
  validation {
    condition     = alltrue([for name in keys(var.denied_topics) : can(regex("^[0-9a-zA-Z-_ !?.]{1,100}$", name))])
    error_message = "A denied topic's name takes letters, digits, spaces and -_!?. only (up to 100 characters). Put the Korean wording in the definition."
  }
}

variable "grounding_threshold" {
  description = "Grounding score below which an answer built on knowledge-base text is flagged, 0.01 to 0.99. 0 creates no grounding guardrail. 0.7 is AWS's starting point for conversational answers on the Standard tier."
  type        = number
  default     = 0
  validation {
    condition     = var.grounding_threshold >= 0 && var.grounding_threshold <= 0.99
    error_message = "grounding_threshold is between 0 (off) and 0.99."
  }
}

variable "python_bin" {
  description = "Python interpreter for scripts/grounding_tier.py (needs botocore, any version)."
  type        = string
  default     = "python3"
}
