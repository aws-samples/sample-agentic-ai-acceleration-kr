"use client";

import Link from "next/link";
import { LoaderCircle, RefreshCw } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  approveGrant, fetchGrants, orgErrorMessage, rejectGrant, revokeGrant, type OrgGrant,
} from "@/lib/org";
import { shortTool } from "../orgTable.mjs";
import { APPROVE_DAYS, approveDays, grantState, remainingLabel } from "../toolGrants.mjs";
import { ToneBadge } from "./ToneBadge";

const FILTERS = [["requested", "대기"], ["active", "허용 중"], ["", "전체"]] as const;
const STATE_LABEL: Record<string, [string, string]> = {
  requested: ["대기", "warn"], active: ["허용 중", "ok"], expired: ["만료", "muted"], rejected: ["반려", "muted"], revoked: ["회수", "muted"],
};
const selectCls = "h-7 rounded-md border border-input bg-card py-0 pl-2 pr-8 text-xs shadow-xs";

/**
 * 권한 요청: what people asked for in chat, newest decisions last. A waiting
 * row opens 승인 (period 7 / 30 / 90 days, the requested one preselected) or
 * 반려 (a note); an active one can be 회수. The server's 400/409 text shows as is.
 */
export function GrantRequests({ onChanged }: { onChanged: () => void }) {
  const [filter, setFilter] = useState<string>("requested");
  const [rows, setRows] = useState<OrgGrant[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  // One row at a time opens its form: which row, which action, and what was typed.
  const [open, setOpen] = useState<{ key: string; mode: "approve" | "reject" | "revoke"; days: number; note: string } | null>(null);

  const load = useCallback(async () => {
    try { setRows((await fetchGrants(filter)).grants); setError(null); }
    catch (e) { setError(orgErrorMessage(e)); }
  }, [filter]);
  useEffect(() => { setRows(null); void load(); }, [load]);

  const keyOf = (g: OrgGrant) => JSON.stringify([g.sub, g.tool, g.request_id, g.version]);
  const decide = async (g: OrgGrant) => {
    if (!open) return;
    setBusy(keyOf(g)); setError(null);
    try {
      if (open.mode === "approve") await approveGrant(g, { days: open.days, note: open.note });
      else if (open.mode === "reject") await rejectGrant(g, open.note);
      else await revokeGrant(g, open.note);
      setOpen(null);
      await load();
      onChanged();
    } catch (e) {
      setError(orgErrorMessage(e));
    } finally {
      setBusy(null);
    }
  };

  const now = Math.floor(Date.now() / 1000);
  const start = (g: OrgGrant, mode: "approve" | "reject" | "revoke") =>
    setOpen({ key: keyOf(g), mode, days: approveDays(g.requested_days), note: "" });

  return (
    <div className="flex flex-col gap-3">
      <div className="flex items-center gap-2">
        <select className={selectCls} value={filter} aria-label="상태" onChange={(e) => setFilter(e.target.value)}>
          {FILTERS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
        </select>
        <Button size="sm" variant="outline" className="ml-auto" onClick={() => void load()}><RefreshCw className="mr-1 size-3" />새로고침</Button>
      </div>
      {error && <p className="text-xs text-destructive">{error}</p>}
      {rows === null ? <p className="text-xs text-muted-foreground">불러오는 중…</p> : (
        <table className="w-full text-xs [&_td]:px-2 [&_th]:px-2">
          <thead>
            <tr className="text-left text-muted-foreground"><th className="py-1">사람</th><th>도구</th><th>사유</th><th>기간</th><th>상태</th><th /></tr>
          </thead>
          <tbody>
            {rows.map((g) => {
              const state = grantState(g, now);
              const [stateLabel, tone] = STATE_LABEL[state] ?? [state, "muted"];
              const k = keyOf(g);
              const form = open?.key === k ? open : null;
              return (
                <tr key={k} className="border-t align-top">
                  <td className="py-1.5">
                    <div className="font-medium">{g.email || g.name || g.sub}</div>
                    {g.email && g.name && <div className="text-xxs text-muted-foreground">{g.name}</div>}
                  </td>
                  <td>
                    <span title={g.tool}>{shortTool(g.tool)}</span>
                    {g.stale && <div className="mt-0.5"><ToneBadge label="게이트웨이에 없음" tone="warn" /></div>}
                  </td>
                  <td className="max-w-64">
                    <div className="whitespace-pre-wrap break-words">{g.reason}</div>
                    {g.thread_id && <Link className="text-xxs text-primary underline" href={`/?threadId=${encodeURIComponent(g.thread_id)}`}>대화 보기</Link>}
                    {g.decision_note && <div className="text-xxs text-muted-foreground">메모: {g.decision_note}</div>}
                  </td>
                  <td className="whitespace-nowrap text-muted-foreground">
                    {state === "active" && g.expires_at ? remainingLabel(g.expires_at, now)
                      : g.requested_days ? `${g.requested_days}일 요청` : "—"}
                  </td>
                  <td className="whitespace-nowrap">
                    <ToneBadge label={stateLabel} tone={tone} />
                    {g.decided_by && state !== "requested" && <div className="text-xxs text-muted-foreground">{g.decided_by}</div>}
                  </td>
                  <td className="w-64">
                    {form ? (
                      <div className="flex flex-col gap-1.5">
                        {form.mode === "approve" && (
                          <select className={selectCls} aria-label="허용 기간" value={form.days} onChange={(e) => setOpen({ ...form, days: Number(e.target.value) })}>
                            {APPROVE_DAYS.map((d) => <option key={d} value={d}>{d}일</option>)}
                          </select>
                        )}
                        <Input className="h-7 text-xs" placeholder="메모 (선택)" value={form.note} onChange={(e) => setOpen({ ...form, note: e.target.value })} />
                        <div className="flex gap-1">
                          <Button size="sm" className="h-7 px-2.5 text-xs" disabled={busy !== null} onClick={() => void decide(g)}>
                            {busy === k && <LoaderCircle className="mr-1 size-3 animate-spin" />}
                            {form.mode === "approve" ? "승인" : form.mode === "reject" ? "반려" : "회수"}
                          </Button>
                          <Button size="sm" variant="outline" className="h-7 px-2.5 text-xs" disabled={busy !== null} onClick={() => setOpen(null)}>취소</Button>
                        </div>
                      </div>
                    ) : (
                      <div className="flex justify-end gap-1">
                        {state === "requested" && (<>
                          <Button size="sm" className="h-7 px-2.5 text-xs" disabled={busy !== null} onClick={() => start(g, "approve")}>승인</Button>
                          <Button size="sm" variant="outline" className="h-7 px-2.5 text-xs" disabled={busy !== null} onClick={() => start(g, "reject")}>반려</Button>
                        </>)}
                        {state === "active" && (
                          <Button size="sm" variant="outline" className="h-7 px-2.5 text-xs" disabled={busy !== null} onClick={() => start(g, "revoke")}>회수</Button>
                        )}
                      </div>
                    )}
                  </td>
                </tr>
              );
            })}
            {rows.length === 0 && <tr><td colSpan={6} className="py-6 text-center text-muted-foreground">해당하는 요청이 없습니다.</td></tr>}
          </tbody>
        </table>
      )}
    </div>
  );
}
