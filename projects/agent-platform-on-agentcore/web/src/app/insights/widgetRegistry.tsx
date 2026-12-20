"use client";

import { ReactNode } from "react";
import {
  type Composition,
  type InsightsSummary,
  type LeaderboardRow,
  type Telemetry,
} from "@/lib/insights";
import { LoadingState } from "@/app/components/PageHeader";
import { KpiRow } from "./components/KpiRow";
import { AgentLeaderboard } from "./components/AgentLeaderboard";
import { CostPanel } from "./components/CostPanel";
import { ModelMixPanel } from "./components/ModelMixPanel";
import { TrendCharts } from "./components/TrendCharts";
import { ReusePanel } from "./components/ReusePanel";
import { PolicyPanel } from "./components/PolicyPanel";
import { TeamPanel } from "./components/TeamPanel";
import { UserPanel } from "./components/UserPanel";
import { GuardrailPanel } from "./components/GuardrailPanel";
import { PlotStack } from "./components/charts";

export type WidgetId =
  | "kpi"
  | "leaderboard"
  | "cost_composition"
  | "model_mix"
  | "trend"
  | "reuse"
  | "users"
  | "guardrail"
  | "teams"
  | "policy";

export interface WidgetConfig {
  title: string;
  defaultSpan: "half" | "full";
  render: () => ReactNode;
}

interface WidgetRegistryContext {
  summary: InsightsSummary | null;
  onSelect: (id: string) => void;
  composition: Composition | null;
  compositionError: boolean;
  /** Null until a reader fetches the metered CloudWatch tier (latency, errors). */
  telemetry: Telemetry | null;
  /** The window, so a widget that fetches its own data asks for the same one. */
  days: number;
}

export function createWidgetRegistry(ctx: WidgetRegistryContext): Record<WidgetId, WidgetConfig> {
  // The performance tier merged onto the ledger rows. `invocations` is deliberately
  // *not* taken from CloudWatch here: the collector already counted it per day for
  // the same window and the two would otherwise disagree by the vended lag.
  const vended = new Map(
    (ctx.telemetry?.agents ?? []).map((row) => [row.record_id, row]),
  );
  const rows: LeaderboardRow[] = (ctx.summary?.agents ?? []).map((row) => {
    const metrics = vended.get(row.record_id);
    if (!metrics) return row;
    const { record_id: _id, name: _name, invocations: _invocations, ...fields } = metrics;
    return { ...row, ...fields };
  });

  return {
    kpi: {
      title: "핵심 지표",
      defaultSpan: "full",
      render: () => (ctx.summary ? <KpiRow summary={ctx.summary} /> : null),
    },
    leaderboard: {
      title: "에이전트별 사용량",
      defaultSpan: "full",
      render: () =>
        ctx.summary ? (
          <AgentLeaderboard
            rows={rows}
            onSelect={ctx.onSelect}
            vendedLoaded={ctx.telemetry !== null}
            unclaimed={
              ctx.summary.cost.runtime.unclaimed_micros !== null &&
              ctx.summary.cost.runtime.unclaimed_micros !== undefined
                ? {
                    micros: ctx.summary.cost.runtime.unclaimed_micros,
                    runtimes: ctx.summary.cost.runtime.unclaimed_runtimes ?? [],
                  }
                : null
            }
          />
        ) : null,
    },
    model_mix: {
      title: "모델별 사용량",
      defaultSpan: "half",
      render: () =>
        ctx.summary ? (
          <PlotStack>
            <ModelMixPanel models={ctx.summary.models} />
          </PlotStack>
        ) : null,
    },
    trend: {
      title: "일별 추이",
      defaultSpan: "full",
      render: () =>
        ctx.summary ? (
          <PlotStack>
            <TrendCharts
              daily={ctx.summary.daily}
              partialDay={ctx.summary.partial_day}
            />
          </PlotStack>
        ) : null,
    },
    reuse: {
      title: "구성 요소 사용",
      defaultSpan: "full",
      render: () =>
        ctx.composition ? (
          <PlotStack>
            <ReusePanel composition={ctx.composition} />
          </PlotStack>
        ) : ctx.compositionError ? (
          <p className="text-sm text-destructive">구성 요소 사용량을 불러오지 못했습니다. 집계를 새로고침하세요.</p>
        ) : <LoadingState label="구성 요소 사용량을 읽고 있습니다" />,
    },
    // Fetches its own data rather than taking it from `summary`: it is admin-only,
    // so a plain user's 403 must collapse this widget and nothing else.
    users: {
      title: "사용자별 사용량",
      defaultSpan: "full",
      render: () => (
        <PlotStack>
          <UserPanel days={ctx.days} />
        </PlotStack>
      ),
    },
    // Both read /api/insights/teams (shared in flight by useTeamInsights) and
    // carry their own band chrome, like GuardrailPanel.
    teams: {
      title: "팀별 사용량",
      defaultSpan: "full",
      render: () => <TeamPanel days={ctx.days} />,
    },
    policy: {
      title: "게이트웨이 정책",
      defaultSpan: "full",
      render: () => <PolicyPanel days={ctx.days} agents={ctx.summary?.agents ?? []} />,
    },
    // The `PlotStack` lives here rather than inside each panel, so a panel returns
    // bands and stays composable.
    // One widget since 2026-10-10, when 비용 구성 absorbed AgentCore 청구 비용 (the
    // `billed` id). The key stays `cost_composition` so saved layouts keep it.
    cost_composition: {
      title: "비용",
      defaultSpan: "full",
      render: () =>
        ctx.summary ? (
          <PlotStack>
            <CostPanel cost={ctx.summary.cost} agents={ctx.summary.agents} />
          </PlotStack>
        ) : null,
    },
    guardrail: {
      title: "가드레일 개입",
      defaultSpan: "half",
      render: () =>
        ctx.summary ? (
          <GuardrailPanel
            guardrail={ctx.summary.guardrail ?? null}
            sources={ctx.summary.sources}
            agents={ctx.summary.agents}
            daily={ctx.summary.daily}
            partialDay={ctx.summary.partial_day}
            subjects={ctx.summary.subjects}
          />
        ) : null,
    },
  };
}
