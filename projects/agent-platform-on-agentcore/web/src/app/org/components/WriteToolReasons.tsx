"use client";

import { Input } from "@/components/ui/input";
import type { ToolReason } from "@/lib/org";
import { shortTool } from "../orgTable.mjs";
import { ToneBadge } from "./ToneBadge";

/** Server MIN_TOOL_REASON: a reason shorter than this (after trimming) is refused. */
const MIN_REASON = 10;

/**
 * A reason per selected write tool. Typed text wins over the stored reason;
 * a tool with neither (or one too short) wears "사유 필요". Used by the team
 * settings and the new-team dialog, which pass `stored` only when editing.
 */
export function WriteToolReasons({ tools, typed, stored, onChange }: {
  tools: string[];
  typed: Record<string, string>;
  stored?: Record<string, ToolReason>;
  onChange: (tool: string, text: string) => void;
}) {
  if (tools.length === 0) return null;
  return (
    <ul className="grid gap-1.5 rounded-md border p-2">
      {tools.map((t) => {
        const text = typed[t] ?? stored?.[t]?.reason ?? "";
        return (
          <li key={t} className="grid grid-cols-[10rem_minmax(0,1fr)] items-center gap-2">
            <span className="flex items-center gap-1.5 text-xxs" title={t}>{shortTool(t)}<ToneBadge label="쓰기" tone="muted" /></span>
            <span className="flex items-center gap-1.5">
              <Input className="h-7 text-xxs" aria-label={`${shortTool(t)} 사유`} placeholder="이 팀이 필요한 이유 (10자 이상)" value={text}
                onChange={(e) => onChange(t, e.target.value)} />
              {text.trim().length < MIN_REASON && <span className="shrink-0"><ToneBadge label="사유 필요" tone="warn" /></span>}
            </span>
          </li>
        );
      })}
    </ul>
  );
}
