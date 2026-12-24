"use client";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Check, MessagesSquare } from "lucide-react";
import { isChattable, type RegistryRecordSummary } from "@/lib/registry";
import { cn } from "@/lib/utils";
import { StatusBadge } from "./shared";
import { TypeMarker } from "./types";

interface RecordCardProps {
  record: RegistryRecordSummary;
  isSelected: boolean;
  onOpenDetail: (recordId: string) => void;
  onChat: (record: RegistryRecordSummary) => void;
  /** Index in the grid, used to stagger the entrance animation. */
  index?: number;
}

/**
 * Up to two metadata values to show on the card. `team` and `tier` are the keys
 * people filter by, so they win; otherwise the first two string values stand in.
 * Booleans are left out: a bare "Yes" chip says nothing without its key.
 */
function metadataChips(
  meta: RegistryRecordSummary["custom_metadata"]
): Array<[string, string]> {
  if (!meta) return [];
  const strings = Object.entries(meta).filter(
    (entry): entry is [string, string] => typeof entry[1] === "string" && entry[1] !== ""
  );
  const preferred = ["team", "tier"];
  const ranked = [
    ...preferred.flatMap((key) => strings.filter(([k]) => k === key)),
    ...strings.filter(([k]) => !preferred.includes(k)),
  ];
  return ranked.slice(0, 2);
}

/**
 * A registry record.
 *
 * Laid out as header / meta / action at 1rem padding — the previous version used
 * CardHeader+CardContent at 1.5rem each, which spent roughly a third of the
 * card's height on padding alone and pushed the action button off-screen in a
 * three-column grid.
 */
export function RecordCard({
  record,
  isSelected,
  onOpenDetail,
  onChat,
  index = 0,
}: RecordCardProps) {
  const chattable = isChattable(record);
  const chips = metadataChips(record.custom_metadata);
  return (
    <Card
      style={{ "--i": index } as React.CSSProperties}
      className={cn(
        "group animate-rise flex flex-col overflow-hidden",
        "transition-[border-color,background-color,box-shadow] duration-150 ease-snap",
        isSelected
          ? "border-primary bg-primary-tint/50"
          : "hover:border-border-strong hover:shadow-md"
      )}
    >
      {/* The whole upper block is the hit target for the detail panel, so the
          title and description don't each need their own affordance. */}
      <button
        type="button"
        onClick={() => onOpenDetail(record.record_id)}
        className="flex flex-1 flex-col gap-1.5 px-5 pb-3 pt-5 text-left outline-none focus-visible:bg-accent/60"
      >
        <div className="flex items-start gap-2">
          <TypeMarker type={record.descriptor_type} className="mt-px" />
          <span className="min-w-0 flex-1 truncate text-base font-semibold tracking-tight">
            {record.name}
          </span>
          {isSelected && (
            <span className="flex shrink-0 items-center gap-1 text-xxs font-semibold uppercase tracking-wide text-primary">
              <Check className="size-3" />
              선택됨
            </span>
          )}
        </div>
        {record.description && (
          <p className="line-clamp-2 text-xs leading-normal text-muted-foreground">
            {record.description}
          </p>
        )}
      </button>

      {chips.length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5 px-5 pb-4">
          {chips.map(([key, value]) => (
            <Badge key={key} shape="tag" variant="outline">
              {key}: {value}
            </Badge>
          ))}
        </div>
      )}

      {/* Footer strip: what the thing is on the left, what you can do with it
          on the right. A full-width button on every agent card turned the grid
          into a wall of identical buttons; a compact one in a fixed corner is
          as easy to hit and lets the names carry the page. */}
      <div className="flex min-h-12 items-center gap-1.5 border-t border-border/70 px-5 py-2.5">
        <div className="flex min-w-0 flex-1 flex-wrap items-center gap-1.5">
          {record.descriptor_type && (
            <Badge shape="code" variant="outline">
              {record.descriptor_type}
            </Badge>
          )}
          {record.harness_arn && (
            <Badge shape="tag" variant="default">
              하네스
            </Badge>
          )}
          {record.auto_detected && (
            <Badge shape="tag" variant="secondary">
              자동 감지
            </Badge>
          )}
          <StatusBadge status={record.status} />
        </div>
        {record.version && (
          <Badge shape="count" variant="secondary">
            v{record.version}
          </Badge>
        )}
        {chattable && (
          <Button
            size="sm"
            variant={isSelected ? "default" : "outline"}
            className="h-7 px-2.5 text-xs"
            onClick={() => onChat(record)}
          >
            <MessagesSquare className="size-3.5" />
            {isSelected ? "채팅 열기" : "채팅"}
          </Button>
        )}
      </div>
    </Card>
  );
}
