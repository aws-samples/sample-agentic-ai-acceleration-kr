"use client";

import { CircleCheck, TriangleExclamationPoint, CircleX } from "lucide-react";
import React from "react";

import type { Verification } from "@/app/types/types";
import { cn } from "@/lib/utils";
import { describeVerification, verdictLabel } from "./verificationText.mjs";

/**
 * How the agent checked the numbers it just gave.
 *
 * When a question turns on an exact figure the agent writes several candidate
 * queries, executes each, and adopts the result most of them return. Agreement
 * below 1 means the candidates disagreed — the answer is the majority's, but the
 * figure deserves a second look. Surfacing that is the difference between a number
 * a reader has to trust and one they can weigh.
 *
 * The server adds a second kind: when an answer used a knowledge base, it is
 * compared with the text that was retrieved, and the note says whether the
 * documents support it (verificationText.mjs has the wording of both).
 *
 * Advisory, never a gate: the answer has already streamed and this does not
 * retract it. So the note is deliberately quiet — one line, muted, below the
 * answer — rather than a warning banner that would cry wolf on a PASS.
 */
const VERDICTS = {
  PASS: {
    Icon: CircleCheck,
    tone: "text-success",
    label: "검증됨",
  },
  WARN: {
    Icon: TriangleExclamationPoint,
    tone: "text-warning",
    label: "검증 주의",
  },
  FAIL: {
    Icon: CircleX,
    tone: "text-destructive",
    label: "검증 실패",
  },
} as const;

interface Props {
  verification: Verification;
  className?: string;
}

export const VerificationNote = React.memo<Props>(function VerificationNote({
  verification,
  className,
}) {
  const verdict = (verification.verdict || "").toUpperCase();
  // An unrecognised verdict is shown as-is rather than dropped: the runtime may
  // add one, and a silent omission would hide a real signal.
  const style = VERDICTS[verdict as keyof typeof VERDICTS];
  const Icon = style?.Icon ?? CircleCheck;

  return (
    <div
      className={cn(
        "flex items-start gap-2 rounded-md border border-border bg-muted/40 px-2.5 py-2",
        className
      )}
    >
      <Icon
        className={cn("mt-px size-3.5 shrink-0", style?.tone ?? "text-muted-foreground")}
        aria-hidden
      />
      <p className="text-xxs leading-relaxed text-muted-foreground">
        {/* The label, not the colour, carries the verdict — the icon is a
            reinforcement, so this reads correctly in monochrome too. */}
        <span className="font-medium text-foreground">
          {verdictLabel(verification) ?? style?.label ?? verdict ?? "검증"}
        </span>
        {describeVerification(verification)}
      </p>
    </div>
  );
});
