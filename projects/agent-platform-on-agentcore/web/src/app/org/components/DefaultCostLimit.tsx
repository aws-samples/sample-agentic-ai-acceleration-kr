"use client";

import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { fetchBudget, orgErrorMessage, updateBudget } from "@/lib/org";

/**
 * The org-wide daily cost limit per person, the rail's "기본 비용 한도" page.
 * Everyone without their own limit is under it — admins and people in no team
 * included. Empty means no default. A person's own limit is set in their sheet.
 */
export function DefaultCostLimit({ onChanged }: { onChanged: () => void }) {
  const [stored, setStored] = useState<number | null | undefined>(undefined); // undefined = not read yet
  const [value, setValue] = useState("");
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    fetchBudget().then((b) => {
      if (!live) return;
      setStored(b.user_daily_limit_usd);
      setValue(b.user_daily_limit_usd?.toString() ?? "");
    }).catch((e) => live && setError(orgErrorMessage(e)));
    return () => { live = false; };
  }, []);

  const next = value.trim() === "" ? null : Number(value);
  // Finite as well as positive: `1e400` parses to Infinity, which JSON sends as
  // null — and null means "clear the default".
  const valid = next === null || (Number.isFinite(next) && next > 0);
  const dirty = stored !== undefined && next !== stored;

  const save = async () => {
    setBusy(true); setNote(null); setError(null);
    try {
      const saved = await updateBudget(next);
      setStored(saved.user_daily_limit_usd);
      setValue(saved.user_daily_limit_usd?.toString() ?? "");
      setNote("저장됨"); onChanged();
    } catch (e) { setError(orgErrorMessage(e)); }
    finally { setBusy(false); }
  };

  return (
    <div className="grid max-w-xl gap-2">
      <p className="text-xxs text-muted-foreground">개인 한도가 없는 사람 모두에게 적용되고, 넘으면 그날 새 대화가 막힙니다.</p>
      <Label htmlFor="default-cost-limit" className="text-xs">1인 일일 비용 한도 (USD)</Label>
      <div className="flex items-center gap-2">
        <Input id="default-cost-limit" className="h-8 w-32" type="number" min="0" step="0.5" placeholder="없음"
          disabled={stored === undefined} value={value} onChange={(e) => { setValue(e.target.value); setNote(null); }} />
        <Button size="sm" disabled={busy || !dirty || !valid} onClick={save}>저장</Button>
        {error ? <span className="text-xxs text-destructive">{error}</span> : note && <span className="text-xxs text-muted-foreground">{note}</span>}
      </div>
    </div>
  );
}
