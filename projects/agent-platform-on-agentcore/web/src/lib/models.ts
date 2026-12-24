/**
 * Bedrock model catalog, used when composing or editing a harness.
 *
 * The harness definition owns its default model. Per-thread overrides in the
 * chat do NOT use this list: they offer the server's allow-list
 * (GET /api/config → allowedModels), which is what a turn is accepted with.
 */

export interface BedrockModel {
  id: string;
  label: string;
  provider: string;
  /** Superseded by a newer model of the same line: kept so saved ids still have a name, not offered for new picks. */
  legacy?: boolean;
}

/** The models a picker offers: the current ones, plus any already picked (an older or uncatalogued id stays visible and removable). */
export function pickableModels(picked: string[]): BedrockModel[] {
  const known = BEDROCK_MODELS.filter((m) => !m.legacy || picked.includes(m.id));
  const extra = picked.filter((id) => !BEDROCK_MODELS.some((m) => m.id === id)).map((id) => ({ id, label: id, provider: "" }));
  return [...known, ...extra];
}

export const BEDROCK_MODELS: BedrockModel[] = [
  {
    id: "global.anthropic.claude-sonnet-5-5",
    label: "Claude Sonnet 5.5",
    provider: "Anthropic",
  },
  {
    id: "global.anthropic.claude-opus-5-5",
    label: "Claude Opus 5.5",
    provider: "Anthropic",
  },
  {
    id: "global.anthropic.claude-opus-5",
    label: "Claude Opus 5",
    provider: "Anthropic",
    legacy: true,
  },
  {
    id: "global.anthropic.claude-opus-4-8",
    label: "Claude Opus 4.8",
    provider: "Anthropic",
    legacy: true,
  },
  {
    id: "global.anthropic.claude-sonnet-5",
    label: "Claude Sonnet 5",
    provider: "Anthropic",
    legacy: true,
  },
  {
    id: "global.anthropic.claude-sonnet-4-6",
    label: "Claude Sonnet 4.6",
    provider: "Anthropic",
    legacy: true,
  },
  {
    id: "global.anthropic.claude-haiku-5-5",
    label: "Claude Haiku 5.5",
    provider: "Anthropic",
  },
  { id: "global.openai.gpt-6.2-astra", label: "GPT-6.2 Astra", provider: "OpenAI" },
  { id: "global.openai.gpt-6.2-sol", label: "GPT-6.2 Sol", provider: "OpenAI" },
  { id: "global.openai.gpt-6.1-terra", label: "GPT-6.1 Terra", provider: "OpenAI" },
  { id: "global.openai.gpt-6-luna", label: "GPT-6 Luna", provider: "OpenAI" },
  {
    id: "global.openai.gpt-5.6-sol",
    label: "GPT-5.6 Sol",
    provider: "OpenAI",
    legacy: true,
  },
  {
    id: "global.openai.gpt-5.6-terra",
    label: "GPT-5.6 Terra",
    provider: "OpenAI",
    legacy: true,
  },
  {
    id: "global.openai.gpt-5.6-luna",
    label: "GPT-5.6 Luna",
    provider: "OpenAI",
    legacy: true,
  },
  {
    id: "qwen.qwen3-next-80b-a3b",
    label: "Qwen3 Next 80B A3B",
    provider: "Qwen",
  },
  {
    id: "qwen.qwen3-vl-235b-a22b",
    label: "Qwen3 VL 235B A22B",
    provider: "Qwen",
  },
  {
    id: "qwen.qwen3-coder-next",
    label: "Qwen3 Coder Next",
    provider: "Qwen",
  },
  { id: "global.xai.grok-4.6", label: "Grok 4.6", provider: "xAI" },
  { id: "google.gemma-3-27b-it", label: "Gemma 3 27B", provider: "Google" },
  { id: "google.gemma-3-12b-it", label: "Gemma 3 12B", provider: "Google" },
  {
    id: "moonshotai.kimi-k2.5",
    label: "Kimi K2.5",
    provider: "Moonshot",
  },
];
