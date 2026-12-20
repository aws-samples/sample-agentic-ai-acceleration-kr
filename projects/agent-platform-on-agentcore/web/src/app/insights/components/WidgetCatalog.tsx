"use client";

import { useState } from "react";
import { RotateCcw, SlidersHorizontal } from "lucide-react";
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from "@/components/ui/popover";
import { Button } from "@/components/ui/button";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import {
  DEFAULT_LAYOUT,
  toggleWidget,
  setSpan,
} from "../layoutModel.mjs";
import type { WidgetId, WidgetConfig } from "../widgetRegistry";

interface Widget {
  id: string;
  span: string;
  visible: boolean;
}

interface WidgetCatalogProps {
  widgets: Widget[];
  registry: Record<WidgetId, WidgetConfig>;
  onLayoutChange: (newWidgets: Widget[]) => void;
}

export function WidgetCatalog({
  widgets,
  registry,
  onLayoutChange,
}: WidgetCatalogProps) {
  const [open, setOpen] = useState(false);

  const handleToggle = (id: string) => {
    onLayoutChange(toggleWidget(widgets, id));
  };

  const handleSetSpan = (id: string, span: "half" | "full") => {
    onLayoutChange(setSpan(widgets, id, span));
  };

  const handleReset = () => {
    onLayoutChange(DEFAULT_LAYOUT.widgets.filter((entry) => widgets.some((widget) => widget.id === entry.id)));
    setOpen(false);
  };

  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <Button variant="outline" size="sm" className="px-2" aria-label="위젯 설정">
          <SlidersHorizontal className="size-3.5" /> 위젯 설정
        </Button>
      </PopoverTrigger>
      <PopoverContent className="w-64" align="end">
        <div className="space-y-4">
          <div className="text-sm font-semibold">위젯 설정</div>

          <div className="space-y-2 max-h-64 overflow-y-auto">
            {widgets.map((widget) => {
              const id = widget.id;
              const config = registry[id as WidgetId];

              return (
                <div key={id} className="space-y-1.5 border-b pb-2">
                  <div className="flex items-center justify-between">
                    <label className="text-xs font-medium cursor-pointer">
                      <input
                        type="checkbox"
                        checked={widget.visible}
                        onChange={() => handleToggle(id)}
                        className="mr-2"
                      />
                      {config.title}
                    </label>
                  </div>
                  {widget.visible && (
                    <div className="pl-6">
                      <Tabs
                        value={widget.span}
                        onValueChange={(span) =>
                          handleSetSpan(id, span as "half" | "full")
                        }
                      >
                        <TabsList className="h-6 p-px">
                          <TabsTrigger value="half" className="h-full px-2 text-xs">
                            절반 너비
                          </TabsTrigger>
                          <TabsTrigger value="full" className="h-full px-2 text-xs">
                            전체 너비
                          </TabsTrigger>
                        </TabsList>
                      </Tabs>
                    </div>
                  )}
                </div>
              );
            })}
          </div>

          <Button
            variant="outline"
            size="sm"
            onClick={handleReset}
            className="w-full"
          >
            <RotateCcw className="size-3.5 mr-2" />
            이 화면 기본값으로
          </Button>
        </div>
      </PopoverContent>
    </Popover>
  );
}
