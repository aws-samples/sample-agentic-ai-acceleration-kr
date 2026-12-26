"use client";

import { ListOrdered, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import type { QueuedTurn } from "@/lib/api-types";
import { extractStringFromMessageContent } from "@/app/utils/utils";

interface QueuedTurnsProps {
  items: QueuedTurn[];
  /** Nothing is running, so nothing will start these by itself. */
  held: boolean;
  onRemove: (messageId: string) => void;
  onSend: (turn: QueuedTurn) => void;
}

/** Requests waiting for the turn in flight, above the composer they came from. */
export function QueuedTurns({ items, held, onRemove, onSend }: QueuedTurnsProps) {
  if (items.length === 0) return null;
  return (
    <div className="border-b border-border px-5 py-2" aria-label="예약한 요청">
      <div className="flex items-center gap-1.5 text-xxs font-semibold text-muted-foreground">
        <ListOrdered size={13} />
        {held ? "보류된 요청" : "다음 요청"} {items.length}개
      </div>
      <ul className="mt-1 space-y-0.5">
        {items.map((turn, index) => {
          const text = extractStringFromMessageContent(turn.message) || "첨부 파일";
          return (
            <li key={turn.message.id} className="flex items-center gap-2 text-sm">
              <span className="min-w-0 flex-1 truncate" title={text}>{text}</span>
              {held && index === 0 && (
                <Button type="button" variant="ghost" size="sm" onClick={() => onSend(turn)}>
                  이어서 보내기
                </Button>
              )}
              <Button
                type="button"
                variant="ghost"
                size="icon"
                onClick={() => onRemove(turn.message.id)}
                aria-label={`예약 취소: ${text}`}
              >
                <X size={14} />
              </Button>
            </li>
          );
        })}
      </ul>
    </div>
  );
}
