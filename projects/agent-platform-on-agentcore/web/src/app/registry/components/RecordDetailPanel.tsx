"use client";

import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/sheet";
import {
  Blocks,
  Loader2,
  MessagesSquare,
  Pencil,
  RefreshCw,
  Trash2,
} from "lucide-react";
import { toast } from "sonner";
import {
  isChattable,
  triggerRecordSync,
  type RegistryRecordDetail,
  type StatusAction,
} from "@/lib/registry";
import type { HarnessSummary } from "@/lib/harness";
import { cn } from "@/lib/utils";
import { TypeMarker } from "./types";
import { RecordTryout } from "./RecordTryout";
import { McpToolTryout } from "./McpToolTryout";
import { SkillBundlePanel } from "./SkillBundlePanel";
import { RecordUsageTab } from "./RecordUsageTab";
import {
  StatusBadge,
  formatTime,
  Field,
  DescriptorDetail,
  HarnessDetail,
  McpSystemInfo,
  mcpEndpoint,
  mcpGatewayArn,
  STATUS_ACTIONS,
  STATUS_ACTION_LABELS,
} from "./shared";

interface RecordDetailPanelProps {
  open: boolean;
  onOpenChange: (v: boolean) => void;
  detail: RegistryRecordDetail | null;
  harness: HarnessSummary | null;
  isAdmin: boolean;
  onChat: (record: RegistryRecordDetail) => void;
  onStatus: (id: string, action: StatusAction) => void;
  // Reserved for Task 8: edit dialog.
  // When Task 8 adds the RecordEditDialog, this will be wired up.
  onEdit?: (detail: RegistryRecordDetail) => void;
  onDelete?: (detail: RegistryRecordDetail) => void;
  /**
   * Harness-backed agents are recomposed and deleted here rather than from a
   * second list on the harness page. Recomposing opens the harness wizard with
   * this harness loaded; deleting also retires the record.
   */
  onRecomposeHarness?: (harness: HarnessSummary) => void;
  onDeleteHarness?: (harness: HarnessSummary) => void;
  /** Re-read the record after something changed it out from under the panel. */
  onRefresh?: () => void;
  /**
   * Open another record in this panel. A skill's or MCP server's Usage names
   * the agents that reach it, and evaluation lives on those agents, so the tab
   * links to them rather than offering an evaluation this record cannot have.
   */
  onOpenRecord?: (recordId: string) => void;
}

/** "AWS::BedrockAgentCore::Runtime" → "Runtime": the kind of resource, without the CFN prefix. */
function humanSourceType(sourceType?: string | null): string {
  if (!sourceType) return "—";
  const last = sourceType.split("::").pop();
  return last || sourceType;
}

function credentialLabel(credential: "none" | "iam" | "oauth"): string {
  switch (credential) {
    case "none":
      return "없음 (공개)";
    case "iam":
      return "IAM (플랫폼 동기화 역할)";
    case "oauth":
      return "OAuth";
  }
}

/**
 * Metadata values are strings or booleans. A string that is an http(s) URL is
 * shown as a link; anything else is shown as typed. Only http(s) is linked, so a
 * stored value can never become a javascript: link.
 */
function renderMetaValue(value: string | boolean) {
  if (typeof value === "boolean") return value ? "예" : "아니오";
  if (/^https?:\/\//i.test(value)) {
    return (
      <a
        href={value}
        target="_blank"
        rel="noopener noreferrer"
        className="break-all text-primary underline-offset-4 hover:underline"
      >
        {value}
      </a>
    );
  }
  return value;
}

export function RecordDetailPanel({
  open,
  onOpenChange,
  detail,
  harness,
  isAdmin,
  onChat,
  onStatus,
  onEdit,
  onDelete,
  onRecomposeHarness,
  onDeleteHarness,
  onRefresh,
  onOpenRecord,
}: RecordDetailPanelProps) {
  const [usageOpen, setUsageOpen] = useState(false);
  const [syncing, setSyncing] = useState(false);

  // The sync is asynchronous: the record goes UPDATING, then DRAFT. The toast says
  // so, because a green "synced" with the record still unsubmitted would mislead.
  const resync = async () => {
    if (!detail) return;
    setSyncing(true);
    try {
      await triggerRecordSync(detail.record_id);
      toast.success(
        "동기화를 시작했습니다. 완료되면 DRAFT 로 돌아오며 다시 제출해야 합니다."
      );
      onRefresh?.();
    } catch (e) {
      toast.error(e instanceof Error ? e.message : String(e));
    } finally {
      setSyncing(false);
    }
  };

  const metaEntries = Object.entries(detail?.custom_metadata ?? {});

  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent className="flex w-full flex-col gap-0 p-0 sm:max-w-[640px]">
        {!detail ? (
          <div className="flex flex-1 items-center justify-center">
            <SheetTitle className="sr-only">에이전트 상세 불러오는 중</SheetTitle>
            <Loader2 className="size-5 animate-spin text-muted-foreground" />
          </div>
        ) : (
          <>
            <div className="border-b border-border px-5 pb-4 pt-5">
              <SheetHeader>
                <SheetTitle className="flex flex-wrap items-center gap-2 pr-8">
                  <TypeMarker type={detail.descriptor_type} />
                  {detail.name}
                  <StatusBadge status={detail.status} />
                </SheetTitle>
                {detail.description && (
                  <SheetDescription>{detail.description}</SheetDescription>
                )}
              </SheetHeader>
              <div className="mt-2.5 flex flex-wrap gap-1">
                {detail.descriptor_type && (
                  <Badge shape="code" variant="outline">
                    {detail.descriptor_type}
                  </Badge>
                )}
                {detail.version && (
                  <Badge shape="count" variant="secondary">
                    v{detail.version}
                  </Badge>
                )}
                {detail.harness_arn && (
                  <Badge shape="tag" variant="default">
                    하네스
                  </Badge>
                )}
                {detail.auto_detected && (
                  <Badge shape="tag" variant="secondary">
                    자동 감지
                  </Badge>
                )}
                {detail.compliance_status === "NON_COMPLIANT" && (
                  <Badge
                    shape="tag"
                    variant="destructive"
                    title="메타데이터 스키마가 바뀌어 현재 값이 규칙에 맞지 않습니다. 편집에서 값을 고쳐주세요."
                  >
                    메타데이터 규칙 위반
                  </Badge>
                )}
              </div>
            </div>

            <div className="flex-1 space-y-4 overflow-y-auto px-5 py-4 text-sm">
              {detail.status_reason && (
                <p className="rounded-md border border-border bg-muted/40 p-2.5 text-xs leading-normal text-muted-foreground">
                  {detail.status_reason}
                </p>
              )}

              {/* A non-approved revision is the draft of something already live.
                  Say so, or an edited agent looks like it has been taken down. */}
              {detail.status !== "APPROVED" && detail.discoverable && (
                <p className="text-xs leading-normal text-muted-foreground">
                  승인본이 검색과 채팅에 계속 제공됩니다. 이 리비전은 승인 후 반영됩니다.
                </p>
              )}

              <DescriptorDetail record={detail} />

              {/* What is actually in S3 for this skill. The SKILL.md above is the
                  record's copy, indexed for search; this is the directory the
                  harness fetches, which is the thing that can be replaced. */}
              {detail.descriptor_type === "AGENT_SKILLS" && (
                <SkillBundlePanel
                  record={detail}
                  isAdmin={isAdmin}
                  onReplaced={onRefresh ?? (() => {})}
                />
              )}

              {harness && <HarnessDetail harness={harness} />}

              <details
                className="group rounded-md border border-border"
                onToggle={(e) => setUsageOpen(e.currentTarget.open)}
              >
                <summary className="cursor-pointer select-none px-3 py-2 text-xxs font-semibold text-muted-foreground transition-colors hover:text-foreground">
                  사용량
                </summary>
                <div className="border-t border-border px-3 py-3">
                  {usageOpen && (
                    <RecordUsageTab
                      recordId={detail.record_id}
                      // Only a record that binds to a deployed agent owns
                      // threads, and a batch evaluation runs over threads — so
                      // evaluation is offered on these two types and nowhere else.
                      isAgent={
                        detail.descriptor_type === "A2A" ||
                        detail.descriptor_type === "CUSTOM"
                      }
                      onOpenRecord={onOpenRecord}
                    />
                  )}
                </div>
              </details>

              <div className="grid grid-cols-2 gap-4">
                <Field label="생성" value={formatTime(detail.created_at)} />
                <Field label="수정" value={formatTime(detail.updated_at)} />
              </div>

              {metaEntries.length > 0 && (
                <div>
                  <p className="mb-1.5 text-xxs font-semibold text-muted-foreground">
                    메타데이터
                  </p>
                  <dl className="divide-y divide-border overflow-hidden rounded-md border border-border">
                    {metaEntries.map(([key, value]) => (
                      <div
                        key={key}
                        className="grid grid-cols-[8rem_1fr] gap-2 px-2.5 py-2 text-xs"
                      >
                        <dt className="break-all font-mono text-muted-foreground">
                          {key}
                        </dt>
                        <dd className="min-w-0 break-words">{renderMetaValue(value)}</dd>
                      </div>
                    ))}
                  </dl>
                </div>
              )}

              {detail.auto_detected && (
                <div className="space-y-3 rounded-md border border-border bg-muted/40 p-3">
                  <p className="text-xxs font-semibold text-muted-foreground">출처</p>
                  <Field label="리소스 종류" value={humanSourceType(detail.source_type)} />
                  {detail.source_arn && (
                    <Field label="Source ARN" value={detail.source_arn} mono />
                  )}
                  <p className="text-xs leading-normal text-muted-foreground">
                    이 레코드의 디스크립터는 자동 감지기가 관리합니다.
                  </p>
                </div>
              )}

              {detail.sync_source && (
                <div className="space-y-3 rounded-md border border-border p-3">
                  <div className="flex items-center justify-between gap-2">
                    <p className="text-xxs font-semibold text-muted-foreground">동기화</p>
                    {isAdmin && (
                      <Button
                        size="sm"
                        variant="outline"
                        onClick={resync}
                        disabled={syncing}
                      >
                        <RefreshCw
                          className={cn("size-3.5", syncing && "animate-spin")}
                        />
                        다시 동기화
                      </Button>
                    )}
                  </div>
                  <Field label="URL" value={detail.sync_source.url} mono />
                  <Field
                    label="자격 증명"
                    value={credentialLabel(detail.sync_source.credential)}
                  />
                </div>
              )}

              {isChattable(detail) && (
                <RecordTryout record={detail} onChat={onChat} />
              )}

              {/* The MCP counterpart of the agent try-out. Admin-only for the
                  same reason the route behind it is: calling a tool with
                  hand-written arguments is an operator's action, with no model
                  deciding what to pass. Needs a reachable endpoint — a gateway
                  record without one has nothing to connect to. */}
              {isAdmin &&
                detail.descriptor_type === "MCP" &&
                (mcpEndpoint(detail) || mcpGatewayArn(detail)) && (
                  <McpToolTryout record={detail} />
                )}

              {/* Record ids and ARNs identify the record to an operator, not the
                  agent to a user — so they live behind an admin-only fold, in the
                  same idiom as the raw descriptor. */}
              {isAdmin && (
                <details className="group rounded-md border border-border">
                  <summary className="cursor-pointer select-none px-3 py-2 text-xxs font-semibold text-muted-foreground transition-colors hover:text-foreground">
                    시스템 정보
                  </summary>
                  <div className="space-y-3 border-t border-border px-3 py-3">
                    <Field label="레코드 ID" value={detail.record_id} mono />
                    {detail.record_arn && (
                      <Field label="레코드 ARN" value={detail.record_arn} mono />
                    )}
                    {detail.harness_arn && (
                      <Field label="하네스 ARN" value={detail.harness_arn} mono />
                    )}
                    {detail.agent_runtime_arn && (
                      <Field
                        label="에이전트 런타임 ARN"
                        value={detail.agent_runtime_arn}
                        mono
                      />
                    )}
                    <McpSystemInfo record={detail} />
                    {detail.descriptor_content != null && (
                      <div>
                        <p className="mb-0.5 text-xxs font-semibold text-muted-foreground">
                          원본 디스크립터
                        </p>
                        <pre className="max-h-64 overflow-auto text-xs">
                          {typeof detail.descriptor_content === "string"
                            ? detail.descriptor_content
                            : JSON.stringify(detail.descriptor_content, null, 2)}
                        </pre>
                      </div>
                    )}
                  </div>
                </details>
              )}
            </div>

            <div className="flex flex-wrap items-center gap-1.5 border-t border-border bg-muted/30 px-5 py-3">
              {isChattable(detail) && (
                <Button size="sm" onClick={() => onChat(detail)}>
                  <MessagesSquare className="size-3.5" />
                  이 에이전트와 채팅
                </Button>
              )}
              {/* Edit is admin-only, matching PUT /api/harnesses: a harness has
                  no owner, so recomposing one changes an agent other people
                  already use. Only READY harnesses can be updated. */}
              {isAdmin && harness && onRecomposeHarness && (
                <Button
                  size="sm"
                  variant="outline"
                  disabled={harness.status !== "READY"}
                  title={harness.status !== "READY" ? "준비된 하네스만 수정할 수 있습니다" : undefined}
                  onClick={() => onRecomposeHarness(harness)}
                >
                  <Blocks className="size-3.5" />
                  구성 수정
                </Button>
              )}
              {isAdmin && detail.status !== "DEPRECATED" && onEdit && (
                <Button size="sm" variant="outline" onClick={() => onEdit(detail)}>
                  <Pencil className="size-3.5" />
                  편집
                </Button>
              )}
              {isAdmin && detail.status === "DEPRECATED" && onDelete && (
                <Button
                  size="sm"
                  variant="outline"
                  className="text-destructive hover:bg-destructive/10"
                  onClick={() => onDelete(detail)}
                >
                  <Trash2 className="size-3.5" />
                  삭제
                </Button>
              )}
              {/* Lifecycle verbs are pushed right and rendered quietly: they
                  change a record's state, so they shouldn't sit at the same
                  weight as Chat. */}
              {isAdmin && (
                <div className="ml-auto flex flex-wrap items-center gap-0.5">
                  {harness && onDeleteHarness && (
                    <Button
                      size="sm"
                      variant="ghost"
                      className="text-destructive hover:bg-destructive/10 hover:text-destructive"
                      onClick={() => onDeleteHarness(harness)}
                    >
                      하네스 삭제
                    </Button>
                  )}
                  {STATUS_ACTIONS.map((action) => (
                    <Button
                      key={action}
                      size="sm"
                      variant="ghost"
                      onClick={() => onStatus(detail.record_id, action)}
                    >
                      {STATUS_ACTION_LABELS[action]}
                    </Button>
                  ))}
                </div>
              )}
            </div>
          </>
        )}
      </SheetContent>
    </Sheet>
  );
}
