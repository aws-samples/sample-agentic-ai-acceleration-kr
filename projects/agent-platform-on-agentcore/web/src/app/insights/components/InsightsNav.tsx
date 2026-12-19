import {
  Activity, Blocks, ChartNoAxesCombined, ChevronRight, Coins, ListChecks,
  MessagesSquare, ScanSearch, ShieldCheck, Users, type LucideIcon,
} from "lucide-react";

import { cn } from "@/lib/utils";
import type { WidgetId } from "../widgetRegistry";

type View = {
  id: string;
  label: string;
  group: "조직 전체" | "에이전트 분석";
  icon: LucideIcon;
  widgets: WidgetId[];
};

export const INSIGHT_VIEWS = [
  { id: "overview", label: "개요", group: "조직 전체", icon: ChartNoAxesCombined, widgets: ["kpi", "trend"] },
  { id: "cost", label: "비용·모델", group: "조직 전체", icon: Coins, widgets: ["cost_composition", "model_mix"] },
  { id: "people", label: "팀·사용자", group: "조직 전체", icon: Users, widgets: ["teams", "users"] },
  { id: "components", label: "구성 요소", group: "조직 전체", icon: Blocks, widgets: ["reuse"] },
  { id: "policy", label: "정책·가드레일", group: "조직 전체", icon: ShieldCheck, widgets: ["policy", "guardrail"] },
  { id: "usage", label: "사용량", group: "에이전트 분석", icon: Activity, widgets: ["leaderboard"] },
  { id: "threads", label: "대화 추적", group: "에이전트 분석", icon: MessagesSquare, widgets: [] },
  { id: "quality", label: "품질 평가", group: "에이전트 분석", icon: ListChecks, widgets: [] },
  { id: "triage", label: "실패 분석", group: "에이전트 분석", icon: ScanSearch, widgets: [] },
] as const satisfies View[];

export type InsightView = (typeof INSIGHT_VIEWS)[number];

export function InsightsNav({ active, onChange }: {
  active: InsightView;
  onChange: (id: InsightView["id"]) => void;
}) {
  return (
    <nav aria-label="에이전트 현황 메뉴" className="space-y-3 border-b border-border pb-4 @3xl:sticky @3xl:top-0 @3xl:self-start @3xl:space-y-6 @3xl:border-0 @3xl:pb-0">
      {(["조직 전체", "에이전트 분석"] as const).map((group) => (
        <div key={group}>
          <p className="mb-1.5 text-xs font-semibold text-muted-foreground @3xl:px-2.5">{group}</p>
          <div className="flex flex-wrap gap-1 @3xl:flex-col">
            {INSIGHT_VIEWS.filter((view) => view.group === group).map(({ id, label, icon: Icon }) => (
              <button
                key={id}
                type="button"
                aria-current={active.id === id ? "page" : undefined}
                onClick={() => onChange(id)}
                className={cn(
                  "flex items-center gap-2 rounded-md px-2.5 py-2 text-left text-sm focus-visible:outline-2 focus-visible:outline-ring",
                  active.id === id
                    ? "bg-accent font-semibold text-accent-foreground"
                    : "text-muted-foreground hover:bg-muted hover:text-foreground",
                )}
              >
                <Icon className="size-4 shrink-0" />
                {label}
                {active.id === id && <ChevronRight className="ml-auto hidden size-3.5 @3xl:block" />}
              </button>
            ))}
          </div>
        </div>
      ))}
    </nav>
  );
}
