"use client";

import { ChevronDown, TriangleExclamationPoint } from "lucide-react";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { driftTitle } from "../orgTable.mjs";
import type { DriftItem } from "@/lib/org";
import { deleteOrgTeam, fetchGatewayTools, provisionOrgTeam, updateToolAttributes } from "@/lib/org";
import { reapplyTarget } from "../toolGrants.mjs";

const ACTION_LABEL: Record<string, string> = {
  register: "등록",
  retry: "재시도",
  cleanup: "정리",
  recreate_group: "그룹 재생성",
  retry_delete: "삭제 재시도",
  reapply: "다시 적용",
};

/**
 * What the console and the table disagree on. Rendered only when
 * there is something, and folded to one line until opened: it sits above
 * every view of the directory, and a full list there pushed the pick down; each line carries the one or two actions the server
 * offers for it. "정리" deletes the row (and anything left of the role/policies).
 * For a team written from outside the server, "정리" drops the row only.
 */
export function DriftBand({ items, onChanged }: { items: DriftItem[]; onChanged: () => void }) {
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [open, setOpen] = useState(false);
  if (items.length === 0) return null;

  const run = async (item: DriftItem, action: string) => {
    setBusy(`${item.team}:${action}`);
    setError(null);
    try {
      if (action === "register" || action === "retry" || action === "recreate_group") {
        await provisionOrgTeam(item.team);
      } else if (action === "cleanup") {
        if (!window.confirm(`팀 ${item.team} 의 행과 남은 역할·정책을 지웁니다. 계속할까요?`)) return;
        await deleteOrgTeam(item.team);
      } else if (action === "retry_delete") {
        await deleteOrgTeam(item.team);
      } else if (action === "reapply") {
        // The server rewrites the whole platform forbid policy on any tool save,
        // so saving one tool with the marks it already has re-syncs it.
        const target = reapplyTarget(await fetchGatewayTools());
        if (!target) throw new Error("게이트웨이에 도구가 없어 다시 적용할 수 없습니다.");
        await updateToolAttributes(target.tool, { write: target.write, team_only: target.team_only });
      }
      onChanged();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="rounded-lg border border-warning/30 bg-warning/[0.05] px-3 py-2">
      <button type="button" onClick={() => setOpen(!open)} aria-expanded={open}
        className="flex w-full items-center gap-1.5 text-left text-xs">
        <TriangleExclamationPoint className="size-3.5 text-warning" />
        <span className="font-semibold text-warning">드리프트 {items.length}건</span>
        <span className="truncate text-xxs text-muted-foreground">
          {items.slice(0, 3).map((i) => i.team || "플랫폼").join(", ")}{items.length > 3 && " 외"} · 콘솔·IdP 에서 바뀐 항목
        </span>
        <ChevronDown className={`ml-auto size-3.5 shrink-0 text-muted-foreground transition-transform ${open ? "rotate-180" : ""}`} />
      </button>
      {open && (<>
      <p className="mt-1 text-xxs text-muted-foreground">
        콘솔·IdP·외부 스택에서 바뀐 것은 감사 로그에 남지 않으니 여기서 맞춥니다.
      </p>
      <ul className="mt-2 divide-y divide-border/60">
        {items.map((item) => (
          <li key={`${item.kind}:${item.team}`} className="flex items-start justify-between gap-3 py-2">
            <div>
              <div className="text-xs font-medium">{driftTitle(item)}</div>
              <div className="text-xxs text-muted-foreground">{item.detail}</div>
            </div>
            {item.actions.length > 0 && (
            <div className="flex shrink-0 gap-1">
              {item.actions.map((action) => (
                <Button
                  key={action}
                  size="sm"
                  variant="outline"
                  className="h-7 px-2.5 text-xs"
                  disabled={busy !== null}
                  onClick={() => run(item, action)}
                >
                  {busy === `${item.team}:${action}` ? "…" : ACTION_LABEL[action] ?? action}
                </Button>
              ))}
            </div>
            )}
          </li>
        ))}
      </ul>
      </>)}
      {error && <p className="mt-2 text-xs text-destructive">{error}</p>}
    </div>
  );
}
