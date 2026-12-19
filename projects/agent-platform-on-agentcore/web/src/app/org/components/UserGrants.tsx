"use client";

import { LoaderCircle } from "lucide-react";
import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { fetchGatewayTools, grantTool, orgErrorMessage, revokeGrant, type ToolGrant } from "@/lib/org";
import { shortTool } from "../orgTable.mjs";
import { APPROVE_DAYS, grantState, remainingLabel } from "../toolGrants.mjs";
import { ToneBadge } from "./ToneBadge";

const selectCls = "h-8 rounded-md border border-input bg-card py-0 pl-2 pr-8 text-xs shadow-xs";
const STATE: Record<string, [string, string]> = {
  requested: ["대기", "warn"], active: ["허용 중", "ok"], expired: ["만료", "muted"], rejected: ["반려", "muted"], revoked: ["회수", "muted"],
};

/**
 * One person's tool grants in their sheet: each with time left and who
 * approved it, 회수 for a live one, and 직접 부여 (tool, reason of 10+
 * characters, period) for giving a right without waiting for a request.
 */
export function UserGrants({ sub, grants, onChanged }: { sub: string; grants: ToolGrant[]; onChanged: () => void }) {
  const [tools, setTools] = useState<string[]>([]);
  const [tool, setTool] = useState("");
  const [reason, setReason] = useState("");
  const [days, setDays] = useState<number>(APPROVE_DAYS[0]);
  const [busy, setBusy] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  // Only the tools that need a grant can be granted: the marked ones.
  useEffect(() => {
    fetchGatewayTools()
      .then((v) => { const marked = Array.from(new Set([...v.write, ...v.team_only])).sort(); setTools(marked); setTool(marked[0] ?? ""); })
      .catch((e) => setError(orgErrorMessage(e)));
  }, []);

  const run = async (key: string, fn: () => Promise<unknown>, done: string) => {
    setBusy(key); setNote(null); setError(null);
    try { await fn(); setNote(done); onChanged(); }
    catch (e) { setError(orgErrorMessage(e)); }
    finally { setBusy(null); }
  };

  const now = Math.floor(Date.now() / 1000);
  return (
    <section className="mt-6 grid gap-3 border-t pt-4">
      <h4 className="text-sm font-semibold">도구 권한</h4>
      {grants.length === 0 ? <p className="text-xs text-muted-foreground">받은 권한이 없습니다.</p> : (
        <ul className="divide-y rounded-md border text-xs">
          {grants.map((g) => {
            const state = grantState(g, now);
            const [label, tone] = STATE[state] ?? [state, "muted"];
            return (
              <li key={g.tool} className="flex items-start justify-between gap-2 p-2">
                <div className="min-w-0">
                  <div className="flex items-center gap-1.5"><span className="font-medium" title={g.tool}>{shortTool(g.tool)}</span><ToneBadge label={label} tone={tone} /></div>
                  <div className="text-xxs text-muted-foreground">
                    {[state === "active" && g.expires_at ? remainingLabel(g.expires_at, now) : null, g.decided_by && `승인 ${g.decided_by}`].filter(Boolean).join(" · ") || g.reason}
                  </div>
                </div>
                {state === "active" && (
                  <Button size="sm" variant="outline" className="h-7 shrink-0 px-2.5 text-xs" disabled={busy !== null}
                    onClick={() => void run(`revoke:${g.tool}`, () => revokeGrant(sub, g.tool), "회수했습니다")}>
                    {busy === `revoke:${g.tool}` && <LoaderCircle className="mr-1 size-3 animate-spin" />}회수
                  </Button>
                )}
              </li>
            );
          })}
        </ul>
      )}
      <div className="grid gap-2">
        <div className="flex items-center gap-2">
          <select className={`${selectCls} min-w-0 flex-1`} aria-label="도구" value={tool} onChange={(e) => setTool(e.target.value)} disabled={tools.length === 0}>
            {tools.length === 0 && <option value="">지정된 도구 없음</option>}
            {tools.map((t) => <option key={t} value={t}>{shortTool(t)}</option>)}
          </select>
          <select className={selectCls} aria-label="기간" value={days} onChange={(e) => setDays(Number(e.target.value))}>
            {APPROVE_DAYS.map((d) => <option key={d} value={d}>{d}일</option>)}
          </select>
        </div>
        <Textarea rows={2} placeholder="사유 (10자 이상)" value={reason} onChange={(e) => setReason(e.target.value)} />
        <div className="flex items-center gap-2">
          <Button size="sm" disabled={busy !== null || !tool || reason.trim().length < 10}
            onClick={() => void run("grant", async () => { await grantTool(sub, tool, { reason: reason.trim(), days }); setReason(""); }, "부여했습니다")}>
            {busy === "grant" && <LoaderCircle className="mr-1 size-3 animate-spin" />}직접 부여
          </Button>
          {note && <span className="text-xxs text-muted-foreground">{note}</span>}
        </div>
        {error && <p className="text-xs text-destructive">{error}</p>}
      </div>
    </section>
  );
}
