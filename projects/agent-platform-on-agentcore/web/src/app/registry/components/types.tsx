"use client";

import { Bot, Boxes, Puzzle, Wrench } from "lucide-react";
import type { LucideIcon } from "lucide-react";
import { cn } from "@/lib/utils";
import type { DescriptorType } from "@/lib/registry";

/**
 * The four record types, with the icon and tone that identify each.
 *
 * Single source of truth for both the filter chips and the per-card marker, so a
 * type can never be drawn one way in the toolbar and another way in the grid.
 *
 * Deliberately lucide icons rather than emoji: emoji are rendered by the OS, so
 * they change shape between platforms, ignore the theme entirely, and sit on
 * their own baseline — none of which survives next to 11px metadata.
 */
export interface TypeDescriptor {
  type: DescriptorType;
  /** Filter-chip label. Also the group name on the team page. */
  label: string;
  /** Hover title for the marker (a card describes one thing). */
  noun: string;
  icon: LucideIcon;
  /** Glyph colour for the card marker: one hue per type, on a neutral tile. */
  tone: string;
}

export const TYPE_OPTIONS: TypeDescriptor[] = [
  {
    type: "A2A",
    label: "에이전트",
    noun: "에이전트",
    icon: Bot,
    tone: "text-primary",
  },
  {
    type: "AGENT_SKILLS",
    label: "스킬",
    noun: "스킬",
    icon: Puzzle,
    tone: "text-success",
  },
  {
    type: "MCP",
    label: "MCP",
    noun: "MCP",
    icon: Wrench,
    tone: "text-info",
  },
  {
    type: "CUSTOM",
    label: "커스텀",
    noun: "커스텀",
    icon: Boxes,
    tone: "text-warning",
  },
];

const BY_TYPE = new Map(TYPE_OPTIONS.map((option) => [option.type, option]));

/** The descriptor for a record's type, or null for an unrecognised one. */
export function typeDescriptor(
  type?: string | null
): TypeDescriptor | undefined {
  return type ? BY_TYPE.get(type as DescriptorType) : undefined;
}

/**
 * The square type marker that leads a record's name.
 *
 * A card's type used to be readable only from the `A2A` / `MCP` chip below the
 * description, which meant scanning a grid for "just the skills" was a
 * word-by-word read. The icon puts it at the start of the line the eye lands on
 * first.
 */
export function TypeMarker({
  type,
  className,
}: {
  type?: string | null;
  className?: string;
}) {
  const descriptor = typeDescriptor(type);
  if (!descriptor) return null;
  const Icon = descriptor.icon;

  return (
    <span
      // The type also appears as a chip in the row below, so this is decorative
      // to a screen reader rather than a second announcement of the same fact.
      aria-hidden
      title={descriptor.noun}
      className={cn(
        // Hue on the glyph only, on a neutral hairline tile: a grid can still
        // be scanned by type without a coloured fill shouting from every card.
        "flex size-6 shrink-0 items-center justify-center rounded-md border border-border bg-card",
        descriptor.tone,
        className
      )}
    >
      <Icon className="size-3.5" />
    </span>
  );
}
