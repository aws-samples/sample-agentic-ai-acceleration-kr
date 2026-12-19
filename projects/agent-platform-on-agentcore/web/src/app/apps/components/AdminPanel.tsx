"use client";

import { useCallback, useEffect, useState } from "react";
import { RefreshCw, TriangleExclamationPoint } from "lucide-react";
import { Badge, StatusDot } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Notice, LoadingState } from "@/app/components/PageHeader";
import {
  approveApp,
  getAdminOverview,
  reconcileApps,
  rejectApp,
  resumeApp,
  suspendApp,
  type AdminOverview,
  type AppView,
  type ReconcileSummary,
} from "@/lib/apps";
import {
  audienceLabel,
  formatDateTime,
  quotaLine,
  reconcileLine,
  severityLabel,
  shouldPoll,
  POLL_INTERVAL_MS,
} from "../appsLogic.mjs";
import { AppStatusChip, VisibilityTag } from "./AppCard";
import { ReasonDialog } from "./ReasonDialog";

/** Drift at these severities is shown in the destructive tone. */
const URGENT = new Set(["critical", "high"]);

type ReasonAction =
  | { kind: "reject"; app: AppView }
  | { kind: "suspend"; app: AppView };

/** The reconcile summary, if the record holds one (`{}` before the first pass). */
function summaryOf(overview: AdminOverview | null): ReconcileSummary | null {
  const last = overview?.last_reconcile;
  if (!last || typeof last.checked !== "number") return null;
  return {
    checked: last.checked,
    repaired: last.repaired ?? [],
    failed: last.failed ?? [],
    orphans: last.orphans ?? [],
  };
}

/**
 * The admin's view of every app: the publish requests waiting for a decision,
 * what the reconciler found, and the gate's own health. Everything here is
 * decided on the server; this only shows it and sends the decision.
 */
export function AdminPanel({ onChanged }: { onChanged: () => void }) {
  const [overview, setOverview] = useState<AdminOverview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [manualRun, setManualRun] = useState<ReconcileSummary | null>(null);
  const [reasonFor, setReasonFor] = useState<ReasonAction | null>(null);

  const load = useCallback(async () => {
    try {
      setOverview(await getAdminOverview());
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const apps = overview?.apps ?? [];
  const provisioning = shouldPoll(apps);
  useEffect(() => {
    if (!provisioning) return;
    const timer = setInterval(() => void load(), POLL_INTERVAL_MS);
    return () => clearInterval(timer);
  }, [provisioning, load]);

  /** After a decision: the admin's own view and the listing behind it both move. */
  const refreshAll = async () => {
    await load();
    onChanged();
  };

  /** Runs a decision from an inline button; its error is shown on the page. */
  const decide = async (key: string, action: () => Promise<unknown>) => {
    setBusy(key);
    setError(null);
    try {
      await action();
      await refreshAll();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  };

  const reconcile = async () => {
    setBusy("reconcile");
    setError(null);
    try {
      setManualRun(await reconcileApps());
      await refreshAll();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  };

  if (!overview) {
    return error ? (
      <Notice tone="error" icon={TriangleExclamationPoint}>
        {error}
      </Notice>
    ) : (
      <LoadingState label="관리 정보를 불러오는 중…" />
    );
  }

  const pendingApps = apps.filter((app) => app.pending);
  const run = manualRun ?? summaryOf(overview);
  const orphans = run?.orphans ?? [];
  const lastAt = overview.last_reconcile?.at;

  return (
    <div className="grid gap-5">
      {error && (
        <Notice tone="error" icon={TriangleExclamationPoint}>
          {error}
        </Notice>
      )}

      <section className="grid gap-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <p className="text-xs text-muted-foreground">
            {quotaLine(overview.quota) || "앱 개수 정보가 없습니다."}
            {" · "}
            {lastAt ? `마지막 대조 ${formatDateTime(lastAt)}` : "아직 대조하지 않았습니다."}
          </p>
          <Button
            variant="outline"
            size="sm"
            disabled={busy !== null}
            onClick={() => void reconcile()}
          >
            <RefreshCw className="size-3.5" />
            지금 대조
          </Button>
        </div>

        {run && (
          <Notice tone={run.failed.length || run.orphans.length ? "warning" : "info"}>
            <span className="grid gap-1">
              <span>{reconcileLine(run)}</span>
              {run.failed.map((item) => (
                <span key={item.app_id} className="font-mono text-xxs">
                  {item.app_id}: {item.message || item.findings?.join(", ") || item.status || "실패"}
                </span>
              ))}
            </span>
          </Notice>
        )}

        {orphans.length > 0 && (
          <Notice tone="warning" icon={TriangleExclamationPoint}>
            <span className="grid gap-1">
              <span>레코드가 없는 주소를 내렸습니다.</span>
              <span className="font-mono text-xxs break-all">{orphans.join(", ")}</span>
            </span>
          </Notice>
        )}
      </section>

      <section className="grid gap-2">
        <h2 className="text-sm font-semibold">승인 대기 ({pendingApps.length})</h2>
        {pendingApps.length === 0 ? (
          <p className="text-xs text-muted-foreground">대기 중인 요청이 없습니다.</p>
        ) : (
          <ul className="divide-y divide-border rounded-md border">
            {pendingApps.map((app) => {
              const pending = app.pending!;
              return (
                <li key={app.app_id} className="grid gap-2 p-3 text-sm sm:grid-cols-[1fr_auto] sm:items-center">
                  <div className="min-w-0 text-xs">
                    <p className="truncate text-sm font-medium">{app.title}</p>
                    <p className="font-mono text-xxs text-muted-foreground">{app.app_id}</p>
                    <p className="mt-1 text-muted-foreground">
                      {audienceLabel(pending.visibility, pending.team)} 공개 요청 · v{pending.version} ·{" "}
                      {pending.requested_by_email}
                      {pending.requested_at ? ` · ${formatDateTime(pending.requested_at)}` : ""}
                    </p>
                    {pending.note && <p className="mt-0.5">메모: {pending.note}</p>}
                  </div>
                  <div className="flex items-center gap-1.5">
                    <Button
                      size="sm"
                      variant="outline"
                      className="h-7 px-2.5 text-xs"
                      disabled={busy !== null}
                      onClick={() => void decide(`approve:${app.app_id}`, () => approveApp(app.app_id))}
                    >
                      승인
                    </Button>
                    <Button
                      size="sm"
                      variant="outline"
                      className="h-7 px-2.5 text-xs"
                      disabled={busy !== null}
                      onClick={() => setReasonFor({ kind: "reject", app })}
                    >
                      반려
                    </Button>
                  </div>
                </li>
              );
            })}
          </ul>
        )}
      </section>

      <section className="grid gap-2">
        <h2 className="text-sm font-semibold">모든 앱 ({apps.length})</h2>
        {apps.length === 0 ? (
          <p className="text-xs text-muted-foreground">아직 올라온 앱이 없습니다.</p>
        ) : (
          <ul className="divide-y divide-border rounded-md border">
            {apps.map((app) => (
              <li key={app.app_id} className="grid gap-2 p-3">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-sm font-medium">{app.title}</span>
                    <span className="block truncate font-mono text-xxs text-muted-foreground">
                      {app.app_id} · {app.owner_email}
                    </span>
                  </span>
                  <VisibilityTag app={app} />
                  <AppStatusChip app={app} />
                  {app.status === "suspended" ? (
                    <Button
                      size="sm"
                      variant="outline"
                      className="h-7 px-2.5 text-xs"
                      disabled={busy !== null}
                      onClick={() => void decide(`resume:${app.app_id}`, () => resumeApp(app.app_id))}
                    >
                      재개
                    </Button>
                  ) : (
                    <Button
                      size="sm"
                      variant="outline"
                      className="h-7 px-2.5 text-xs"
                      disabled={busy !== null || app.status === "deleting"}
                      onClick={() => setReasonFor({ kind: "suspend", app })}
                    >
                      중지
                    </Button>
                  )}
                </div>

                {app.suspended_reason && app.status === "suspended" && (
                  <p className="text-xs text-muted-foreground">중지 사유: {app.suspended_reason}</p>
                )}

                {(app.drift ?? []).length > 0 && (
                  <ul className="grid gap-1">
                    {(app.drift ?? []).map((finding, i) => {
                      const tone = URGENT.has(finding.severity) ? "destructive" : "warning";
                      return (
                      <li key={i} className="flex flex-wrap items-center gap-1.5 text-xs">
                        <Badge shape="tag" variant={tone}>
                          <StatusDot variant={tone} />
                          {severityLabel(finding.severity)}
                        </Badge>
                        {finding.env && (
                          <span className="font-mono text-xxs text-muted-foreground">{finding.env}</span>
                        )}
                        <span>{finding.detail}</span>
                      </li>
                      );
                    })}
                  </ul>
                )}
              </li>
            ))}
          </ul>
        )}
      </section>

      {reasonFor?.kind === "reject" && (
        <ReasonDialog
          open
          onOpenChange={(next) => !next && setReasonFor(null)}
          title={`'${reasonFor.app.title}' 반려`}
          description="반려하면 요청한 공개 범위는 바뀌지 않습니다."
          confirmLabel="반려"
          required={false}
          onConfirm={async (reason) => {
            await rejectApp(reasonFor.app.app_id, reason);
            await refreshAll();
          }}
        />
      )}

      {reasonFor?.kind === "suspend" && (
        <ReasonDialog
          open
          onOpenChange={(next) => !next && setReasonFor(null)}
          title={`'${reasonFor.app.title}' 중지`}
          description="중지하면 관리자만 열 수 있고, 대기 중인 공개 요청도 취소됩니다."
          confirmLabel="중지"
          required
          onConfirm={async (reason) => {
            await suspendApp(reasonFor.app.app_id, reason);
            await refreshAll();
          }}
        />
      )}
    </div>
  );
}
