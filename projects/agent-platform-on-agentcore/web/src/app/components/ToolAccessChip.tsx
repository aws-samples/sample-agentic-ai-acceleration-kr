"use client";

import { Wrench } from "lucide-react";
import { useQueryState } from "nuqs";
import { useEffect, useState } from "react";
import useSWR from "swr";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { Label } from "@/components/ui/label";
import { cn } from "@/lib/utils";
import {
  cancelToolGrantRequest,
  fetchToolAccess,
  requestToolGrant,
  type ToolAccessRow,
} from "@/lib/toolAccess";
import { useChatContext } from "@/providers/ChatProvider";
import {
  OPEN_TOOL_ACCESS_EVENT,
  REQUEST_DAYS,
  accessLine,
  canSubmitRequest,
  chipLabel,
} from "./toolAccess.mjs";

/**
 * How many of the platform gateway's tools the signed-in person may use with
 * the selected agent, and why each one is or is not available.
 *
 * Display only: the turn pass and the identity gate decide. A failed read
 * hides the chip rather than raising an error, since nothing here is needed to
 * chat. After a request or a cancel the list is read again instead of patched,
 * so what shows is what the server holds.
 */
export function ToolAccessChip({ className }: { className?: string }) {
  const { agentConfig } = useChatContext();
  const [threadId] = useQueryState("threadId");
  const recordId = agentConfig?.registryRecordId;
  const [open, setOpen] = useState(false);
  // The tool whose request form is open, and its draft.
  const [asking, setAsking] = useState<string | null>(null);
  const [reason, setReason] = useState("");
  const [days, setDays] = useState(REQUEST_DAYS[0]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Re-read when the selected agent changes; SWR keys the cache by record.
  const { data: access, mutate } = useSWR(
    recordId ? ["tool-access", recordId] : null,
    ([, id]) => fetchToolAccess(id),
    { shouldRetryOnError: false, revalidateOnFocus: false }
  );

  // Re-read on every open, so an admin's decision shows without a reload.
  useEffect(() => {
    if (open) void mutate();
  }, [open, mutate]);

  // A denied tool call in the transcript opens this same list.
  useEffect(() => {
    const onOpen = () => setOpen(true);
    window.addEventListener(OPEN_TOOL_ACCESS_EVENT, onOpen);
    return () => window.removeEventListener(OPEN_TOOL_ACCESS_EVENT, onOpen);
  }, []);

  // Another agent means another list; drop a half-written request.
  useEffect(() => {
    setAsking(null);
    setError(null);
  }, [recordId]);

  const label = chipLabel(access);
  if (!recordId || !label || !access?.available) return null;

  const logOnly = access.mode === "log_only";
  const now = Math.floor(Date.now() / 1000);

  const run = async (call: () => Promise<unknown>, done?: () => void) => {
    setBusy(true);
    setError(null);
    try {
      await call();
      done?.();
      await mutate();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  const startAsking = (tool: string) => {
    setAsking(tool);
    setReason("");
    setDays(REQUEST_DAYS[0]);
    setError(null);
  };

  const submit = (tool: string) =>
    run(
      () =>
        requestToolGrant({
          tool,
          reason: reason.trim(),
          days,
          ...(threadId ? { thread_id: threadId } : {}),
          record_id: recordId,
        }),
      () => setAsking(null)
    );

  const row = (t: ToolAccessRow) => (
    <li key={t.tool} className="py-1.5">
      <div className="flex items-baseline justify-between gap-3">
        <span
          className={cn(
            "min-w-0 truncate font-mono text-xs",
            !t.allowed && "text-muted-foreground"
          )}
          title={t.tool}
        >
          {t.tool}
        </span>
        <span className="shrink-0 text-xxs text-muted-foreground">
          {accessLine(t, now)}
        </span>
      </div>
      {t.request ? (
        <div className="mt-1 flex items-center justify-between gap-2">
          <span className="text-xxs text-muted-foreground">승인 대기</span>
          <Button
            variant="ghost"
            size="sm"
            className="h-6 px-2 text-xxs"
            disabled={busy}
            onClick={() => run(() => cancelToolGrantRequest(t.tool, t.request!))}
          >
            취소
          </Button>
        </div>
      ) : t.requestable && asking !== t.tool ? (
        <Button
          variant="outline"
          size="sm"
          className="mt-1 h-6 px-2 text-xxs"
          onClick={() => startAsking(t.tool)}
        >
          권한 요청
        </Button>
      ) : null}
      {asking === t.tool && !t.request && (
        <div className="mt-1.5 grid gap-1.5">
          <Label htmlFor={`ta-reason-${t.tool}`} className="text-xxs">
            사유
          </Label>
          <Textarea
            id={`ta-reason-${t.tool}`}
            rows={2}
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            placeholder="어디에 쓰는지 10자 이상"
            className="text-xs"
          />
          <div className="flex items-center justify-between gap-2">
            <div role="group" aria-label="기간" className="flex gap-1">
              {REQUEST_DAYS.map((d) => (
                <Button
                  key={d}
                  type="button"
                  size="sm"
                  variant={d === days ? "default" : "outline"}
                  className="h-6 px-2 text-xxs"
                  aria-pressed={d === days}
                  onClick={() => setDays(d)}
                >
                  {d}일
                </Button>
              ))}
            </div>
            <div className="flex gap-1">
              <Button
                variant="ghost"
                size="sm"
                className="h-6 px-2 text-xxs"
                onClick={() => setAsking(null)}
              >
                닫기
              </Button>
              <Button
                size="sm"
                className="h-6 px-2 text-xxs"
                disabled={busy || !canSubmitRequest(reason)}
                onClick={() => submit(t.tool)}
              >
                요청
              </Button>
            </div>
          </div>
        </div>
      )}
    </li>
  );

  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <button
          type="button"
          className={cn(
            "flex h-8 items-center gap-1.5 rounded-md border border-border",
            "bg-card px-2.5 text-xs font-medium text-foreground transition-colors hover:bg-accent",
            className
          )}
          aria-label="내가 쓸 수 있는 도구"
        >
          <Wrench className="h-3.5 w-3.5 flex-shrink-0" />
          {label}
          {logOnly && (
            <span className="text-xxs font-normal text-muted-foreground">
              기록만 하는 중
            </span>
          )}
        </button>
      </PopoverTrigger>

      <PopoverContent align="end" side="top" className="w-96 space-y-2 p-3">
        <div className="flex items-baseline justify-between gap-2">
          <p className="text-xs font-semibold">{label}</p>
          {logOnly && (
            <span className="text-xxs text-muted-foreground">기록만 하는 중</span>
          )}
        </div>
        <ul className="m-0 max-h-72 list-none divide-y divide-border/60 overflow-auto p-0">
          {access.tools.map(row)}
        </ul>
        {error && (
          <p role="alert" className="text-xxs text-destructive">
            {error}
          </p>
        )}
        <p className="text-xxs text-muted-foreground">
          이 목록은 플랫폼 게이트웨이의 도구만 다룹니다.
        </p>
      </PopoverContent>
    </Popover>
  );
}
