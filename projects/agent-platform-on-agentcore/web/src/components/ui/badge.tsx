import * as React from "react";
import { cva, type VariantProps } from "class-variance-authority";

import { cn } from "@/lib/utils";

/**
 * Badges are metadata, not decoration.
 *
 * The row under a card title mixes several genuinely different kinds of fact,
 * and rendering them all as identically-shaped pills made the row read as
 * undifferentiated noise. `shape` encodes what kind of thing a badge is;
 * `variant` only chooses its tone:
 *
 *   code   — a fixed taxonomy value (A2A, MCP, AGENT_SKILLS). A grey plate
 *            marks it as an identifier; it stays in the UI face, since a
 *            monospace fallback read as a stray typewriter word. Pass
 *            `font-mono` for real code identifiers such as tool names.
 *   chip   — a lifecycle status (Approved, Ready, Create failed). A hairline
 *            pill; the caller adds the leading StatusDot that carries colour.
 *   tag    — a capability or flag the thing has (Harness, 공용). A neutral
 *            hairline pill; a toned one (success / warning / destructive)
 *            leads with its dot.
 *   count  — a bare number or version. Tabular, no chrome at all.
 */
const badgeVariants = cva(
  "inline-flex shrink-0 items-center whitespace-nowrap [&_svg]:size-3 [&_svg]:shrink-0",
  {
    variants: {
      shape: {
        code: "gap-1 rounded-xs bg-muted px-1.5 py-px text-xxs font-medium tabular-nums tracking-normal text-muted-foreground",
        // A hairline pill with a bright leading dot, the way Linear marks a
        // status: the dot carries the colour, the word stays readable ink.
        chip: "gap-1.5 rounded-full border border-border bg-card px-2 py-0.5 text-xxs font-medium",
        tag: "gap-1.5 rounded-full border border-border px-2 py-0.5 text-xxs font-medium",
        count: "gap-1 text-xxs tabular-nums",
      },
      variant: {
        default: "",
        secondary: "",
        outline: "",
        success: "",
        warning: "",
        destructive: "",
        info: "",
      },
    },
    /*
     * Colour lives only in the dot. Tinted fills and coloured words read as
     * loud and dated next to the rest of the UI, so every badge keeps neutral
     * ink on a hairline; what needs attention is marked by its dot and a
     * heavier, darker word, not by paint. `code` is always neutral — a type is
     * not good or bad.
     */
    compoundVariants: [
      { shape: "chip", variant: ["default", "secondary", "outline", "success", "info"], class: "text-foreground/75" },
      { shape: "chip", variant: ["warning", "destructive"], class: "font-semibold text-foreground" },

      { shape: "tag", variant: ["default", "secondary", "outline", "info"], class: "text-foreground/75" },
      { shape: "tag", variant: "success", class: "text-foreground/75" },
      { shape: "tag", variant: ["warning", "destructive"], class: "font-semibold text-foreground" },

      { shape: "count", variant: ["default", "secondary", "outline", "success", "info"], class: "text-muted-foreground" },
      { shape: "count", variant: ["warning", "destructive"], class: "font-semibold text-foreground" },
    ],
    defaultVariants: {
      shape: "chip",
      variant: "outline",
    },
  }
);

type BadgeVariant = NonNullable<VariantProps<typeof badgeVariants>["variant"]>;
type BadgeShape = NonNullable<VariantProps<typeof badgeVariants>["shape"]>;

export interface BadgeProps
  extends React.HTMLAttributes<HTMLDivElement>,
    VariantProps<typeof badgeVariants> {}

// A tag whose tone means something gets the tone's dot, since the word itself
// no longer carries colour.
const TONED_TAG = new Set<BadgeVariant>(["success", "warning", "destructive"]);

function Badge({ className, variant, shape, children, ...props }: BadgeProps) {
  return (
    <div
      className={cn(badgeVariants({ variant, shape }), className)}
      {...props}
    >
      {shape === "tag" && variant && TONED_TAG.has(variant) && (
        <StatusDot variant={variant} />
      )}
      {children}
    </div>
  );
}

/**
 * Maps a backend lifecycle status to a badge tone.
 *
 * Registry records, harnesses and knowledge bases all report overlapping status
 * vocabularies, and each page used to carry its own copy of this returning
 * hardcoded pastel pairs. One table keeps them consistent — and means a new
 * status only has to be classified once.
 */
export function statusVariant(status?: string | null): BadgeVariant {
  switch ((status || "").toUpperCase()) {
    case "READY":
    case "APPROVED":
    case "TEXT_INDEXED":
    case "INDEXED":
      return "success";
    case "PENDING_APPROVAL":
    case "CREATING":
    case "UPDATING":
    case "PENDING":
    case "INDEXING":
      return "warning";
    case "REJECTED":
    case "CREATE_FAILED":
    case "UPDATE_FAILED":
    case "DELETE_FAILED":
    case "FAILED":
      return "destructive";
    case "DEPRECATED":
    case "NOT_FOUND":
      return "secondary";
    default:
      return "info";
  }
}

/**
 * The status the API returns, as a short Korean label.
 *
 * The APIs speak SCREAMING_SNAKE_CASE; printing that verbatim was both the
 * loudest and the widest thing in a row, and the rest of the console is in
 * Korean. Known values get a fixed label; anything new falls back to a
 * sentence-cased form of the raw value. StatusBadge keeps the raw value in a
 * `title` tooltip, which is what a bug report needs to quote.
 */
const STATUS_LABELS: Record<string, string> = {
  READY: "준비됨",
  APPROVED: "승인됨",
  TEXT_INDEXED: "색인 완료",
  INDEXED: "색인 완료",
  PENDING_APPROVAL: "승인 대기",
  CREATING: "생성 중",
  UPDATING: "업데이트 중",
  PENDING: "대기 중",
  INDEXING: "색인 중",
  REJECTED: "반려됨",
  CREATE_FAILED: "생성 실패",
  UPDATE_FAILED: "업데이트 실패",
  DELETE_FAILED: "삭제 실패",
  FAILED: "실패",
  DEPRECATED: "사용 중단",
  NOT_FOUND: "찾을 수 없음",
  DELETING: "삭제 중",
  DRAFT: "초안",
};

export function humanizeStatus(status: string): string {
  const known = STATUS_LABELS[status.toUpperCase()];
  if (known) return known;
  const words = status.replace(/_/g, " ").trim().toLowerCase();
  return words.charAt(0).toUpperCase() + words.slice(1);
}

/** A dot echoing the status colour, for use inside a status chip. */
export function StatusDot({
  variant,
  className,
}: {
  variant: BadgeVariant;
  className?: string;
}) {
  const tone: Record<BadgeVariant, string> = {
    default: "bg-dot-info",
    secondary: "bg-neutral-400",
    outline: "bg-neutral-400",
    success: "bg-dot-success",
    warning: "bg-dot-warning",
    destructive: "bg-dot-destructive",
    info: "bg-dot-info",
  };
  return (
    <span
      aria-hidden
      className={cn("size-1.5 shrink-0 rounded-full", tone[variant], className)}
    />
  );
}

export { Badge, badgeVariants };
export type { BadgeVariant, BadgeShape };
