"use client";

import { useMemo, useState } from "react";
import { ChevronDown, ChevronUp, ChevronRight, TriangleExclamationPoint } from "lucide-react";

import { cn } from "@/lib/utils";
import {
  errorTone,
  formatErrorRate,
  formatLatency,
  formatMicros,
  formatRate,
  formatTokens,
  rateOf,
  shareOf,
  sortRows,
} from "@/app/insights/insightsFormat.mjs";
import type { LeaderboardRow } from "@/lib/insights";

/**
 * The columns, in the order the question is usually asked.
 *
 * The summary starts with five comparison columns. A CloudWatch read adds
 * latency, error rate and its invocation denominator; the full table always
 * includes their columns, with dashes until that first read.
 *
 * **`invocations` is here because `error_rate`'s denominator has to be.** The
 * table showed 턴 (our counter) beside 오류율 (CloudWatch errors ÷ CloudWatch
 * invocations) and no invocation count anywhere, so a reader had every reason to
 * read the percentage as a share of turns. It is not: a runtime invocation is not
 * a turn, the two are counted by different systems, and the ratio was fetched
 * already and thrown away. Now both denominators are on screen and a mismatch
 * between them is visible instead of being resolved by assumption.
 *
 * The cost columns are all filled on load and none is an estimate: 모델 비용 was
 * priced when each turn ended, Runtime 비용 is CloudWatch quantities at the
 * published rate. The bill is not a column — it lags two days; the AgentCore
 * 청구 비용 widget shows it per agent, and its check on the Runtime figure is a
 * footnote under 비용 구성.
 * "가격 미등록" says why a cost cell has no number instead of showing $0; a dash
 * is a figure that could not be stated.
 */
const SUMMARY_COLUMNS: ReadonlySet<keyof LeaderboardRow> = new Set([
  "name", "turns", "distinct_users", "total_cost_micros", "failed_turns",
]);

const COLUMNS: {
  key: keyof LeaderboardRow;
  label: string;
  render: (row: LeaderboardRow) => string;
  numeric?: boolean;
  vended?: boolean;
}[] = [
  { key: "name", label: "에이전트", render: (row) => row.name },
  {
    key: "turns",
    label: "턴",
    numeric: true,
    render: (row) => row.turns.toLocaleString("ko-KR"),
  },
  {
    key: "distinct_users",
    label: "사용자",
    numeric: true,
    render: (row) => row.distinct_users.toLocaleString("ko-KR"),
  },
  {
    key: "input_tokens",
    label: "입력 토큰",
    numeric: true,
    render: (row) => formatTokens(row.input_tokens, row.unmeasured_turns),
  },
  {
    key: "output_tokens",
    label: "출력 토큰",
    numeric: true,
    render: (row) => formatTokens(row.output_tokens, row.unmeasured_turns),
  },
  {
    key: "cache_read_tokens",
    label: "캐시 읽기",
    numeric: true,
    render: (row) => formatTokens(row.cache_read_tokens, row.unmeasured_turns),
  },
  {
    key: "model_cost_micros",
    label: "모델 비용",
    numeric: true,
    render: (row) =>
      formatMicros(row.model_cost_micros, {
        unpriced: row.unpriced_turns,
        unmeasured: row.unmeasured_turns,
      }),
  },
  {
    key: "runtime_cost_micros",
    label: "Runtime 비용",
    numeric: true,
    render: (row) => formatMicros(row.runtime_cost_micros),
  },
  {
    key: "total_cost_micros",
    label: "총비용",
    numeric: true,
    render: (row) => formatMicros(row.total_cost_micros),
  },
  {
    key: "tool_calls",
    label: "툴 호출",
    numeric: true,
    render: (row) => row.tool_calls.toLocaleString("ko-KR"),
  },
  {
    key: "failed_turns",
    label: "실패",
    numeric: true,
    render: (row) => row.failed_turns.toLocaleString("ko-KR"),
  },
  {
    key: "interrupted_turns",
    label: "중단",
    numeric: true,
    render: (row) => row.interrupted_turns.toLocaleString("ko-KR"),
  },
  {
    key: "invocations",
    label: "런타임 호출",
    numeric: true,
    render: (row) =>
      row.invocations == null
        ? "—"
        : Math.round(row.invocations).toLocaleString("ko-KR"),
  },
  {
    key: "latency_p90_ms",
    label: "p90 지연",
    numeric: true,
    vended: true,
    render: (row) => formatLatency(row.latency_p90_ms ?? null),
  },
  {
    key: "error_rate",
    label: "오류율",
    numeric: true,
    vended: true,
    render: (row) => formatErrorRate(row.error_rate ?? null, row.error_basis ?? null),
  },
];

/**
 * An error rate that has earned attention, with an icon beside it.
 *
 * The icon carries the warning and the colour only reinforces it, so a reader who
 * cannot separate the warning step from the ink still sees the triangle. An
 * unmeasured rate stays a dash and borrows neither.
 *
 * `basis` is which error series the numerator holds. A rate standing on
 * `SystemErrors` alone covers half the failure modes, so it renders with a `*` and
 * the tooltip says which — the numerator used to drop the missing series in silence.
 */
function ErrorRateCell({
  rate,
  basis,
}: {
  rate: number | null;
  basis?: string[] | null;
}) {
  const tone = errorTone(rate);
  if (tone === "unknown") return <span className="text-muted-foreground">—</span>;
  const partial = Array.isArray(basis) && basis.length > 0 && basis.length < 2;

  return (
    <span
      className={cn(
        "inline-flex items-center justify-end gap-1",
        tone === "bad" && "text-destructive",
        tone === "warn" && "text-warning",
      )}
      title={
        partial
          ? `${basis?.join(", ")} 만 집계된 값입니다 (나머지 오류 계열은 이 에이전트에 없습니다)`
          : undefined
      }
    >
      {tone !== "none" && <TriangleExclamationPoint className="size-3 shrink-0" />}
      {formatErrorRate(rate, basis ?? null)}
    </span>
  );
}

/**
 * Failed turns, with their share of this agent's turns underneath.
 *
 * The same reasoning as `errorTone` and the same thresholds, but on a denominator
 * this platform counts itself — so unlike 오류율 it is filled without a CloudWatch
 * call, and unlike 오류율 its denominator is the 턴 column two cells to the left.
 * Zero gets plain ink, never green: no failures over a week is an absence, not an
 * achievement worth a verdict colour.
 */
function FailedCell({ row }: { row: LeaderboardRow }) {
  const failure = rateOf(row.failed_turns, row.turns) as { rate: number } | null;
  const tone = errorTone(failure?.rate ?? null);
  return (
    <span className="inline-flex w-full flex-col items-end">
      <span
        className={cn(
          "inline-flex items-center gap-1",
          tone === "bad" && "text-destructive",
          tone === "warn" && "text-warning",
        )}
      >
        {(tone === "bad" || tone === "warn") && (
          <TriangleExclamationPoint className="size-3 shrink-0" />
        )}
        {row.failed_turns.toLocaleString("ko-KR")}
      </span>
      {failure && row.failed_turns > 0 && (
        <span className="text-xxs text-muted-foreground">
          {formatRate(failure)}
        </span>
      )}
    </span>
  );
}

/**
 * The turn count with its share of the busiest agent underneath.
 *
 * The bar survives a re-sort: ordered by cost or latency the rows no longer
 * descend by traffic, and this is what still says "this one is most of the
 * platform's use" without the reader comparing digits.
 */
function TurnsCell({ row, max }: { row: LeaderboardRow; max: number }) {
  const share = shareOf(row.turns, max);
  return (
    <span className="inline-flex w-full flex-col items-end gap-1">
      <span>{row.turns.toLocaleString("ko-KR")}</span>
      <span className="h-[3px] w-full max-w-16 rounded-sm bg-muted">
        <span
          className="block h-full rounded-r-sm bg-[hsl(var(--chart-1))]"
          style={{ width: `${Math.max(share * 100, row.turns > 0 ? 2 : 0)}%` }}
        />
      </span>
    </span>
  );
}

export function AgentLeaderboard({
  rows,
  onSelect,
  vendedLoaded = false,
  unclaimed = null,
}: {
  rows: LeaderboardRow[];
  onSelect: (recordId: string) => void;
  /** Whether the CloudWatch tier has been fetched in this session. */
  vendedLoaded?: boolean;
  /** Runtime cost in the KPI total that belongs to no row here. */
  unclaimed?: { micros: number; runtimes: { runtime: string; runtime_cost_micros: number }[] } | null;
}) {
  const [detailed, setDetailed] = useState(false);
  const columns = COLUMNS.filter((column) =>
    detailed || SUMMARY_COLUMNS.has(column.key) ||
    (vendedLoaded && (column.vended || column.key === "invocations")),
  );
  const [sortKey, setSortKey] = useState<keyof LeaderboardRow>("turns");
  const [direction, setDirection] = useState<"asc" | "desc">("desc");

  const activeSort = columns.some((column) => column.key === sortKey) ? sortKey : "turns";
  const sortDirection = activeSort === sortKey ? direction : "desc";
  const sorted = useMemo(
    () => sortRows(rows, activeSort, sortDirection) as LeaderboardRow[],
    [rows, activeSort, sortDirection],
  );

  const maxTurns = useMemo(
    () => rows.reduce((max, row) => Math.max(max, row.turns), 0),
    [rows],
  );

  const toggle = (key: keyof LeaderboardRow) => {
    setSortKey(key);
    setDirection(key === activeSort && sortDirection === "desc" ? "asc" : "desc");
  };

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
        <span className="text-muted-foreground">에이전트 {rows.length.toLocaleString("ko-KR")}개</span>
        <label className="inline-flex cursor-pointer items-center gap-1.5">
          <input type="checkbox" checked={detailed} onChange={(event) => setDetailed(event.target.checked)} />
          전체 지표 표시
        </label>
      </div>
      <div className="max-h-[26rem] overflow-auto rounded-md border border-border">
        <table className="w-full text-xs">
          <thead className="sticky top-0 z-[1] bg-card shadow-[inset_0_-1px_0_hsl(var(--border))]">
            <tr className="text-muted-foreground">
              {columns.map((column) => (
                <th
                  scope="col"
                  key={column.key as string}
                  className={cn(
                    // `whitespace-nowrap`, because the scroller is the answer to a
                    // narrow card, not wrapping: in a half-width widget "사용자"
                    // broke into three stacked characters and every row grew with
                    // it, which is worse than the horizontal scroll it was
                    // avoiding.
                    "cursor-pointer select-none whitespace-nowrap px-3 py-2 font-medium",
                    column.numeric ? "text-right" : "text-left",
                  )}
                  aria-sort={activeSort === column.key ? (sortDirection === "desc" ? "descending" : "ascending") : undefined}
                >
                  <button type="button" className="inline-flex items-center gap-1" onClick={() => toggle(column.key)}>
                    {column.label}
                    {activeSort === column.key &&
                      (sortDirection === "desc" ? (
                        <ChevronDown className="size-3" />
                      ) : (
                        <ChevronUp className="size-3" />
                      ))}
                  </button>
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {sorted.map((row) => (
              <tr
                key={row.record_id}
                className="cursor-pointer border-b border-border/50 hover:bg-muted/40"
                onClick={() => onSelect(row.record_id)}
              >
                {columns.map((column) => (
                  <td
                    key={column.key as string}
                    className={cn(
                      "whitespace-nowrap px-3 py-2 tabular-nums",
                      column.numeric ? "text-right" : "text-left",
                    )}
                  >
                    {column.key === "name" ? (
                      <button
                        type="button"
                        className="inline-flex items-center gap-1 font-medium text-info hover:underline"
                        onClick={(event) => {
                          event.stopPropagation();
                          onSelect(row.record_id);
                        }}
                        aria-label={`${row.name} 사용량 보기`}
                      >
                        {row.name}<ChevronRight className="size-3" />
                      </button>
                    ) : column.vended && !vendedLoaded ? (
                      // Not "추정 불가" and not 0: nobody has asked CloudWatch
                      // yet, which is a fact about this page rather than about
                      // the agent.
                      <span className="text-muted-foreground">—</span>
                    ) : column.key === "turns" ? (
                      <TurnsCell row={row} max={maxTurns} />
                    ) : column.key === "error_rate" ? (
                      <ErrorRateCell
                        rate={row.error_rate ?? null}
                        basis={row.error_basis ?? null}
                      />
                    ) : column.key === "failed_turns" ? (
                      <FailedCell row={row} />
                    ) : (
                      column.render(row)
                    )}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {/* Why the Runtime 비용 column does not add up to 총비용. A runtime with
          no record to sit under (an MCP-app record's runtime, a runtime a
          redeploy retired, a deleted harness's companion) still bills; live it
          was $1.22 of $37.74 and the table said nothing. The runtime names are
          the tooltip, not the sentence. */}
      {unclaimed && unclaimed.micros > 0 && (
        <p
          className="text-xxs text-muted-foreground"
          title={unclaimed.runtimes.map((entry) => entry.runtime).join(", ")}
        >
          표에 없는 런타임 {unclaimed.runtimes.length.toLocaleString("ko-KR")}개의{" "}
          {formatMicros(unclaimed.micros)} 는 총비용에만 있음
        </p>
      )}

      {!vendedLoaded ? (
        <p className="text-xxs text-muted-foreground">
          p90 지연과 오류율은 CloudWatch 조회 시 표시됩니다. 조회 요금이 부과됩니다.
        </p>
      ) : (
        /* The two denominators, named. 실패 is ours over 턴; 오류율 is CloudWatch's
           over 런타임 호출. They will not agree, and a reader who assumes they share
           a denominator misreads whichever one they looked at second. */
        <p className="text-xxs text-muted-foreground">
          실패 는 이 플랫폼이 기록한 턴 기준이고, 오류율 은 CloudWatch 의 런타임 호출
          기준입니다. 분모가 다르니 두 값을 직접 비교하지 마세요.
        </p>
      )}

    </div>
  );
}
