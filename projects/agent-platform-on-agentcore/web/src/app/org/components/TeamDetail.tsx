"use client";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { Mail, UserMinus, UserPlus, LoaderCircle, Trash } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Textarea } from "@/components/ui/textarea";
import { pickableModels } from "@/lib/models";
import {
  addTeamMember, deleteOrgTeam, fetchGatewayTools, fetchTeamMembers, fetchTeamRecords,
  removeTeamMember, updateOrgTeam, type OrgTeam, type OrgUser, type TeamRecord,
} from "@/lib/org";
import { changedReasons } from "../toolGrants.mjs";
import { isToolPattern, providerLabel, shortTool, sortUsers, teamStatusLabel, managedByLabel } from "../orgTable.mjs";
import { budgetLabel, budgetTone, changedAmount, formatBudgetCell, formatUsd } from "../teamBudget.mjs";
import { ToolPatternControls } from "./ToolPatternControls";
import { WriteToolReasons } from "./WriteToolReasons";
import { ToneBadge } from "./ToneBadge";
import { TeamUsage } from "./TeamUsage";
import { TypeMarker, typeDescriptor } from "@/app/registry/components/types";
import { InviteDialog } from "./InviteDialog";
import { SortTh } from "./SortHeader";
import { useUserSort, type UserSortKey } from "./useUserSort";

// Agents first: they are what a team runs; MCP and skills are what those agents use.
const RECORD_ORDER = ["A2A", "MCP", "AGENT_SKILLS", "CUSTOM"];

/**
 * One team, beside the directory: 개요 (last 30 days and approved records),
 * 구성원 (live members; a row opens the person) and 설정 (saved → role/policy
 * reapplied, and delete — disabled with the reason while members or records
 * remain). A team written from outside the server (managed_by other than
 * "platform") keeps its own role/policy: the form says so, and delete drops the row only.
 *
 * `reloadKey` changes when a person sheet edited memberships, so the member
 * list is read again rather than left stale beside it. `hasEntra` shows the
 * Entra group field: a token carrying one of those group ids makes its holder
 * a member, which is the only way an Entra person joins a team.
 */
export function TeamDetail({ team, users, showProvider, hasEntra, reloadKey, onOpenUser, onChanged, onDeleted }: {
  team: OrgTeam;
  users: OrgUser[];
  showProvider: boolean;
  hasEntra: boolean;
  reloadKey: number;
  onOpenUser: (user: OrgUser) => void;
  onChanged: () => void;
  onDeleted: () => void;
}) {
  const [label, setLabel] = useState("");
  const [description, setDescription] = useState("");
  const [models, setModels] = useState<string[]>([]);
  const [tools, setTools] = useState<string[]>([]);
  const [alert, setAlert] = useState("");
  const [limit, setLimit] = useState("");
  const [groups, setGroups] = useState("");
  // The amounts the form was filled from. A save sends an amount only when it
  // differs from these, so an untouched field never overwrites someone else's edit.
  const loaded = useRef<{ alert: number | null; limit: number | null }>({ alert: null, limit: null });
  const [known, setKnown] = useState<{ tools: string[]; shared: string[]; conditioned: string[]; write?: string[] } | null>(null);
  // Reasons typed this session, by tool; what the server stores is `team.tool_reasons`.
  const [reasons, setReasons] = useState<Record<string, string>>({});
  const [members, setMembers] = useState<OrgUser[] | null>(null);
  const [records, setRecords] = useState<TeamRecord[] | null>(null);
  const [pick, setPick] = useState("");
  const [inviting, setInviting] = useState(false);
  const { sort, toggle: toggleSort } = useUserSort();
  const [busy, setBusy] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [loadFailed, setLoadFailed] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Re-seed the form only when a different team is opened. Keying on the whole
  // object would wipe in-progress edits on every 3s status poll.
  const teamName = team?.name ?? null;
  useEffect(() => {
    if (!team) return;
    setLabel(team.label); setDescription(team.description); setModels(team.allowed_models);
    setTools(team.allowed_tools); setAlert(team.daily_cost_alert_usd?.toString() ?? "");
    setLimit(team.daily_cost_limit_usd?.toString() ?? "");
    setGroups((team.entra_group_ids ?? []).join("\n"));
    loaded.current = { alert: team.daily_cost_alert_usd, limit: team.daily_cost_limit_usd };
    setNote(null); setError(null); setMembers(null); setRecords(null); setReasons({});
    // On a failed read keep the team's gateway names pickable; its patterns are ToolPatternControls'.
    fetchGatewayTools().then(setKnown).catch(() => setKnown({ tools: team.allowed_tools.filter((t) => !isToolPattern(t)), shared: [], conditioned: [], write: [] }));
    setLoadFailed(false);
    fetchTeamMembers(team.name).then((r) => setMembers(r.members)).catch(() => { setMembers(null); setLoadFailed(true); });
    fetchTeamRecords(team.name).then((r) => setRecords(r.records)).catch(() => { setRecords(null); setLoadFailed(true); });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [teamName]);
  useEffect(() => {
    if (reloadKey === 0) return;
    fetchTeamMembers(team.name).then((r) => setMembers(r.members)).catch(() => undefined);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [reloadKey]);

  const external = team.managed_by !== "platform";
  const showGroups = hasEntra || (team.entra_group_ids ?? []).length > 0;
  const groupIds = Array.from(new Set(groups.split(/[\s,]+/).map((g) => g.trim()).filter(Boolean)));
  const status = teamStatusLabel(team);

  const run = async (key: string, fn: () => Promise<unknown>, after?: () => void) => {
    setBusy(key); setNote(null); setError(null);
    try { await fn(); after?.(); onChanged(); }
    catch (e) { setError(e instanceof Error ? e.message : String(e)); }
    finally { setBusy(null); }
  };

  const reloadMembers = () => fetchTeamMembers(team.name).then((r) => setMembers(r.members)).catch((e) => setError(e instanceof Error ? e.message : String(e)));
  const save = () => run("save", async () => {
    const saved = await updateOrgTeam(team.name, {
      label, description, allowed_models: models, allowed_tools: tools,
      tool_reasons: changedReasons(selectedWrite, reasons, team.tool_reasons),
      daily_cost_alert_usd: changedAmount(alert, loaded.current.alert),
      daily_cost_limit_usd: changedAmount(limit, loaded.current.limit),
      ...(showGroups ? { entra_group_ids: groupIds } : {}),
    });
    loaded.current = { alert: saved.daily_cost_alert_usd, limit: saved.daily_cost_limit_usd };
    setReasons({});
  }, () => setNote("저장됨"));

  // null members/records means "unknown" (loading or failed): never allow delete on unknown.
  const transitioning = team.status === "provisioning" || team.status === "deleting";
  const known2 = members !== null && records !== null;
  const canDelete = !transitioning && known2 && members.length === 0 && records.length === 0;
  const deleteReason = transitioning ? "프로비저닝/삭제가 끝난 뒤 지울 수 있습니다"
    : loadFailed && !known2 ? "구성원·레코드를 확인하지 못했습니다"
    : (members?.length ?? 0) > 0 ? "구성원이 남아 있습니다"
    : (records?.length ?? 0) > 0 ? "승인 레코드가 남아 있습니다" : null;
  const toggle = (list: string[], set: (v: string[]) => void, id: string) => set(list.includes(id) ? list.filter((x) => x !== id) : [...list, id]);
  const notMembers = users.filter((c) => c.provider === "cognito" && !c.teams.includes(team.name));
  // Shared and conditioned tools are shown but never selectable: the server refuses both.
  const unselectable = new Set([...(known?.shared ?? []), ...(known?.conditioned ?? [])]);
  const writeTools = new Set(known?.write ?? []);
  // The selected tools the admin marked "write": each needs the team's reason.
  const selectedWrite = tools.filter((t) => writeTools.has(t));
  // The directory row carries the 30-day figures; the member read is the live membership.
  const memberRows: OrgUser[] = members === null ? [] : sortUsers(members.map((m) => ({ ...(users.find((u) => u.sub === m.sub) ?? m), email: m.email || m.sub })), sort.key, sort.dir);
  const th = (key: UserSortKey, label: string, right = false) => <SortTh label={label} sortKey={key} sort={sort} onSort={toggleSort} right={right} />;
  const recordGroups = RECORD_ORDER.map((type) => ({ type, items: (records ?? []).filter((r) => r.descriptor_type === type) }))
    .concat([{ type: "", items: (records ?? []).filter((r) => !RECORD_ORDER.includes(r.descriptor_type ?? "")) }])
    .filter((g) => g.items.length > 0);
  const budget = budgetTone(team.today_cost_micros, team.daily_cost_alert_usd, team.daily_cost_limit_usd);
  const budgetWord = budgetLabel(budget.tone);

  return (
    <div className="flex flex-col gap-3">
      <div>
        <h3 className="flex items-center gap-2 text-base font-semibold">{team.label || team.name} <ToneBadge label={status.label} tone={status.tone} /></h3>
        {/* A div, not a p: the badge renders a div, which a p may not contain. */}
        <div className="text-xxs text-muted-foreground">
          team:{team.name}{external && ` · ${managedByLabel(team)} 관리`} · 오늘 비용 {formatBudgetCell(team.today_cost_micros, team.daily_cost_alert_usd, team.daily_cost_limit_usd)}
          {budgetWord && <span className="ml-1.5"><ToneBadge label={budgetWord} tone={budget.tone} /></span>}
        </div>
      </div>

      {team.status === "error" && team.error && (
        <p className="rounded-md border border-destructive/40 bg-destructive/5 p-2 text-xs">
          {status.label.replace(/^오류 · /, "")} 단계 실패: {team.error.message}
        </p>
      )}

      <Tabs defaultValue="overview">
        <TabsList variant="line">
          <TabsTrigger value="overview">개요</TabsTrigger>
          <TabsTrigger value="members">구성원 {members ? members.length : team.members}</TabsTrigger>
          <TabsTrigger value="settings">설정</TabsTrigger>
        </TabsList>
        <TabsContent value="overview" className="mt-3">
          <section>
            <h4 className="text-sm font-semibold">최근 30일 사용량</h4>
            <TeamUsage team={team.name} />
          </section>
          <section className="mt-6">
            <h4 className="text-sm font-semibold">이 팀의 승인 레코드 {records ? records.length : ""}</h4>
            <p className="text-xxs text-muted-foreground">레지스트리에서 레코드의 team 메타데이터를 이 팀으로 지정하고 승인하면 나타납니다.</p>
            {records === null ? <p className="mt-1 text-xxs text-muted-foreground">{loadFailed ? "불러오지 못했습니다" : "불러오는 중…"}</p> : records.length === 0 ? <p className="mt-1 text-xxs text-muted-foreground">—</p> : (
              <div className="mt-2 grid gap-4 md:grid-cols-3">
                {recordGroups.map((g) => (
                  <div key={g.type || "other"} className="min-w-0 rounded-md border">
                    <div className="flex items-center gap-1.5 border-b px-2 py-1.5 text-xxs font-medium">
                      <TypeMarker type={g.type} />{typeDescriptor(g.type)?.label ?? "기타"}
                      <span className="text-muted-foreground">{g.items.length}</span>
                    </div>
                    <ul className="max-h-72 overflow-auto p-1 text-xs">
                      {g.items.map((r) => (
                        <li key={r.record_id}>
                          <Link href={`/registry?record=${encodeURIComponent(r.record_id)}`} title={r.description ?? undefined}
                            className="block rounded px-1.5 py-1 hover:bg-muted/50">
                            <div className="truncate font-medium">{r.name || r.record_id}</div>
                            {r.description && <div className="truncate text-xxs text-muted-foreground">{r.description}</div>}
                          </Link>
                        </li>
                      ))}
                    </ul>
                  </div>
                ))}
              </div>
            )}
          </section>
        </TabsContent>
        <TabsContent value="members" className="mt-3">
          <section>
            <div className="flex items-center gap-2">
              <select className="h-8 flex-1 rounded-md border border-input bg-card py-0 pl-2 pr-8 text-xs shadow-xs" value={pick} onChange={(e) => setPick(e.target.value)}>
                <option value="">기존 Cognito 사용자 추가…</option>
                {notMembers.map((c) => <option key={c.sub} value={c.sub}>{c.email}</option>)}
              </select>
              <Button size="sm" variant="outline" disabled={!pick || busy !== null} onClick={() => run("add", () => addTeamMember(team.name, pick), () => { setPick(""); void reloadMembers(); })}>
                <UserPlus className="mr-1 size-3" />추가
              </Button>
              <Button size="sm" onClick={() => setInviting(true)}><Mail className="mr-1 size-3" />초대</Button>
            </div>
            <InviteDialog open={inviting} onOpenChange={setInviting} teams={[team.name]} initialTeams={[team.name]}
              onInvited={() => { void reloadMembers(); onChanged(); }} />
            {error && <p className="mt-1 text-xxs text-destructive">{error}</p>}
            {showProvider && <p className="mt-1 text-xxs text-muted-foreground">Cognito 는 지금 그룹 그대로, Entra 는 마지막 로그인 기준입니다.</p>}
            {members === null ? <p className="mt-2 text-xxs text-muted-foreground">{loadFailed ? "불러오지 못했습니다" : "불러오는 중…"}</p> : members.length === 0 ? <p className="mt-2 text-xxs text-muted-foreground">구성원이 없습니다.</p> : (
              <div className="mt-2 max-h-[calc(100vh-22rem)] min-h-64 overflow-auto">
              <table className="w-full text-xs">
                <thead className="sticky top-0 z-[1] bg-card shadow-[inset_0_-1px_0_hsl(var(--border))]">
                  <tr className="text-left text-muted-foreground">
                    <SortTh label="사용자" sortKey="email" sort={sort} onSort={toggleSort} className="py-1" />{showProvider && <th>공급자</th>}{th("role", "역할")}{th("turns_30d", "30일 턴", true)}{th("model_cost_micros_30d", "30일 비용", true)}<th />
                  </tr>
                </thead>
                <tbody>
                  {memberRows.map((row: OrgUser) => {
                    return (
                      <tr key={row.sub} className="cursor-pointer border-t hover:bg-muted/40" onClick={() => onOpenUser(row)}>
                        <td className="py-1.5"><div className="font-medium">{row.email}</div>{row.name && <div className="text-xxs text-muted-foreground">{row.name}</div>}</td>
                        {showProvider && <td className="text-muted-foreground">{providerLabel(row.provider)}</td>}
                        <td>{row.role}</td>
                        <td className="text-right">{row.turns_30d ?? 0}</td>
                        <td className="text-right">{row.turns_30d > 0 ? formatUsd(row.model_cost_micros_30d) : "—"}</td>
                        <td className="w-16 text-right">
                          {row.provider === "cognito" && (
                            <Button size="sm" variant="ghost" className="h-7 px-2 text-xxs text-muted-foreground" disabled={busy !== null}
                              onClick={(e) => { e.stopPropagation(); void run(`rm:${row.sub}`, () => removeTeamMember(team.name, row.sub), () => void reloadMembers()); }}>
                              <UserMinus className="mr-1 size-3" />빼기
                            </Button>
                          )}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
              </div>
            )}
          </section>
        </TabsContent>
        <TabsContent value="settings" className="mt-3">
          <section className="grid gap-3">
            {external && <p className="text-xxs text-muted-foreground">실행 역할과 게이트웨이 정책은 외부({team.managed_by})에서 만든 팀입니다. 이 화면의 변경은 외부 역할과 Cedar 정책을 갱신하지 않습니다. 팀 삭제 시 이 행을 지웁니다.</p>}
            <div className="grid grid-cols-2 gap-4">
              <div className="col-span-2 grid gap-1"><Label>표시 이름</Label><Input value={label} onChange={(e) => setLabel(e.target.value)} /></div>
              <div className="grid gap-1"><Label>일일 비용 경고 (USD)</Label><Input type="number" min="0" step="0.5" value={alert} onChange={(e) => setAlert(e.target.value)} /></div>
              <div className="grid gap-1">
                <Label>일일 비용 한도 (USD) <span className="text-muted-foreground">(넘으면 차단)</span></Label>
                <Input type="number" min="0" step="0.5" value={limit} onChange={(e) => setLimit(e.target.value)} />
              </div>
            </div>
            <div className="grid gap-1"><Label>설명</Label><Textarea rows={2} value={description} onChange={(e) => setDescription(e.target.value)} /></div>
            <div className="grid gap-1">
              <Label>허용 모델 <span className="text-muted-foreground">(비우면 제한 없음)</span></Label>
              <div className="flex flex-wrap gap-1.5">
                {pickableModels(models).map((m) => (
                  <button key={m.id} type="button" onClick={() => toggle(models, setModels, m.id)}
                    className={`rounded-md border px-2 py-1 text-xxs ${models.includes(m.id) ? "border-primary/40 bg-primary-tint text-primary" : "border-border text-muted-foreground"}`}>{m.label}</button>
                ))}
              </div>
            </div>
            <div className="grid gap-1">
              <Label>허용 툴</Label>
              <p className="text-xxs text-muted-foreground">사용자 권한 검사를 enforce로 설정하면, 플랫폼 Gateway의 일반 도구는 선택한 팀의 구성원만 호출할 수 있습니다. 마지막 팀에서 해제하면 일반 사용자의 접근이 차단됩니다.</p>
              <div className="flex max-h-40 flex-wrap gap-1.5 overflow-y-auto">
                {(known?.tools ?? []).filter((t) => !unselectable.has(t)).map((t) => (
                  <button key={t} type="button" title={t} onClick={() => toggle(tools, setTools, t)}
                    className={`rounded-md border px-2 py-1 text-xxs ${tools.includes(t) ? "border-primary/40 bg-primary-tint text-primary" : "border-border text-muted-foreground"}`}>{shortTool(t)}{writeTools.has(t) && <span className="ml-1 text-warning">쓰기</span>}</button>
                ))}
                {(known?.shared ?? []).map((t) => <span key={t} title={t} className="rounded-md border border-dashed px-2 py-1 text-xxs text-muted-foreground">{shortTool(t)} · 공유</span>)}
                {(known?.conditioned ?? []).map((t) => <span key={t} title={t} className="rounded-md border border-dashed px-2 py-1 text-xxs text-muted-foreground">{shortTool(t)} · 조건 정책</span>)}
              </div>
              <WriteToolReasons tools={selectedWrite} typed={reasons} stored={team.tool_reasons}
                onChange={(t, text) => setReasons((r) => ({ ...r, [t]: text }))} />
              {known !== null && (
                <ToolPatternControls id="ts-builtin" tools={tools} gatewayTools={(known.tools).filter((t) => !unselectable.has(t))} onChange={setTools} />
              )}
            </div>
            {showGroups && (
              <div className="grid gap-1">
                <Label>Entra 그룹 ID <span className="text-muted-foreground">(한 줄에 하나)</span></Label>
                <Textarea rows={2} className="font-mono text-xxs" value={groups} onChange={(e) => setGroups(e.target.value)}
                  placeholder="00000000-0000-0000-0000-000000000000" />
              </div>
            )}
            {/* Pinned to the pane's bottom: the tool list above can run long, and the
                button sat a scroll away from the fields it saves. */}
            <div className="sticky bottom-0 z-[1] -mx-4 flex items-center gap-2 border-t bg-card px-4 py-2">
              <Button size="sm" onClick={save} disabled={busy !== null || transitioning}>{busy === "save" && <LoaderCircle className="mr-1 size-3 animate-spin" />}저장</Button>
              {note && <span className="text-xxs text-muted-foreground">{note}</span>}
              {error && <span className="text-xxs text-destructive">{error}</span>}
            </div>
          </section>
          <section className="mt-6 border-t pt-4">
            <Button variant="outline" size="sm" className="text-destructive hover:text-destructive" disabled={!canDelete || busy !== null}
              onClick={() => { if (window.confirm(`팀 ${team.name} 과 그 역할·정책·그룹을 지웁니다. 계속할까요?`)) void run("delete", () => deleteOrgTeam(team.name), onDeleted); }}>
              <Trash className="mr-1 size-3" />팀 삭제
            </Button>
            {deleteReason && <span className="ml-2 text-xxs text-muted-foreground">{deleteReason}</span>}
          </section>
        </TabsContent>
      </Tabs>
    </div>
  );
}
