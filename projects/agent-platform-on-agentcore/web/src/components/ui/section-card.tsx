import * as React from "react";

import { cn } from "@/lib/utils";

/**
 * The standard content panel: a titled white card with a hairline under the
 * header. Every page-level block (a settings group, an Insights widget, a list
 * with a toolbar) uses this, so titles, spacing and actions sit in the same
 * place across the console.
 *
 *   title        — short noun phrase (sentence case, Korean)
 *   description  — one sentence; omit rather than repeat what the controls say
 *   actions      — right-aligned header controls (outline/ghost, size sm)
 *   flush        — drop the body padding for edge-to-edge tables and lists
 */
export function SectionCard({
  title,
  description,
  actions,
  icon: Icon,
  flush = false,
  className,
  bodyClassName,
  children,
}: {
  title: React.ReactNode;
  description?: React.ReactNode;
  actions?: React.ReactNode;
  icon?: React.ComponentType<{ className?: string }>;
  flush?: boolean;
  className?: string;
  bodyClassName?: string;
  children: React.ReactNode;
}) {
  return (
    <section
      className={cn(
        "rounded-lg border border-border bg-card text-card-foreground",
        className
      )}
    >
      <div className="flex items-start justify-between gap-3 border-b border-border px-5 py-3.5">
        <div className="min-w-0">
          <h3 className="flex items-center gap-2 text-base font-semibold tracking-tight">
            {Icon && <Icon className="size-4 shrink-0 text-muted-foreground" />}
            {title}
          </h3>
          {description && (
            <p className="m-0 mt-0.5 text-xs leading-normal text-muted-foreground">
              {description}
            </p>
          )}
        </div>
        {actions && (
          <div className="flex shrink-0 items-center gap-1.5">{actions}</div>
        )}
      </div>
      <div className={cn(!flush && "p-5", bodyClassName)}>{children}</div>
    </section>
  );
}
