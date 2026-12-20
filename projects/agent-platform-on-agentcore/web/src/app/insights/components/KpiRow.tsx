"use client";

import type { InsightsSummary } from "@/lib/insights";
import {
  cacheHitRate, coverageHint, formatMicros, formatRate, formatTokens, periodDelta, rateOf,
} from "../insightsFormat.mjs";
import { KpiDelta } from "./KpiTile";

export function KpiRow({ summary }: { summary: InsightsSummary }) {
  const { totals, cost, daily, partial_day } = summary;
  const failure = rateOf(totals.failed_turns, totals.turns);
  const cache = cacheHitRate(totals);
  const metrics = [
    {
      label: "대화 턴",
      value: totals.turns.toLocaleString("ko-KR"),
      caption: <KpiDelta delta={periodDelta(daily, "turns", partial_day)} />,
    },
    {
      label: "총비용",
      value: formatMicros(cost.total_micros),
      caption: cost.total_micros === null
        ? "모델 비용과 Runtime 비용이 집계되면 표시됩니다"
        : "모델 + Runtime + Gateway + Memory",
    },
    {
      label: "실패한 턴",
      value: totals.failed_turns.toLocaleString("ko-KR"),
      caption: failure ? `전체 턴의 ${formatRate(failure)}` : "모델·런타임 오류로 끝난 턴",
    },
  ];
  const details = [
    { label: "입력 토큰", value: formatTokens(totals.input_tokens, totals.unmeasured_turns),
      delta: periodDelta(daily, "input_tokens", partial_day) },
    { label: "출력 토큰", value: formatTokens(totals.output_tokens, totals.unmeasured_turns),
      delta: periodDelta(daily, "output_tokens", partial_day) },
    { label: "캐시 적중률", value: formatRate(cache) },
    { label: "툴 호출", value: totals.tool_calls.toLocaleString("ko-KR") },
    { label: "중단된 턴", value: totals.interrupted_turns.toLocaleString("ko-KR") },
    { label: "모델 비용", value: formatMicros(cost.model.micros, {
      unpriced: cost.model.unpriced_turns, unmeasured: totals.unmeasured_turns,
    }) },
  ];
  const modelHint = coverageHint(totals);
  return (
    <div className="space-y-4">
      <dl className="grid gap-3 @sm:grid-cols-3">
        {metrics.map(({ label, value, caption }) => (
          <div key={label} className="min-w-0 @sm:border-l @sm:border-border @sm:pl-4 @sm:first:border-0 @sm:first:pl-0">
            <dt className="text-xs font-medium text-muted-foreground">{label}</dt>
            <dd className="mt-1 text-2xl font-semibold tracking-tight tabular-nums @2xl:text-3xl">{value}</dd>
            <dd className="mt-1 text-xs text-muted-foreground">{caption}</dd>
          </div>
        ))}
      </dl>
      <dl className="grid grid-cols-2 gap-x-3 gap-y-3 border-t border-border pt-4 @md:grid-cols-3 @3xl:grid-cols-6">
        {details.map((metric) => (
          <div key={metric.label}>
            <dt className="text-xs text-muted-foreground">{metric.label}</dt>
            <dd className="mt-1 text-sm font-semibold tabular-nums">{metric.value}</dd>
            {metric.delta !== undefined && <dd className="mt-1"><KpiDelta delta={metric.delta} /></dd>}
          </div>
        ))}
      </dl>
      {(totals.unmeasured_turns > 0 || modelHint) && (
        <div className="text-xs text-muted-foreground">
          {totals.unmeasured_turns > 0 && <p>토큰 합계에서 기록이 없는 {totals.unmeasured_turns.toLocaleString("ko-KR")}턴을 제외했습니다.</p>}
          {modelHint && <p>모델 비용 · {modelHint}</p>}
        </div>
      )}
    </div>
  );
}
