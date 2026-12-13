"use client";

import { GripVertical } from "lucide-react";
import { useState } from "react";
import * as ResizablePrimitive from "react-resizable-panels";

import { cn } from "@/lib/utils";

/*
 * react-resizable-panels 4 replaced v3's `autoSaveId` with explicit persistence:
 * the group takes a `defaultLayout` and reports `onLayoutChanged`. The storage
 * key and JSON shape are v3's (`react-resizable-panels:<id>` → { [panelId]: %
 * }), so a layout saved before the upgrade is still honoured.
 */
const STORAGE_PREFIX = "react-resizable-panels:";

function readSavedLayout(id: string): ResizablePrimitive.Layout | undefined {
  if (typeof window === "undefined") return undefined;
  try {
    const raw = window.localStorage.getItem(STORAGE_PREFIX + id);
    const parsed: unknown = raw ? JSON.parse(raw) : undefined;
    if (!parsed || typeof parsed !== "object") return undefined;
    // v4 stores { [panelId]: percent }. v3 stored { "<ids>": { layout: [...] } },
    // which is not a Layout; reject it rather than hand v4 a shape it misreads.
    const entries = Object.entries(parsed);
    if (!entries.every(([, size]) => typeof size === "number")) return undefined;
    return parsed as ResizablePrimitive.Layout;
  } catch {
    return undefined;
  }
}

function writeSavedLayout(id: string, layout: ResizablePrimitive.Layout) {
  try {
    window.localStorage.setItem(STORAGE_PREFIX + id, JSON.stringify(layout));
  } catch {
    // Storage full or disabled: the layout just is not remembered.
  }
}

type ResizablePanelGroupProps = React.ComponentProps<typeof ResizablePrimitive.Group> & {
  autoSaveId?: string;
};

const ResizablePanelGroup = ({
  className,
  autoSaveId,
  orientation = "horizontal",
  defaultLayout,
  onLayoutChanged,
  ...props
}: ResizablePanelGroupProps) => {
  // Read once on mount, as v3's autoSaveId did.
  const [savedLayout] = useState(() =>
    autoSaveId ? readSavedLayout(autoSaveId) : undefined
  );
  return (
    <ResizablePrimitive.Group
      // v4 emits no direction attribute; the handle and group styles key on it.
      data-panel-group-direction={orientation}
      className={cn(
        "flex h-full w-full data-[panel-group-direction=vertical]:flex-col",
        className
      )}
      orientation={orientation}
      defaultLayout={defaultLayout ?? savedLayout}
      onLayoutChanged={(layout, meta) => {
        if (autoSaveId) writeSavedLayout(autoSaveId, layout);
        onLayoutChanged?.(layout, meta);
      }}
      {...props}
    />
  );
};

const ResizablePanel = ResizablePrimitive.Panel;

const ResizableHandle = ({
  withHandle,
  className,
  ...props
}: React.ComponentProps<typeof ResizablePrimitive.Separator> & {
  withHandle?: boolean;
}) => (
  // v4 puts the group's orientation on the separator as aria-orientation (the
  // perpendicular axis: a vertical bar between horizontal panels). v3 used a
  // data-panel-group-direction attribute here, which v4 no longer renders.
  <ResizablePrimitive.Separator
    className={cn(
      "relative flex w-px items-center justify-center bg-border after:absolute after:inset-y-0 after:left-1/2 after:w-1 after:-translate-x-1/2 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring focus-visible:ring-offset-1 aria-[orientation=horizontal]:h-px aria-[orientation=horizontal]:w-full aria-[orientation=horizontal]:after:left-0 aria-[orientation=horizontal]:after:h-1 aria-[orientation=horizontal]:after:w-full aria-[orientation=horizontal]:after:-translate-y-1/2 aria-[orientation=horizontal]:after:translate-x-0 [&[aria-orientation=horizontal]>div]:rotate-90",
      className
    )}
    {...props}
  >
    {withHandle && (
      <div className="z-10 flex h-4 w-3 items-center justify-center rounded-sm border bg-border">
        <GripVertical className="h-2.5 w-2.5" />
      </div>
    )}
  </ResizablePrimitive.Separator>
);

export { ResizablePanelGroup, ResizablePanel, ResizableHandle };
