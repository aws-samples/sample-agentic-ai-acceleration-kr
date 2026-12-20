"use client";

import { useState, type ComponentType, type ReactNode } from "react";
import { ChevronDown, ChevronUp, TriangleExclamationPoint, type LucideIcon } from "lucide-react";

import { Notice } from "@/app/components/PageHeader";
import { cn } from "@/lib/utils";
import type { InsightsSummary } from "@/lib/insights";
import type { InsightView } from "./InsightsNav";
import { costAnomalies, dailyCostPoints, sortNotices } from "@/app/insights/insightsFormat.mjs";

interface RailNotice {
  id: string;
  tone: "error" | "warning" | "info";
  icon?: LucideIcon | ComponentType<{ className?: string }>;
  children: ReactNode;
}

/**
 * The page's notices, folded into one line until they are asked for.
 *
 * This dashboard can raise five at once — no usage table, no CloudWatch, no Cost
 * Explorer, a backfilled window, a layout that only saved locally — and each is a
 * full-width strip carrying two lines of Korean. Stacked, they filled the first
 * screen and pushed every chart below the fold: the caveats became the dashboard
 * and the numbers became the footnote.
 *
 * So one notice still renders as a plain strip, since there is nothing to fold,
 * and two or more collapse to a single row naming the most severe. Nothing is
 * dropped — the counter says how many are hidden, and one click shows them all.
 */
function NoticeRail({ notices }: { notices: RailNotice[] }) {
  const [open, setOpen] = useState(false);
  const ordered = sortNotices(notices) as RailNotice[];

  if (ordered.length === 0) return null;
  if (ordered.length === 1) {
    const only = ordered[0];
    return (
      <Notice tone={only.tone} icon={only.icon}>
        {only.children}
      </Notice>
    );
  }

  // Same tones as `Notice`, restated because this strip is a button: it needs the
  // hit target and the caret, which Notice does not have.
  const tones = {
    error: "border-destructive/30 bg-destructive/[0.07] text-destructive",
    warning: "border-warning/30 bg-warning/[0.07] text-warning",
    info: "border-info/30 bg-info/[0.07] text-info",
  } as const;
  const worst = ordered[0];
  const Icon = worst.icon;

  return (
    <div className="mb-3">
      <button
        type="button"
        onClick={() => setOpen(!open)}
        aria-expanded={open}
        className={cn(
          "flex w-full items-center gap-2 rounded-md border px-3 py-2 text-left text-xs",
          tones[worst.tone],
        )}
      >
        {Icon && <Icon className="size-3.5 shrink-0" />}
        {/* Truncated to one line: the full text is one click away, and the strip
            must not grow taller than the row it replaced. */}
        <span className="min-w-0 flex-1 truncate">{worst.children}</span>
        <span className="shrink-0 tabular-nums opacity-80">+{ordered.length - 1}</span>
        {open ? (
          <ChevronUp className="size-3.5 shrink-0" />
        ) : (
          <ChevronDown className="size-3.5 shrink-0" />
        )}
      </button>
      {open && (
        <div className="mt-2">
          {ordered.map((notice) => (
            <Notice key={notice.id} tone={notice.tone} icon={notice.icon}>
              {notice.children}
            </Notice>
          ))}
        </div>
      )}
    </div>
  );
}

export function InsightsNotices({
  summary, view, unconfigured, error, cloudWatchUnavailable, persisted,
}: {
  summary: InsightsSummary | null;
  view: InsightView["id"];
  unconfigured: boolean;
  error: string | null;
  cloudWatchUnavailable: boolean;
  persisted: boolean;
}) {
  const showCost = view === "overview" || view === "cost" || view === "usage";
  const showRuntime = showCost || view === "people";
  const notices: RailNotice[] = [];
  if (unconfigured) {
    notices.push({
      id: "usage-table",
      tone: "info",
      icon: TriangleExclamationPoint,
      children:
        "이 환경에는 사용량 테이블(USAGE_TABLE)이 설정되어 있지 않아 턴이 기록되지 않습니다. infra 의 usage 테이블을 배포하고 서버 환경변수를 채우면 이 페이지가 채워집니다.",
    });
  }
  if (error) {
    notices.push({ id: "error", tone: "error", icon: TriangleExclamationPoint, children: error });
  }
  // A month partition the server could not read. The figures below are short by
  // whatever it held, and nothing else on the page can show that — this is the one
  // source that used to report itself as good unconditionally.
  if (summary && !summary.sources.usage) {
    notices.push({
      id: "usage-partial",
      tone: "warning",
      icon: TriangleExclamationPoint,
      children:
        "사용량 테이블의 일부 파티션을 읽지 못했습니다. 아래 턴·토큰·비용은 읽힌 만큼만 더한 값이라 실제보다 작습니다 — 새로고침하면 대개 복구됩니다.",
    });
  }
  if (cloudWatchUnavailable) {
    notices.push({
      id: "cloudwatch",
      tone: "warning",
      icon: TriangleExclamationPoint,
      children:
        "CloudWatch 지표를 읽지 못했습니다. 지연시간·오류율은 비어 있고, 사용량·비용 값은 그대로입니다.",
    });
  }
  // The collector leaves a heartbeat on every pass. Only a missing or stale one
  // means it stopped; a day nobody used has no runtime items and is not news.
  if (summary && showRuntime && !summary.sources.collector) {
    const last = summary.collector?.last_pass_at;
    const minutes = last ? Math.round((Date.now() - new Date(last).getTime()) / 60000) : NaN;
    notices.push({
      id: "collector-stale",
      tone: "warning",
      icon: TriangleExclamationPoint,
      children: Number.isFinite(minutes)
        ? `수집기가 ${minutes}분째 돌지 않았습니다. Runtime 비용이 그 시점에 멈춰 있습니다.`
        : "수집기가 아직 한 번도 돌지 않았습니다. 서버의 COLLECTOR_ENABLED 와 CloudWatch 권한을 확인하세요.",
    });
  }
  if (summary && showCost && summary.cost.rate_card.mismatches.length > 0) {
    notices.push({
      id: "rate-mismatch",
      tone: "error",
      icon: TriangleExclamationPoint,
      children: `가격표 ${summary.cost.rate_card.version} 와 AWS 청구서 가격이 ${summary.cost.rate_card.mismatches.length}건 다릅니다 (${summary.cost.rate_card.mismatches
        .map((m) => `${m.family} ${m.routing} ${m.tier}`)
        .join(", ")}). 같은 값이 이틀 연속 청구되면 그 날짜부터의 가격으로 자동 반영되고 해당 턴의 비용이 다시 계산됩니다. Settings 의 모델 토큰 가격에서 지금 등록할 수도 있습니다.`,
    });
  }
  if (summary && showCost && summary.cost.model.unregistered_models.length > 0) {
    notices.push({
      id: "rate-unregistered",
      tone: "warning",
      icon: TriangleExclamationPoint,
      children: `가격표에 없는 모델의 턴 ${summary.cost.model.unpriced_turns.toLocaleString("ko-KR")}개는 모델 비용에서 빠져 있습니다: ${summary.cost.model.unregistered_models.join(", ")}. AWS 청구서에 이 모델이 이틀 연속 같은 가격으로 잡히면 자동으로 가격을 등록하고 비용을 채웁니다 (첫 사용 후 2~3일). Settings 의 모델 토큰 가격에서 지금 등록할 수도 있습니다.`,
    });
  }
  if (summary && (view === "overview" || view === "people") && !summary.sources.usage_logs) {
    notices.push({
      id: "usage-logs-off",
      tone: "info",
      icon: TriangleExclamationPoint,
      children:
        "런타임 세션 로그(USAGE_LOGS)가 아직 들어오지 않아 사용자별 Runtime 비용은 비어 있습니다. 에이전트별 Runtime 비용은 정상입니다.",
    });
  }
  if (summary && showCost && !summary.sources.recon) {
    notices.push({
      id: "billing-lag",
      tone: "info",
      icon: TriangleExclamationPoint,
      children:
        "AWS 청구서(Cost Explorer) 스냅샷이 아직 없습니다. 청구는 24~48시간 뒤에 반영되며, 그때부터 AgentCore 청구 비용이 채워집니다.",
    });
  }
  if (summary && showCost) {
    const spikes = costAnomalies(dailyCostPoints(summary.daily), { partialDay: summary.partial_day });
    if (spikes.length > 0) {
      notices.push({
        id: "cost-spike",
        tone: "warning",
        icon: TriangleExclamationPoint,
        children: `일별 비용(모델+Runtime)이 직전일 중앙값의 2배를 넘은 날이 ${spikes.length}일 있습니다(${spikes
          .map((s) => s.date)
          .join(", ")}). 에이전트별·모델별 비용에서 원인을 확인하세요.`,
      });
    }
  }
  if (!persisted) {
    notices.push({
      id: "layout-local",
      tone: "info",
      icon: TriangleExclamationPoint,
      children: "위젯 변경 사항을 저장하지 못했습니다. 현재 화면에만 적용됩니다.",
    });
  }

  return <NoticeRail notices={notices} />;
}
