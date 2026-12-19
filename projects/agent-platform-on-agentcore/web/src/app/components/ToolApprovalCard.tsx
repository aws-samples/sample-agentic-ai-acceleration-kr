"use client";

import { ShieldQuestion } from "lucide-react";
import React, { useEffect, useRef, useState } from "react";

import { JsonTree } from "@/app/components/JsonTree";
import type { ToolCall } from "@/app/types/types";
import { Button } from "@/components/ui/button";
import { approvalInput, inputNote, remainingText } from "@/hooks/toolApproval.mjs";
import { decideToolApproval, type ToolApprovalChoice } from "@/lib/toolApprovals";

/**
 * "May this tool run?" — shown in place of a tool call that is waiting on the
 * person in the chat.
 *
 * The agent's builder marked this tool, so the harness is holding the call
 * until it is answered. What is shown is what will run: the input here is the
 * one the harness is holding, not a description of it.
 *
 * The card never settles itself. It sends the answer and waits for the stream
 * to report the outcome, because the answer may also come from elsewhere (a
 * second tab, a Stop, the time limit) and there must be one source for it.
 */
interface Props {
  toolCall: ToolCall;
  threadId?: string;
}

export const ToolApprovalCard = React.memo<Props>(function ToolApprovalCard({ toolCall, threadId }) {
  const request = toolCall.approvalRequest;
  const [sending, setSending] = useState<ToolApprovalChoice | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [now, setNow] = useState(() => Date.now());

  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, []);

  // The turn is waiting on this card, so keyboard users are taken to it — but
  // never out of a field they are typing in.
  const actions = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const active = document.activeElement;
    const typing =
      (active instanceof HTMLTextAreaElement || active instanceof HTMLInputElement) && active.value.trim() !== "";
    if (!typing) actions.current?.querySelector("button")?.focus({ preventScroll: true });
  }, []);

  if (!request) return null;

  const shown = approvalInput(request.input);
  const note = inputNote(request.inputTruncated);
  const remaining = remainingText(request.expiresAt, now);

  const answer = async (decision: ToolApprovalChoice) => {
    if (!threadId || sending) return;
    setSending(decision);
    setError(null);
    try {
      const result = await decideToolApproval(threadId, toolCall.id, decision);
      if (!result.settled) {
        setError(result.message ?? "요청을 보내지 못했습니다.");
        setSending(null);
      }
      // Settled: the buttons stay disabled until the stream replaces the card.
    } catch {
      setError("요청을 보내지 못했습니다. 다시 시도해 주세요.");
      setSending(null);
    }
  };

  const disabled = !threadId || sending !== null;

  return (
    <div
      role="group"
      aria-label="도구 실행 확인"
      className="w-full overflow-hidden rounded-md border border-warning/40 bg-card"
    >
      {/* Announced once when the card appears; the visible heading says the same. */}
      <span role="alert" className="sr-only">
        {request.toolName || toolCall.name} 도구를 실행하기 전에 확인이 필요합니다.
      </span>
      <div className="flex items-center justify-between gap-2 border-b border-border px-3 py-2">
        <span className="flex min-w-0 items-center gap-1.5 text-sm font-medium text-foreground">
          <ShieldQuestion size={15} className="shrink-0 text-warning" aria-hidden />
          <span className="truncate">
            <span className="font-mono text-[13px]">{request.toolName || toolCall.name}</span> 실행을 허용할까요?
          </span>
        </span>
        {remaining && (
          <span className="shrink-0 text-xs text-muted-foreground" aria-live="off">
            {remaining}
          </span>
        )}
      </div>

      <div className="max-h-64 overflow-auto px-3 py-2">
        {shown.json ? (
          <JsonTree value={shown.json} collapsed={3} />
        ) : (
          <pre className="whitespace-pre-wrap break-words font-mono text-xs text-foreground">{shown.text}</pre>
        )}
        {note && <p className="mt-1.5 text-xs text-muted-foreground">{note}</p>}
      </div>

      <div ref={actions} className="flex flex-wrap items-center gap-2 border-t border-border px-3 py-2">
        <Button size="sm" disabled={disabled} onClick={() => answer("allow_once")}>
          이번만 허용
        </Button>
        <Button size="sm" variant="outline" disabled={disabled} onClick={() => answer("allow_for_thread")}>
          이 대화에서 계속 허용
        </Button>
        <Button size="sm" variant="outline" disabled={disabled} onClick={() => answer("deny")}>
          거부
        </Button>
        {error && (
          <span role="alert" className="text-xs text-destructive">
            {error}
          </span>
        )}
      </div>
    </div>
  );
});
