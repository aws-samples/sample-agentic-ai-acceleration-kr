"use client";

import { Fragment, useCallback, useEffect, useMemo, useState } from "react";
import { ChevronDown, ChevronRight, Download, Plus, Trash } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  compareRateRows,
  formatUsdPer1m,
  modelFamilyLabel,
  rateCandidateNote,
  rateSourceLabel,
} from "@/app/insights/insightsFormat.mjs";
import {
  deleteRate,
  fetchPublishedRates,
  fetchRateCard,
  InsightsApiError,
  putRates,
  type RateCandidate,
  type RateCardOverview,
  type RateEntryInput,
  type RateRow,
  type RepriceReport,
} from "@/lib/insights";
import { EmptyPlot, FoldBand, Plot, PlotCell } from "./charts";

/**
 * The model rate card, as the admin fills it.
 *
 * The ledger prices a turn only with a rate it can stand behind; a model the
 * committed table lacks is "가격 미등록" until the bill has shown the same value
 * on two consecutive days. That rule is right and it is slow. This widget is the
 * other half: what a source can state today — the bill after one clean day, the
 * AWS Price List where it publishes ("AWS 공시 가격") — is offered as a candidate to accept, and what
 * no source can state is typed in. Either way the entry is dated, lands in the
 * same overlay the bill's learner writes to (so the bill can still correct it),
 * and every turn from its effective date is repriced before the request returns.
 *
 * Lives on the Settings page, not the dashboard, because it is a form and the
 * dashboard is figures. Admin-only: a 403 renders as such, not as an error.
 */

const TIERS = ["input", "output", "cache_read", "cache_write"] as const;
// The second card a family can have for calls whose prompt crossed its
// long-context threshold (Haiku 5.5: 100K). Same four columns, one row lower.
const LONG_TIERS = ["long_input", "long_output", "long_cache_read", "long_cache_write"] as const;
const ALL_TIERS: readonly string[] = [...TIERS, ...LONG_TIERS];
const TIER_LABEL: Record<string, string> = {
  input: "입력",
  output: "출력",
  cache_read: "캐시 읽기",
  cache_write: "캐시 쓰기",
  long_input: "장문맥 입력",
  long_output: "장문맥 출력",
  long_cache_read: "장문맥 캐시 읽기",
  long_cache_write: "장문맥 캐시 쓰기",
};

type Draft = { usd: Record<string, string>; effectiveFrom: string };
type State = "loading" | "ready" | "forbidden" | "error";

const rowKey = (row: { family: string; routing: string }) => `${row.family}|${row.routing}`;
const candidateKey = (c: { family: string; routing: string; tier: string }) => `${c.family}|${c.routing}|${c.tier}`;

function repriceSentence(report: RepriceReport): string {
  const parts: string[] = [];
  if (report.newly_priced > 0) parts.push(`${report.newly_priced.toLocaleString("ko-KR")}턴 비용 채움`);
  const moved = report.repriced - report.newly_priced - report.unpriced;
  if (moved > 0) parts.push(`${moved.toLocaleString("ko-KR")}턴 다시 계산`);
  if (report.unpriced > 0) parts.push(`${report.unpriced.toLocaleString("ko-KR")}턴 비용 해제`);
  if (report.still_unpriced > 0) parts.push(`가격 미등록 ${report.still_unpriced.toLocaleString("ko-KR")}턴 남음`);
  return parts.length > 0 ? parts.join(" · ") : "바뀐 턴 없음";
}

export function RateCardPanel({ days, onChanged }: { days: number; onChanged?: () => void }) {
  const [data, setData] = useState<RateCardOverview | null>(null);
  const [state, setState] = useState<State>("loading");
  const [message, setMessage] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [published, setPublished] = useState<RateCandidate[] | null>(null);
  const [publishedCount, setPublishedCount] = useState<number | null>(null);
  const [drafts, setDrafts] = useState<Record<string, Draft>>({});
  const [newRow, setNewRow] = useState<{ family: string; routing: string } | null>(null);
  const [adding, setAdding] = useState(false);
  const [newFamily, setNewFamily] = useState("");
  const [showOthers, setShowOthers] = useState(false);
  // `global.` profile ids bill global-standard; `us.`/`eu.`/`apac.` and bare ids
  // bill the region's standard tariff, so a pre-registered row needs one of the two.
  const [newRouting, setNewRouting] = useState<"global" | "regional">("global");

  const load = useCallback(async () => {
    try {
      const value = await fetchRateCard(days);
      setData(value);
      setState("ready");
      // A row opens for editing only when the admin asks; a draft whose row is
      // gone is dropped. Rows missing a tier say so and offer the button instead
      // of standing open with empty inputs, which read as a broken table.
      setDrafts((current) => {
        const next: Record<string, Draft> = {};
        for (const row of value.rows) {
          const key = rowKey(row);
          if (current[key]) next[key] = current[key];
        }
        return next;
      });
    } catch (error) {
      if (error instanceof InsightsApiError && error.status === 403) {
        setState("forbidden");
        return;
      }
      setMessage(error instanceof Error ? error.message : String(error));
      setState("error");
    }
  }, [days]);

  useEffect(() => {
    setState("loading");
    void load();
  }, [load]);

  const candidates = useMemo(() => {
    const out = new Map<string, RateCandidate>();
    for (const c of data?.candidates ?? []) out.set(candidateKey(c), c);
    for (const c of published ?? []) if (!out.has(candidateKey(c))) out.set(candidateKey(c), c);
    return [...out.values()];
  }, [data, published]);

  // Every write goes through here: one busy flag, one notice, one error line,
  // and the summary beside this widget refetched once the server has repriced.
  // Returns whether it succeeded so a caller can keep a draft on failure.
  const run = useCallback(
    async (work: () => Promise<{ repriced: RepriceReport } | void>, done: string): Promise<boolean> => {
      setBusy(true);
      setMessage(null);
      try {
        const result = await work();
        setNotice(result ? `${done} · ${repriceSentence(result.repriced)}` : done);
        await load();
        onChanged?.();
        return true;
      } catch (error) {
        setMessage(error instanceof Error ? error.message : String(error));
        return false;
      } finally {
        setBusy(false);
      }
    },
    [load, onChanged],
  );

  const accept = (items: RateCandidate[]) =>
    run(
      () =>
        putRates(
          items.map((c) => ({
            family: c.family,
            routing: c.routing,
            tier: c.tier,
            usd_per_1m: c.usd_per_1m,
            effective_from: c.effective_from ?? data?.window.end_date ?? "",
            source: c.source,
          })),
        ),
      `${items.length}개 가격 등록`,
    );

  const fetchPublished = () =>
    run(async () => {
      const result = await fetchPublishedRates();
      setPublished(result.candidates);
      setPublishedCount(result.published);
    }, "AWS 공시 가격 확인");

  const saveDraft = (row: { family: string; routing: string }) => {
    const draft = drafts[rowKey(row)];
    if (!draft) return;
    const entries: RateEntryInput[] = ALL_TIERS.filter((tier) => (draft.usd[tier] ?? "").trim() !== "").map((tier) => ({
      family: row.family,
      routing: row.routing,
      tier,
      usd_per_1m: draft.usd[tier].trim(),
      effective_from: draft.effectiveFrom,
    }));
    if (entries.length === 0) {
      setMessage("입력한 가격이 없습니다.");
      return;
    }
    // The draft is dropped before the save so the row closes on success; on
    // failure it comes back untouched.
    setDrafts((current) => {
      const next = { ...current };
      delete next[rowKey(row)];
      return next;
    });
    void run(() => putRates(entries), `${entries.length}개 가격 저장`).then((ok) => {
      if (ok) {
        setNewRow(null);
        return;
      }
      setDrafts((current) => ({ ...current, [rowKey(row)]: draft }));
    });
  };

  const setDraft = (key: string, patch: Partial<Draft> | { tier: string; value: string }) =>
    setDrafts((current) => {
      const base = current[key] ?? { usd: {}, effectiveFrom: data?.window.end_date ?? "" };
      if ("tier" in patch) {
        return { ...current, [key]: { ...base, usd: { ...base.usd, [patch.tier]: patch.value } } };
      }
      return { ...current, [key]: { ...base, ...patch } };
    });

  if (state === "forbidden") {
    return (
      <PlotCell>
        <EmptyPlot label="모델 토큰 가격은 관리자만 관리할 수 있습니다." />
      </PlotCell>
    );
  }
  if (state === "error") {
    return (
      <PlotCell>
        <EmptyPlot label={`가격표를 읽지 못했습니다: ${message ?? "알 수 없는 오류"}`} />
      </PlotCell>
    );
  }
  if (state === "loading" || !data) {
    return (
      <PlotCell>
        <EmptyPlot label="가격표를 읽는 중…" />
      </PlotCell>
    );
  }

  const today = data.window.end_date;
  const closeDraft = (key: string) => {
    setDrafts((current) => {
      const next = { ...current };
      delete next[key];
      return next;
    });
    if (newRow && rowKey(newRow) === key) setNewRow(null);
  };

  const openNewRow = () => {
    const family = newFamily.trim().toLowerCase();
    if (!family) return;
    const pending = { family, routing: newRouting };
    setNewRow(pending);
    setDraft(rowKey(pending), { effectiveFrom: today });
    setNewFamily("");
    setAdding(false);
  };

  // A figure, plain. Where it came from is one hover away: under every number
  // it was a second line that repeated the same source down the whole table.
  const figure = (row: RateRow, tier: string) => {
    const cell = row.tiers[tier];
    if (!cell) return <span className="text-muted-foreground">—</span>;
    const from = cell.effective_from ? ` · ${cell.effective_from}부터` : "";
    return (
      <span title={`${rateSourceLabel(cell.source)}${from}`}>{formatUsdPer1m(cell.usd_per_1m)}</span>
    );
  };

  // The editor opens under its row: every tier with a labelled input whose
  // placeholder is the price in force, so only what is typed is saved.
  const editor = (row: RateRow, tiers: readonly string[]) => {
    const key = rowKey(row);
    const draft = drafts[key];
    return (
      <tr className="border-b border-border/50 bg-muted/30">
        <td colSpan={TIERS.length + 2} className="px-2 py-2.5">
          <div className="flex flex-wrap items-end gap-3">
            {tiers.map((tier) => (
              <label key={tier} className="flex flex-col gap-1 text-xxs text-muted-foreground">
                {TIER_LABEL[tier]}
                <Input
                  inputMode="decimal"
                  placeholder={row.tiers[tier]?.usd_per_1m ?? "0.00"}
                  className="h-7 w-24 text-right text-xs"
                  value={draft?.usd[tier] ?? ""}
                  disabled={busy}
                  onChange={(event) => setDraft(key, { tier, value: event.target.value })}
                />
              </label>
            ))}
            <label className="flex flex-col gap-1 text-xxs text-muted-foreground">
              적용 시작일
              <Input
                type="date"
                className="h-7 w-36 text-xs"
                value={draft?.effectiveFrom ?? today}
                max={today}
                disabled={busy}
                onChange={(event) => setDraft(key, { effectiveFrom: event.target.value })}
              />
            </label>
            <div className="ml-auto flex gap-1">
              <Button size="sm" className="h-7 px-3 text-xs" disabled={busy} onClick={() => saveDraft(row)}>
                저장
              </Button>
              <Button size="sm" variant="ghost" className="h-7 text-xs" disabled={busy} onClick={() => closeDraft(key)}>
                취소
              </Button>
            </div>
          </div>
        </td>
      </tr>
    );
  };

  const renderRow = (row: RateRow) => {
    const key = rowKey(row);
    const editing = Boolean(drafts[key]);
    // The server sends the long tiers only for a family that has a long card
    // (or already carries a long figure).
    const longCard = LONG_TIERS.some((tier) => tier in row.tiers);
    const name = modelFamilyLabel(row.family);
    return (
      <Fragment key={key}>
        <tr className={longCard ? "" : "border-b border-border/50"}>
          <td className="px-2 py-2">
            <div className="flex items-baseline gap-1.5">
              <span className="font-medium">{name}</span>
              {row.routing === "regional" && (
                <span className="text-xxs text-muted-foreground" title="us.·eu.·apac. 프로필이나 리전 ID로 호출한 요금입니다">
                  리전 요금
                </span>
              )}
            </div>
            {name !== row.family && (
              <div className="font-mono text-xxs text-muted-foreground" title={row.models.join("\n") || undefined}>
                {row.family}
              </div>
            )}
            {row.unpriced_turns > 0 ? (
              <div className="text-xxs text-warning">
                가격이 없어 비용을 못 매긴 대화 {row.unpriced_turns.toLocaleString("ko-KR")}턴
                {row.unpriced_since ? ` (${row.unpriced_since}부터)` : ""}
              </div>
            ) : (
              !row.complete && <div className="text-xxs text-warning">비어 있는 가격이 있습니다</div>
            )}
          </td>
          {TIERS.map((tier) => (
            <td key={tier} className="px-2 py-2 text-right tabular-nums">
              {figure(row, tier)}
            </td>
          ))}
          <td className="px-2 py-2 text-right">
            {!editing && (
              <Button
                size="sm"
                variant={row.complete ? "ghost" : "outline"}
                className="h-7 text-xs"
                disabled={busy}
                onClick={() => setDraft(key, { effectiveFrom: row.unpriced_since ?? today })}
              >
                {row.complete ? "수정" : "가격 입력"}
              </Button>
            )}
          </td>
        </tr>
        {longCard && (
          <tr className="border-b border-border/50 text-muted-foreground">
            <td className="px-2 pb-2 pl-4 text-xxs">
              {`프롬프트 ${((row.long_context_threshold ?? 0) / 1000).toLocaleString("ko-KR")}K 토큰 초과 시`}
            </td>
            {LONG_TIERS.map((tier) => (
              <td key={tier} className="px-2 pb-2 text-right tabular-nums">
                {figure(row, tier)}
              </td>
            ))}
            <td />
          </tr>
        )}
        {editing && editor(row, longCard ? ALL_TIERS : TIERS)}
      </Fragment>
    );
  };

  const pending: RateRow[] = newRow
    ? [{
        family: newRow.family,
        routing: newRow.routing,
        models: [],
        turns: 0,
        unpriced_turns: 0,
        unpriced_since: null,
        tiers: { input: null, output: null, cache_read: null, cache_write: null },
        complete: false,
        in_use: true,
      }]
    : [];
  // Models this stack offers or ran come first; the rest of the card is folded
  // under one row so a model can be checked before anyone switches to it.
  const inUse = [...data.rows.filter((row) => row.in_use !== false).sort(compareRateRows), ...pending];
  const others = data.rows.filter((row) => row.in_use === false).sort(compareRateRows);
  const OthersChevron = showOthers ? ChevronDown : ChevronRight;

  return (
    <>
      <PlotCell>
        <Plot
          title="1M 토큰당 가격 (USD)"
          hint="값을 바꾸면 적용 시작일 이후 대화의 비용이 다시 계산됩니다."
          actions={
            <div className="flex gap-1.5">
              <Button variant="ghost" size="sm" disabled={busy} onClick={() => setAdding((value) => !value)}>
                <Plus className="mr-1 size-3.5" />
                모델 추가
              </Button>
              <Button
                variant="outline"
                size="sm"
                disabled={busy}
                title="AWS Price List에 게시된 Bedrock 가격을 읽어 지금 값과 비교합니다"
                onClick={() => void fetchPublished()}
              >
                <Download className="mr-1 size-3.5" />
                AWS 공시 가격 확인
              </Button>
            </div>
          }
        >
          {(notice || message || publishedCount !== null) && (
            <div className="mb-2 space-y-1 text-xxs">
              {notice && <p className="text-muted-foreground">{notice}</p>}
              {publishedCount !== null && published && published.length === 0 && (
                <p className="text-muted-foreground">AWS 공시 가격 {publishedCount}개가 모두 지금 값과 같습니다.</p>
              )}
              {message && <p className="text-destructive">{message}</p>}
            </div>
          )}
          {adding && (
            <div className="mb-3 flex flex-wrap items-center gap-2 rounded-md border border-border bg-muted/30 p-2">
              <Input
                autoFocus
                placeholder="모델 ID (예: claude-opus-5-5)"
                className="h-7 w-56 font-mono text-xs"
                value={newFamily}
                disabled={busy}
                onChange={(event) => setNewFamily(event.target.value)}
                onKeyDown={(event) => {
                  if (event.key === "Enter") openNewRow();
                }}
              />
              <select
                className="h-7 rounded-md border border-input bg-card py-0 pl-2 pr-7 text-xs shadow-xs"
                value={newRouting}
                disabled={busy}
                onChange={(event) => setNewRouting(event.target.value as "global" | "regional")}
              >
                <option value="global">global 요금</option>
                <option value="regional">리전 요금 (us.·eu.·apac.)</option>
              </select>
              <Button size="sm" className="h-7 text-xs" disabled={busy || !newFamily.trim()} onClick={openNewRow}>
                가격 입력
              </Button>
            </div>
          )}
          <div className="overflow-x-auto">
            <table className="w-full text-xs">
              <thead>
                <tr className="border-b border-border text-muted-foreground">
                  <th className="px-2 py-1.5 text-left font-medium">모델</th>
                  {TIERS.map((tier) => (
                    <th key={tier} className="px-2 py-1.5 text-right font-medium">
                      {TIER_LABEL[tier]}
                    </th>
                  ))}
                  <th className="w-24 px-2 py-1.5" />
                </tr>
              </thead>
              <tbody>
                {inUse.length === 0 && (
                  <tr>
                    <td colSpan={TIERS.length + 2} className="px-2 py-6 text-center text-muted-foreground">
                      이 스택에서 쓰는 모델이 없습니다.
                    </td>
                  </tr>
                )}
                {inUse.map(renderRow)}
                {others.length > 0 && (
                  <tr>
                    <td colSpan={TIERS.length + 2} className="px-0 pt-2">
                      <button
                        type="button"
                        className="flex items-center gap-1 px-2 py-1 text-xxs text-muted-foreground hover:text-foreground"
                        onClick={() => setShowOthers((value) => !value)}
                      >
                        <OthersChevron className="size-3.5" />
                        이 스택에서 쓰지 않는 모델 {others.length}개
                      </button>
                    </td>
                  </tr>
                )}
                {showOthers && others.map(renderRow)}
              </tbody>
            </table>
          </div>
        </Plot>
      </PlotCell>

      {candidates.length > 0 && (
        <PlotCell>
          <Plot
            title="확인할 가격 차이"
            hint="AWS 청구서나 공시 가격이 지금 값과 다른 항목입니다."
            actions={
              <Button size="sm" variant="outline" disabled={busy} onClick={() => void accept(candidates)}>
                모두 적용
              </Button>
            }
          >
            <table className="w-full text-xs">
              <thead>
                <tr className="border-b border-border text-muted-foreground">
                  <th className="px-2 py-1.5 text-left font-medium">모델</th>
                  <th className="px-2 py-1.5 text-left font-medium">항목</th>
                  <th className="px-2 py-1.5 text-right font-medium">지금</th>
                  <th className="px-2 py-1.5 text-right font-medium">새 값</th>
                  <th className="px-2 py-1.5 text-left font-medium">근거</th>
                  <th className="px-2 py-1.5 text-left font-medium">적용 시작일</th>
                  <th className="px-2 py-1.5" />
                </tr>
              </thead>
              <tbody>
                {candidates.map((c) => (
                  <tr key={candidateKey(c)} className="border-b border-border/50 last:border-0">
                    <td className="px-2 py-1.5">
                      {modelFamilyLabel(c.family)}
                      {c.routing === "regional" && <span className="ml-1 text-xxs text-muted-foreground">리전 요금</span>}
                    </td>
                    <td className="px-2 py-1.5">{TIER_LABEL[c.tier] ?? c.tier}</td>
                    <td className="px-2 py-1.5 text-right tabular-nums text-muted-foreground">
                      {c.current_usd_per_1m ? formatUsdPer1m(c.current_usd_per_1m) : "—"}
                    </td>
                    <td className="px-2 py-1.5 text-right font-medium tabular-nums">{formatUsdPer1m(c.usd_per_1m)}</td>
                    <td className="px-2 py-1.5 text-muted-foreground">{rateCandidateNote(c)}</td>
                    <td className="px-2 py-1.5 tabular-nums">{c.effective_from ?? today}</td>
                    <td className="px-2 py-1.5 text-right">
                      <Button size="sm" variant="ghost" className="h-7 text-xs" disabled={busy} onClick={() => void accept([c])}>
                        적용
                      </Button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </Plot>
        </PlotCell>
      )}

      {data.entries.length > 0 && (
        <FoldBand
          title="변경 이력"
          summary={`${data.entries.length}건`}
          hint="지우면 그 값으로 매긴 대화 비용이 이전 가격으로 다시 계산됩니다."
          defaultOpen={false}
        >
          <table className="w-full text-xs">
            <thead>
              <tr className="border-b border-border text-muted-foreground">
                <th className="px-2 py-1.5 text-left font-medium">모델</th>
                <th className="px-2 py-1.5 text-left font-medium">항목</th>
                <th className="px-2 py-1.5 text-right font-medium">가격</th>
                <th className="px-2 py-1.5 text-left font-medium">출처</th>
                <th className="px-2 py-1.5 text-left font-medium">적용 시작일</th>
                <th className="px-2 py-1.5 text-left font-medium">등록 시각</th>
                <th className="px-2 py-1.5" />
              </tr>
            </thead>
            <tbody>
              {data.entries.map((entry) => (
                <tr key={entry.key} className="border-b border-border/50 last:border-0">
                  <td className="px-2 py-1.5">
                    {modelFamilyLabel(entry.family)}
                    {entry.routing === "regional" && <span className="ml-1 text-xxs text-muted-foreground">리전 요금</span>}
                  </td>
                  <td className="px-2 py-1.5">{TIER_LABEL[entry.tier] ?? entry.tier}</td>
                  <td className="px-2 py-1.5 text-right tabular-nums">{formatUsdPer1m(entry.usd_per_1m)}</td>
                  <td className="px-2 py-1.5 text-muted-foreground">{rateSourceLabel(entry.source)}</td>
                  <td className="px-2 py-1.5 tabular-nums">{entry.effective_from}</td>
                  <td className="px-2 py-1.5 tabular-nums text-muted-foreground">
                    {entry.registered_at ? entry.registered_at.slice(0, 16).replace("T", " ") : "—"}
                  </td>
                  <td className="px-2 py-1.5 text-right">
                    <Button
                      size="sm"
                      variant="ghost"
                      className="h-7 text-destructive"
                      disabled={busy}
                      title="이 항목을 지우고 해당 대화의 비용을 다시 계산합니다"
                      onClick={() => void run(() => deleteRate(entry.key), "가격 삭제")}
                    >
                      <Trash className="size-3.5" />
                    </Button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </FoldBand>
      )}
    </>
  );
}
