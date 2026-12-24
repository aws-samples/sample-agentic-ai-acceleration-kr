"use client";

import { Suspense, useCallback, useEffect, useRef, useState } from "react";
import { parseAsNumberLiteral, parseAsString, parseAsStringLiteral, useQueryState } from "nuqs";
import useSWR from "swr";
import { RefreshCw, ChartColumn, CloudDownload } from "lucide-react";

import { Button } from "@/components/ui/button";
import {
  EmptyState,
  LoadingState,
  PageBody,
} from "@/app/components/PageHeader";
import { OperationsHeader } from "@/app/components/OperationsHeader";
import { InsightsNotices } from "@/app/insights/components/NoticeRail";
import { cn } from "@/lib/utils";
import {
  fetchComposition,
  fetchLayout,
  fetchSummary,
  fetchTelemetry,
  InsightsApiError,
  putLayout,
  type LayoutResponse,
  type Telemetry,
} from "@/lib/insights";
import {
  POLL_INTERVAL_MS,
  shouldPoll,
  stampLabel,
} from "@/app/insights/refreshPolicy.mjs";
import { reconcileLayout, replaceViewWidgets } from "@/app/insights/layoutModel.mjs";
import { createWidgetRegistry } from "@/app/insights/widgetRegistry";
import { WidgetGrid } from "@/app/insights/components/WidgetGrid";
import { AgentAnalysis, AgentPicker } from "./components/AgentAnalysis";
import { INSIGHT_VIEWS, InsightsNav } from "./components/InsightsNav";
import { WidgetCatalog } from "@/app/insights/components/WidgetCatalog";

const WINDOWS = [7, 30] as const;
const periodParam = parseAsNumberLiteral(WINDOWS).withDefault(7);
const viewParam = parseAsStringLiteral(INSIGHT_VIEWS.map((view) => view.id))
  .withDefault("overview").withOptions({ history: "push" });
const agentParam = parseAsString.withOptions({ history: "push" });

interface Widget {
  id: string;
  span: string;
  visible: boolean;
}

function InsightsDashboard() {
  const [days, setDays] = useQueryState("days", periodParam);
  const [viewId, setView] = useQueryState("view", viewParam);
  const [selectedId, setSelected] = useQueryState("agent", agentParam);
  const view = INSIGHT_VIEWS.find((item) => item.id === viewId) ?? INSIGHT_VIEWS[0];
  const agentView = view.group === "에이전트 분석";
  const { data, error: summaryError, isValidating: loading, mutate: load } = useSWR(
    ["insights-summary", days],
    async ([, windowDays]) => ({ summary: await fetchSummary(windowDays), at: Date.now() }),
    { revalidateOnFocus: false, shouldRetryOnError: false },
  );
  const summary = data?.summary ?? null;
  const lastAt = data?.at ?? null;
  const forbidden = summaryError instanceof InsightsApiError && summaryError.status === 403;
  const unconfigured = summaryError instanceof InsightsApiError && summaryError.status === 501;
  const selected = summary?.agents.find((agent) => agent.record_id === selectedId)?.record_id ?? null;
  const showWidgets = !agentView || (view.id === "usage" && !selectedId);
  const contentStart = useRef<HTMLDivElement>(null);
  useEffect(() => {
    contentStart.current?.parentElement?.scrollTo({ top: 0 });
  }, [viewId, selectedId]);
  // Never fetched by the poll or on mount. `GetMetricData` bills per metric
  // requested, and this page used to sweep 279 of them every sixty seconds.
  const [telemetry, setTelemetry] = useState<Telemetry | null>(null);
  const [vendedLoading, setVendedLoading] = useState(false);
  const [telemetryError, setTelemetryError] = useState<{ days: number; message: string } | null>(null);
  const [now, setNow] = useState<number>(Date.now());
  const [layout, setLayout] = useState<LayoutResponse | null>(null);
  const [persisted, setPersisted] = useState(true);

  const layoutSave = useRef(Promise.resolve());
  const widgetIds: readonly string[] = view.widgets;
  const widgets = (layout?.widgets ?? []).filter((widget) => widgetIds.includes(widget.id));
  const showComposition = view.id === "components" && widgets.some((widget) => widget.visible);
  const { data: composition, error: compositionError, mutate: reloadComposition } = useSWR(
    summary && !forbidden && showComposition ? ["insights-composition", days] : null,
    ([, windowDays]) => fetchComposition(windowDays),
    { refreshInterval: POLL_INTERVAL_MS, shouldRetryOnError: false },
  );

  // A click, and only a click. The server caches the sweep for five minutes, so
  // pressing it again inside that window is free — hence no disabling beyond the
  // in-flight guard.
  const loadTelemetry = useCallback(async () => {
    setVendedLoading(true);
    setTelemetryError(null);
    try {
      setTelemetry(await fetchTelemetry(days));
    } catch (e) {
      setTelemetryError({ days, message: e instanceof Error ? e.message : String(e) });
    } finally {
      setVendedLoading(false);
    }
  }, [days]);

  // A window switch invalidates the vended figures: they were fetched for the
  // other window, and silently relabelling them would be the worst of both.
  useEffect(() => {
    setTelemetry(null);
  }, [days]);

  // Load layout once on mount. The server's answer goes through the web
  // reconciler too: the two registries are edited together but deployed as two
  // images, and between the two rollouts (or when one is rolled back) the
  // server can name a widget this build has no renderer for — `rates`, when
  // it moved to Settings. The grid would call `render` on `undefined`.
  useEffect(() => {
    const loadLayout = async () => {
      try {
        const layoutData = await fetchLayout();
        setLayout({ ...reconcileLayout(layoutData), persisted: layoutData.persisted });
      } catch {
        // Fallback to default if layout fetch fails
        const reconciled = reconcileLayout(null);
        setLayout({ ...reconciled, persisted: false });
      }
    };
    void loadLayout();
  }, []);

  useEffect(() => {
    const refreshIfDue = () => {
      const timestamp = Date.now();
      setNow(timestamp);
      if (shouldPoll({ visibility: document.visibilityState, lastAt, now: timestamp, intervalMs: POLL_INTERVAL_MS })) {
        void load();
      }
    };
    const interval = setInterval(refreshIfDue, POLL_INTERVAL_MS);
    document.addEventListener("visibilitychange", refreshIfDue);
    return () => {
      clearInterval(interval);
      document.removeEventListener("visibilitychange", refreshIfDue);
    };
  }, [load, lastAt]);

  // An edit only rearranges this view's slots in the shared saved layout.
  function handleLayoutChange(viewWidgets: Widget[]) {
    if (!layout) return;
    const next = {
      version: layout.version,
      widgets: replaceViewWidgets(layout.widgets, viewWidgets),
    };
    setLayout({ ...next, persisted: true });
    // Send snapshots in edit order, including edits made on a different view.
    layoutSave.current = layoutSave.current.then(async () => {
      try {
        const result = await putLayout(next);
        setPersisted(result.persisted);
      } catch {
        setPersisted(false);
      }
    });
  }

  const currentTelemetry = telemetry?.days === days ? telemetry : null;
  const showTelemetry = view.id === "usage" && !selectedId && widgets.some((widget) => widget.visible);
  const aggregateError = forbidden || unconfigured ? null : summaryError?.message;
  const performanceError = showTelemetry && telemetryError?.days === days ? telemetryError.message : null;
  const registry = createWidgetRegistry({
    summary,
    onSelect: setSelected,
    composition: composition ?? null,
    compositionError: Boolean(compositionError),
    telemetry: currentTelemetry,
    days,
  });
  const hasAgents = Boolean(summary?.agents.length);
  const usesPeriod = !agentView || view.id === "usage";

  return (
    <>
      <OperationsHeader
        actions={
          <div className="flex items-center gap-2">
            <span className="hidden text-xs tabular-nums text-muted-foreground md:inline">{stampLabel(lastAt, now)}</span>
            <Button
              variant="outline"
              size="sm"
              className="px-2"
              aria-label="집계 새로고침"
              onClick={() => {
                void load();
                if (showComposition) void reloadComposition();
              }}
            >
              <RefreshCw className={cn("size-3.5", loading && "animate-spin")} />
            </Button>
          </div>
        }
      />
      <PageBody className="@container px-4 sm:px-6">
        {forbidden ? (
          <EmptyState icon={ChartColumn} title="관리자 전용 페이지입니다"
            description="조직 전체의 사용량과 비용은 관리자만 볼 수 있습니다. 본인 사용량은 프로필에서 확인하세요." />
        ) : (
          <div ref={contentStart} className="grid min-w-0 gap-5 @3xl:grid-cols-[9rem_minmax(0,1fr)] @3xl:gap-6 @5xl:grid-cols-[10rem_minmax(0,1fr)]">
            <InsightsNav active={view} onChange={setView} />
            <section aria-label={view.label} className="min-w-0 space-y-4">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <h2 className="text-xl font-semibold tracking-tight">
                  {view.id === "usage" ? "에이전트 사용량" : view.label}
                </h2>
                <div className="flex flex-wrap items-center gap-2">
                  {usesPeriod && (
                    <div role="group" aria-label="집계 기간" className="inline-flex rounded-md bg-muted p-0.5">
                      {WINDOWS.map((windowDays) => (
                        <button key={windowDays} type="button" aria-pressed={days === windowDays}
                          onClick={() => void setDays(windowDays)}
                          className={cn("rounded px-3 py-1.5 text-xs font-medium", days === windowDays ? "bg-card text-foreground shadow-sm" : "text-muted-foreground")}>
                          {windowDays}일
                        </button>
                      ))}
                    </div>
                  )}
                  {showWidgets && layout && hasAgents && (
                    <WidgetCatalog widgets={widgets} registry={registry} onLayoutChange={handleLayoutChange} />
                  )}
                </div>
              </div>
              <InsightsNotices
                summary={showWidgets ? summary : null}
                view={view.id}
                error={aggregateError ?? performanceError}
                unconfigured={unconfigured}
                cloudWatchUnavailable={showTelemetry && currentTelemetry?.sources.cloudwatch === false}
                persisted={persisted}
              />
              {summary && agentView && hasAgents && (
                <div className="flex flex-wrap items-center justify-between gap-2 border-y border-border py-3">
                  <AgentPicker agents={summary.agents} selected={selectedId} compare={view.id === "usage"} onChange={setSelected} />
                  {showTelemetry && (
                    <Button variant="outline" size="sm" disabled={vendedLoading} onClick={() => void loadTelemetry()}
                      title="CloudWatch에서 p90 지연과 오류율을 조회합니다. 조회 요금이 부과되며 5분간 캐시됩니다.">
                      <CloudDownload className={cn("size-3.5", vendedLoading && "animate-pulse")} />
                      CloudWatch 조회
                    </Button>
                  )}
                </div>
              )}
              {summary && !hasAgents ? (
                <EmptyState icon={ChartColumn} title="아직 기록된 턴이 없습니다" description="에이전트와 한 번 대화하면 이 페이지가 채워집니다." />
              ) : summary && agentView && selectedId && !selected ? (
                <EmptyState icon={view.icon} title="선택한 에이전트의 사용 기록이 없습니다"
                  description={`최근 ${days}일 동안 사용된 다른 에이전트를 선택하세요.`} />
              ) : summary && !showWidgets ? (
                <AgentAnalysis key={selected} view={view} recordId={selected} days={days} />
              ) : summary && layout ? (
                <WidgetGrid widgets={widgets} registry={registry} onLayoutChange={handleLayoutChange} />
              ) : loading || (summary && !layout) ? (
                <LoadingState label="집계를 읽고 있습니다" />
              ) : null}
            </section>
          </div>
        )}
      </PageBody>
    </>
  );
}

export default function InsightsPage() {
  return (
    <Suspense fallback={<LoadingState label="에이전트 현황을 열고 있습니다" />}>
      <InsightsDashboard />
    </Suspense>
  );
}
