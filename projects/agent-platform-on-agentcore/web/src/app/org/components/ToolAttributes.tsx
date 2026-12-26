"use client";

import { LoaderCircle, RefreshCw } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Switch } from "@/components/ui/switch";
import { fetchGatewayTools, orgErrorMessage, updateToolAttributes, type GatewayTools, type OrgTeam } from "@/lib/org";
import { shortTool } from "../orgTable.mjs";
import { teamsLosingTool } from "../toolGrants.mjs";
import { ToneBadge } from "./ToneBadge";

/**
 * 도구: the two marks an admin puts on a gateway tool. "쓰기" tools reach a
 * team only with a written reason and a person only with a grant; "팀 전용"
 * tools are forbidden to everyone outside the teams that list them. Shared
 * and condition-policy tools take no marks. A mark on a tool the gateway no
 * longer has stays listed ("목록에서 확인되지 않음") until 정리 clears it.
 */
export function ToolAttributes({ teams, onChanged }: { teams: OrgTeam[]; onChanged: () => void }) {
  const [view, setView] = useState<GatewayTools | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [confirm, setConfirm] = useState<{ tool: string; losing: string[] } | null>(null);

  const load = useCallback(async () => {
    try { setView(await fetchGatewayTools()); setError(null); }
    catch (e) { setError(orgErrorMessage(e)); }
  }, []);
  useEffect(() => { void load(); }, [load]);

  const save = async (tool: string, write: boolean, teamOnly: boolean) => {
    setBusy(tool); setError(null);
    try {
      setView(await updateToolAttributes(tool, { write, team_only: teamOnly }));
      onChanged();
    } catch (e) {
      setError(orgErrorMessage(e));
    } finally {
      setBusy(null);
    }
  };

  if (!view) return error ? <p className="text-xs text-destructive">{error}</p> : <p className="text-xs text-muted-foreground">불러오는 중…</p>;

  const isWrite = (t: string) => view.write.includes(t);
  const isTeamOnly = (t: string) => view.team_only.includes(t);
  const label = (t: string) => <span className="font-medium" title={t}>{shortTool(t)}</span>;
  const using = (t: string) => view.teams_using[t] ?? [];
  const noMarks = new Set([...view.shared, ...view.conditioned]);

  const toggleWrite = (tool: string, on: boolean) => {
    const losing = on ? teamsLosingTool(tool, teams) : [];
    if (losing.length > 0) setConfirm({ tool, losing });
    else void save(tool, on, isTeamOnly(tool));
  };

  return (
    <div className="flex flex-col gap-3">
      <div className="flex items-center gap-2">
        <p className="text-xxs text-muted-foreground">쓰기 도구는 팀 사유나 개인 권한이 있어야 쓸 수 있고, 팀 전용 도구는 허용한 팀만 씁니다.</p>
        <Button size="sm" variant="outline" className="ml-auto shrink-0" onClick={() => void load()}><RefreshCw className="mr-1 size-3" />새로고침</Button>
      </div>
      {error && <p className="text-xs text-destructive">{error}</p>}
      <table className="w-full text-xs [&_td]:px-2 [&_th]:px-2">
        <thead>
          <tr className="text-left text-muted-foreground"><th className="py-1">도구</th><th>쓰기</th><th>팀 전용</th><th>쓰는 팀</th></tr>
        </thead>
        <tbody>
          {view.tools.map((t) => {
            const locked = noMarks.has(t);
            const why = view.shared.includes(t) ? "모든 팀이 함께 쓰는 도구입니다" : "조건 정책이 따로 적용되는 도구입니다";
            return (
              <tr key={t} className="border-t">
                <td className="py-1.5">{label(t)}</td>
                <td>
                  <Switch aria-label={`${shortTool(t)} 쓰기`} checked={isWrite(t)} disabled={locked || busy !== null} title={locked ? why : undefined}
                    onCheckedChange={(on) => toggleWrite(t, on)} />
                </td>
                <td>
                  <Switch aria-label={`${shortTool(t)} 팀 전용`} checked={isTeamOnly(t)} disabled={locked || busy !== null} title={locked ? why : undefined}
                    onCheckedChange={(on) => void save(t, isWrite(t), on)} />
                </td>
                <td className="text-muted-foreground">
                  {busy === t ? <LoaderCircle className="size-3 animate-spin" /> : locked ? "공유" : using(t).join(", ") || "—"}
                </td>
              </tr>
            );
          })}
          {view.stale.map((t) => (
            <tr key={t} className="border-t">
              <td className="py-1.5">{label(t)} <ToneBadge label="목록에서 확인되지 않음" tone="warn" /></td>
              <td colSpan={2} className="text-muted-foreground">저장된 제한 있음</td>
              <td>
                <Button size="sm" variant="outline" className="h-7 px-2.5 text-xs" disabled={busy !== null} onClick={() => void save(t, false, false)}>제한 해제</Button>
              </td>
            </tr>
          ))}
          {view.tools.length === 0 && view.stale.length === 0 && (
            <tr><td colSpan={4} className="py-6 text-center text-muted-foreground">게이트웨이에 등록된 도구가 없습니다.</td></tr>
          )}
        </tbody>
      </table>

      <Dialog open={confirm !== null} onOpenChange={(o) => !o && setConfirm(null)}>
        <DialogContent className="max-w-md">
          <DialogHeader>
            <DialogTitle>{confirm ? shortTool(confirm.tool) : ""} 을(를) 쓰기 도구로 지정</DialogTitle>
            <DialogDescription>{confirm?.losing.length}개 팀이 이 도구를 쓰고 있고 사유가 필요해집니다.</DialogDescription>
          </DialogHeader>
          <p className="text-xs text-muted-foreground">{confirm?.losing.join(", ")}</p>
          <DialogFooter>
            <Button variant="outline" onClick={() => setConfirm(null)}>취소</Button>
            <Button onClick={() => { const c = confirm; setConfirm(null); if (c) void save(c.tool, true, isTeamOnly(c.tool)); }}>지정</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
