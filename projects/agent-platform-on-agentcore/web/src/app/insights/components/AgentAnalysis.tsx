import Link from "next/link";
import useSWR from "swr";
import { ArrowUpRight, Bot } from "lucide-react";

import { Button } from "@/components/ui/button";
import { SectionCard } from "@/components/ui/section-card";
import { EmptyState, LoadingState } from "@/app/components/PageHeader";
import { METRIC_COLOR } from "@/app/components/chartTheme";
import { fetchRecordInsights, type AgentUsageRow } from "@/lib/insights";
import { formatMicros, formatTokens, topNWithOther } from "../insightsFormat.mjs";
import { RankedBars, type RankedEntry } from "./charts";
import type { InsightView } from "./InsightsNav";
import { QualityPanel } from "./QualityPanel";
import { RecentTurns } from "./RecentTurns";
import { ThreadDrilldown } from "./ThreadDrilldown";
import { TrendCharts } from "./TrendCharts";
import { TriagePanel } from "./TriagePanel";

export function AgentPicker({ agents, selected, compare, onChange }: {
  agents: AgentUsageRow[];
  selected: string | null;
  compare: boolean;
  onChange: (id: string | null) => void;
}) {
  return (
    <label className="flex min-w-0 flex-wrap items-center gap-2 text-xs font-medium text-muted-foreground">
      대상 에이전트
      <select
        value={selected ?? ""}
        onChange={(event) => onChange(event.target.value || null)}
        className="h-9 max-w-full truncate rounded-md border border-input bg-card px-2 text-sm text-foreground focus-visible:outline-ring"
      >
        <option value="">{compare ? "전체 에이전트 비교" : "에이전트 선택"}</option>
        {selected && !agents.some((agent) => agent.record_id === selected) && (
          <option value={selected} disabled>이 기간에 기록 없음</option>
        )}
        {agents.map((agent) => <option key={agent.record_id} value={agent.record_id}>{agent.name}</option>)}
      </select>
    </label>
  );
}

function AgentUsage({ recordId, days }: { recordId: string; days: number }) {
  const { data: detail, error, mutate } = useSWR(
    ["insights-record", recordId, days],
    ([, id, windowDays]) => fetchRecordInsights(id, windowDays),
  );
  if (error && !detail) {
    return (
      <EmptyState icon={Bot} title="사용량을 불러오지 못했습니다" description={error.message}
        action={<Button variant="outline" size="sm" onClick={() => void mutate()}>다시 시도</Button>} />
    );
  }
  if (!detail) return <LoadingState label="에이전트 사용량을 읽고 있습니다" />;

  const { totals } = detail;
  const metrics = [
    ["턴", totals.turns?.toLocaleString("ko-KR") ?? "—"],
    ["사용자", detail.distinct_users.toLocaleString("ko-KR")],
    ["입력 토큰", formatTokens(totals.input_tokens, totals.unmeasured_turns)],
    ["캐시 읽기", formatTokens(totals.cache_read_tokens, totals.unmeasured_turns)],
    ["모델 비용", formatMicros(detail.model_cost_micros, { unpriced: totals.unpriced_turns, unmeasured: totals.unmeasured_turns })],
    ["Runtime 비용", formatMicros(detail.runtime_cost_micros)],
  ];
  return (
    <div className="@container space-y-4">
      <SectionCard
        title="사용량 요약"
        description={detail.model_id ? `현재 모델 · ${detail.model_id}` : undefined}
        actions={
          <Link href={`/registry?record=${encodeURIComponent(recordId)}`}
            className="inline-flex items-center gap-1 text-xs text-info hover:underline">
            레지스트리<ArrowUpRight className="size-3.5" />
          </Link>
        }
      >
        {detail.sources?.usage === false && <p className="mb-3 text-xs text-warning">일부 사용량만 집계되었습니다.</p>}
        <dl className="grid grid-cols-2 gap-x-4 gap-y-4 @lg:grid-cols-3 @4xl:grid-cols-6">
          {metrics.map(([label, value]) => (
            <div key={label}>
              <dt className="text-xs text-muted-foreground">{label}</dt>
              <dd className="mt-1 text-lg font-semibold tabular-nums">{value}</dd>
            </div>
          ))}
        </dl>
      </SectionCard>
      {detail.daily.length > 0 && (
        <SectionCard title="일별 추이" flush>
          <TrendCharts daily={detail.daily} partialDay={detail.partial_day} />
        </SectionCard>
      )}
      {detail.models.length > 1 && (
        <SectionCard title="사용한 모델" description="턴이 끝난 시점의 모델을 기준으로 집계합니다.">
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="text-muted-foreground">
                <tr>
                  <th scope="col">모델</th>
                  <th scope="col" className="text-right">턴</th>
                  <th scope="col" className="text-right">모델 비용</th>
                </tr>
              </thead>
              <tbody>
                {detail.models.map((model) => (
                  <tr key={model.model_id} className="border-t border-border/50">
                    <td className="py-2 pr-3 font-mono">{model.model_id}</td>
                    <td className="text-right tabular-nums">{model.turns.toLocaleString("ko-KR")}</td>
                    <td className="text-right tabular-nums">{formatMicros(model.model_cost_micros, { unpriced: model.registered ? 0 : model.turns })}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </SectionCard>
      )}
      {detail.tools.length > 0 && (
        <SectionCard title="툴 호출">
          <RankedBars
            entries={topNWithOther(detail.tools.map((tool) => ({ name: tool.name, value: tool.tool_calls })), 8)
              .map((entry: RankedEntry) => ({ ...entry, display: `${entry.value.toLocaleString("ko-KR")}회` }))}
            colorIndex={METRIC_COLOR.tool_calls}
          />
        </SectionCard>
      )}
      {detail.turns.some((turn) => turn.measured) && (
        <SectionCard title="최근 턴" description="토큰이 기록된 턴의 사용량과 모델 비용입니다.">
          <RecentTurns turns={detail.turns} />
        </SectionCard>
      )}
    </div>
  );
}

export function AgentAnalysis({ view, recordId, days }: {
  view: InsightView;
  recordId: string | null;
  days: number;
}) {
  if (!recordId) {
    return <EmptyState icon={view.icon} title={`${view.label}에 사용할 에이전트를 선택하세요`} />;
  }
  switch (view.id) {
    case "usage":
      return <AgentUsage recordId={recordId} days={days} />;
    case "threads":
      return (
        <SectionCard title="최근 대화" description="대화를 열면 CloudWatch Logs Insights에서 트레이스를 조회하며 스캔한 데이터에 따라 요금이 부과됩니다.">
          <ThreadDrilldown recordId={recordId} />
        </SectionCard>
      );
    case "quality":
      return (
        <SectionCard title="대화 품질 평가" description="평가를 실행하면 선택한 대화와 평가자 수에 따라 판정 모델 호출 요금이 부과됩니다." bodyClassName="@container">
          <QualityPanel recordId={recordId} />
        </SectionCard>
      );
    case "triage":
      return (
        <SectionCard title="세션 실패 분석" description="AgentCore Insights로 최근 대화의 실패 원인과 실행 패턴을 분석합니다. 분석을 실행하면 세션별 요금이 부과됩니다." bodyClassName="@container">
          <TriagePanel recordId={recordId} />
        </SectionCard>
      );
  }
}
