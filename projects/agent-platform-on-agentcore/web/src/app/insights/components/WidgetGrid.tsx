"use client";

import {
  DndContext,
  closestCenter,
  KeyboardSensor,
  PointerSensor,
  useSensor,
  useSensors,
  DragEndEvent,
} from "@dnd-kit/core";
import {
  arrayMove,
  SortableContext,
  sortableKeyboardCoordinates,
  verticalListSortingStrategy,
} from "@dnd-kit/sortable";
import { CSS } from "@dnd-kit/utilities";
import { useSortable } from "@dnd-kit/sortable";
import { GripVertical, ChartColumn } from "lucide-react";
import { cn } from "@/lib/utils";
import { EmptyState } from "@/app/components/PageHeader";
import { spanClass, visibleWidgets } from "../layoutModel.mjs";
import type { WidgetId, WidgetConfig } from "../widgetRegistry";

interface Widget {
  id: string;
  span: string;
  visible: boolean;
}

interface WidgetGridProps {
  widgets: Widget[];
  registry: Record<WidgetId, WidgetConfig>;
  onLayoutChange: (newWidgets: Widget[]) => void;
}

function SortableWidgetItem({
  id,
  widget,
  config,
  sortable,
}: {
  id: string;
  widget: Widget;
  config: WidgetConfig;
  sortable: boolean;
}) {
  const {
    attributes,
    listeners,
    setNodeRef,
    transform,
    transition,
    isDragging,
  } = useSortable({
    id,
    disabled: !sortable,
    strategy: verticalListSortingStrategy,
  });

  const style = {
    transform: CSS.Transform.toString(transform),
    transition,
    opacity: isDragging ? 0.5 : 1,
  };

  const content = config.render();
  if (!content) {
    return null;
  }

  return (
    <div
      ref={setNodeRef}
      style={style}
      className={cn(
        "min-w-0 rounded-lg border border-border bg-card text-card-foreground shadow-xs",
        spanClass(widget.span),
        widget.span === "half" && "@max-2xl:col-span-2",
      )}
    >
      <div className="flex items-center justify-between gap-2 border-b border-border px-4 py-3">
        <h3 className="text-base font-semibold tracking-tight">{config.title}</h3>
        {sortable && (
          <button type="button"
            className="cursor-grab rounded p-1 text-muted-foreground hover:bg-muted focus-visible:outline-ring active:cursor-grabbing"
            {...attributes} {...listeners} aria-label={`${config.title} 순서 변경`}>
            <GripVertical className="size-4" />
          </button>
        )}
      </div>
      {/*
       * `@container` so the plots inside size against this card, not the viewport.
       * A widget the reader dragged down to `half` is ~600px wide on a 1600px
       * screen, and `lg:grid-cols-2` inside it read the screen: two plots at 260px
       * each, side by side, in a card that had room for one.
       */}
      <div className="@container p-4">{content}</div>
    </div>
  );
}

export function WidgetGrid({
  widgets,
  registry,
  onLayoutChange,
}: WidgetGridProps) {
  const sensors = useSensors(
    useSensor(PointerSensor),
    useSensor(KeyboardSensor, {
      coordinateGetter: sortableKeyboardCoordinates,
    }),
  );

  const visible = visibleWidgets(widgets);

  const handleDragEnd = (event: DragEndEvent) => {
    const { active, over } = event;
    if (over && active.id !== over.id) {
      const oldIndex = visible.findIndex((w: Widget) => w.id === active.id);
      const newIndex = visible.findIndex((w: Widget) => w.id === over.id);
      const reordered = arrayMove(visible, oldIndex, newIndex) as Widget[];

      // Reconstruct the full widgets array with reordered visible ones in place
      const newWidgets = [...widgets];
      let visibleIndex = 0;
      for (let i = 0; i < newWidgets.length; i++) {
        if (newWidgets[i].visible) {
          newWidgets[i] = reordered[visibleIndex++];
        }
      }
      onLayoutChange(newWidgets);
    }
  };

  if (visible.length === 0) {
    return (
      <EmptyState
        icon={ChartColumn}
        title="이 화면의 위젯이 모두 숨겨져 있습니다"
        description="위젯 설정에서 표시할 항목을 선택하세요."
      />
    );
  }

  return (
    <DndContext
      sensors={sensors}
      collisionDetection={closestCenter}
      onDragEnd={handleDragEnd}
    >
      <SortableContext
        items={visible.map((w: Widget) => w.id)}
        strategy={verticalListSortingStrategy}
      >
        <div className="grid grid-cols-2 gap-4">
          {visible.map((widget: Widget) => (
            <SortableWidgetItem
              key={widget.id}
              id={widget.id}
              sortable={visible.length > 1}
              widget={widget}
              config={registry[widget.id as WidgetId]}
            />
          ))}
        </div>
      </SortableContext>
    </DndContext>
  );
}
