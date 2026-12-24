import { Badge, StatusDot, type BadgeVariant } from "@/components/ui/badge";

// Tone names come from orgTable.mjs / teamBudget.mjs; each maps to a semantic badge tone.
const TONE: Record<string, BadgeVariant> = {
  ok: "success",
  warn: "warning",
  error: "destructive",
  blocked: "destructive",
  muted: "outline",
};

/** A status word with one of four tones; the tone names come from orgTable.mjs. */
export function ToneBadge({ label, tone }: { label: string; tone: string }) {
  const variant = TONE[tone] ?? "outline";
  // The dot carries the tone; the word is grey unless it needs attention.
  return (
    <Badge shape="chip" variant={variant}>
      <StatusDot variant={variant} />
      {label}
    </Badge>
  );
}

// Text inks for the rail's flag word: the word itself is the signal there, so it wears the tone.
const WORD: Record<string, string> = {
  warn: "text-warning",
  error: "text-destructive",
  blocked: "text-destructive",
};

/** A short flag word in its tone's ink, for the team rail where a badge would not fit. */
export function ToneWord({ label, tone, title }: { label: string; tone: string; title?: string }) {
  return <span title={title} className={`text-xxs font-medium ${WORD[tone] ?? "text-muted-foreground"}`}>{label}</span>;
}

/**
 * The same tone as a bare dot, for places where the word is said elsewhere —
 * the team rail, whose table on the right already spells the status out.
 * The word stays on hover and for screen readers.
 */
export function ToneDot({ label, tone }: { label: string; tone: string }) {
  const variant = TONE[tone] ?? "outline";
  return (
    <span title={label} className="inline-flex size-4 items-center justify-center">
      <StatusDot variant={variant} className="size-2" />
      <span className="sr-only">{label}</span>
    </span>
  );
}
