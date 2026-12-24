"use client";

import { useEffect, useState } from "react";
import { LoaderCircle } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { REVIEW_ITEMS, reviewComplete } from "../reviewChecklist.mjs";

interface ApproveDialogProps {
  /** The record being approved; null closes the dialog. */
  target: { id: string; name: string; digest?: string | null } | null;
  onClose: () => void;
  /** Sends the approval with the confirmed items. Rejects with the server's reason. */
  onApprove: (id: string, review: string[], digest?: string | null) => Promise<void>;
}

/**
 * Approval is a decision about what the record can reach, so the button is not
 * enough: the approver confirms the three review items first. The server
 * refuses an approval without them and records which were confirmed.
 */
export function ApproveDialog({ target, onClose, onApprove }: ApproveDialogProps) {
  const [ticked, setTicked] = useState<string[]>([]);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // A fresh review for each record: ticks must not carry over from the last one.
  useEffect(() => {
    setTicked([]);
    setError(null);
  }, [target?.id]);

  const toggle = (key: string) =>
    setTicked((prev) => (prev.includes(key) ? prev.filter((k) => k !== key) : [...prev, key]));

  const approve = async () => {
    if (!target) return;
    setSaving(true);
    setError(null);
    try {
      await onApprove(target.id, ticked, target.digest);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setSaving(false);
    }
  };

  return (
    <Dialog open={target !== null} onOpenChange={(open) => !open && !saving && onClose()}>
      <DialogContent className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle>레코드 승인</DialogTitle>
          <DialogDescription>
            &lsquo;{target?.name}&rsquo; 승인 후에는 모든 팀의 에이전트가 쓸 수 있습니다.
          </DialogDescription>
        </DialogHeader>
        <ul className="space-y-2">
          {REVIEW_ITEMS.map((item) => (
            <li key={item.key}>
              <label className="flex cursor-pointer items-start gap-2.5 rounded-md border p-2.5 text-sm hover:bg-muted/50">
                <input
                  type="checkbox"
                  className="mt-0.5 size-4 accent-primary"
                  checked={ticked.includes(item.key)}
                  onChange={() => toggle(item.key)}
                  disabled={saving}
                />
                <span>
                  <span className="font-medium">{item.label}</span>
                  <span className="block text-muted-foreground">{item.hint}</span>
                </span>
              </label>
            </li>
          ))}
        </ul>
        {error && <p className="text-sm text-destructive">{error}</p>}
        <DialogFooter>
          <Button variant="outline" onClick={onClose} disabled={saving}>
            취소
          </Button>
          <Button onClick={() => void approve()} disabled={saving || !reviewComplete(ticked)}>
            {saving && <LoaderCircle className="size-3.5 animate-spin" />}
            승인
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
