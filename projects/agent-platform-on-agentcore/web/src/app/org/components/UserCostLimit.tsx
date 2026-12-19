"use client";

import { LoaderCircle } from "lucide-react";
import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { fetchOrgUser, updateOrgUser, type CostLimitMode, type OrgUser, type UserCostLimit as Limit } from "@/lib/org";
import { budgetLabel, budgetTone, formatUsd } from "../teamBudget.mjs";
import { ToneBadge } from "./ToneBadge";

const usd = (v: number) => `$${v.toFixed(2)}`;

/** What the person is under right now, in one phrase. */
function limitText(limit: Limit | null): string {
  if (!limit) return "한도를 읽지 못했습니다";
  if (limit.mode === "unlimited") return "한도 없음";
  if (limit.effective_usd === null) return "한도 없음 (기본값 미설정)";
  return `한도 ${usd(limit.effective_usd)}${limit.mode === "default" ? " (기본값)" : ""}`;
}

/**
 * One person's daily cost limit in the user sheet: today's spend against the
 * limit they are under, and the control that changes it. Stored by the server
 * under the person's `sub`, not in the IdP, so it is editable for Entra people
 * as well. The server refuses their next turn once today's spend reaches it.
 */
export function UserCostLimit({ user, onChanged }: { user: OrgUser; onChanged: () => void }) {
  const [limit, setLimit] = useState<Limit | null>(user.cost_limit);
  const [today, setToday] = useState<number | null>(null);
  const [mode, setMode] = useState<CostLimitMode>(user.cost_limit?.mode ?? "default");
  const [amount, setAmount] = useState(user.cost_limit?.usd?.toString() ?? "");
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  // The list row has the limit but not today's spend; the single-user read has both.
  useEffect(() => {
    let live = true;
    setLimit(user.cost_limit); setToday(null); setNote(null); setError(null);
    setMode(user.cost_limit?.mode ?? "default"); setAmount(user.cost_limit?.usd?.toString() ?? "");
    fetchOrgUser(user.sub).then((u) => {
      if (!live) return;
      setToday(u.today_cost_micros ?? null);
      setLimit(u.cost_limit);
    }).catch(() => undefined);
    return () => { live = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [user.sub]);

  const save = async () => {
    setBusy(true); setNote(null); setError(null);
    try {
      const saved = await updateOrgUser(user.sub, {
        cost_limit: mode === "custom" ? { mode, usd: Number(amount) } : { mode },
      });
      setLimit(saved.cost_limit); setToday(saved.today_cost_micros ?? null);
      setNote("저장됨"); onChanged();
    } catch (e) { setError(e instanceof Error ? e.message : String(e)); }
    finally { setBusy(false); }
  };

  const tone = budgetTone(today, null, limit?.effective_usd ?? null);
  const word = budgetLabel(tone.tone);

  return (
    <section className="mt-6 grid gap-2 border-t pt-4">
      <h4 className="text-sm font-semibold">일일 비용 한도</h4>
      {/* A div, not a p: the badge renders a div, which a paragraph cannot hold. */}
      <div className="flex items-center gap-1.5 text-xs text-muted-foreground">
        오늘 {formatUsd(today)} · {limitText(limit)}
        {word && <ToneBadge label={word} tone={tone.tone} />}
      </div>
      <div className="flex items-center gap-2">
        <select className="h-8 w-36 rounded-md border border-input bg-card py-0 pl-2 pr-8 text-xs shadow-xs"
          value={mode} onChange={(e) => setMode(e.target.value as CostLimitMode)} aria-label="한도 방식">
          <option value="default">기본값 따름</option>
          <option value="custom">개인 한도</option>
          <option value="unlimited">한도 없음</option>
        </select>
        {mode === "custom" && (
          <Input className="h-8 w-28" type="number" min="0" step="0.5" placeholder="USD" aria-label="개인 한도 (USD)"
            value={amount} onChange={(e) => setAmount(e.target.value)} />
        )}
        <Button size="sm" variant="outline" disabled={busy || (mode === "custom" && !(Number.isFinite(Number(amount)) && Number(amount) > 0))} onClick={save}>
          {busy && <LoaderCircle className="mr-1 size-3 animate-spin" />}한도 저장
        </Button>
        {note && <span className="text-xxs text-muted-foreground">{note}</span>}
        {error && <span className="text-xxs text-destructive">{error}</span>}
      </div>
    </section>
  );
}
