"use client";

import type { ComponentType, ReactNode } from "react";
import type { LucideIcon } from "lucide-react";
import { usePathname } from "next/navigation";
import { ChevronRight } from "lucide-react";
import { cn } from "@/lib/utils";
import { navEntryFor, navGroupLabel } from "@/lib/navigation";

interface PageHeaderProps {
  icon: LucideIcon | ComponentType<{ className?: string }>;
  title: string;
  /** One-line explanation, shown beside the title on wide screens. */
  hint?: string;
  /** Secondary label pinned next to the title (e.g. the registry name). */
  meta?: ReactNode;
  /** Right-aligned actions. */
  actions?: ReactNode;
}

/**
 * The route header.
 *
 * Two lines in 64px: where you are ("관리 › 인사이트") over what this page is
 * for. The group comes from the shared menu table, so the header and the
 * sidebar can never disagree about where a page lives. It is the top of the
 * inset content panel, so it carries no fill of its own.
 */
export function PageHeader({
  icon: Icon,
  title,
  hint,
  meta,
  actions,
}: PageHeaderProps) {
  const pathname = usePathname();
  const entry = navEntryFor(pathname);
  const group = entry ? navGroupLabel(entry.group) : "";

  return (
    <header
      className={cn(
        "flex h-16 flex-shrink-0 items-center justify-between gap-4",
        "border-b border-border/70 px-6 lg:px-8"
      )}
    >
      <div className="flex min-w-0 items-center gap-3">
        <span className="flex size-8 shrink-0 items-center justify-center rounded-md border border-border text-muted-foreground">
          <Icon className="size-4" />
        </span>
        <div className="flex min-w-0 flex-col">
          <div className="flex min-w-0 items-center gap-1.5 leading-tight">
            {group && (
              <>
                <span className="shrink-0 text-xs text-muted-foreground">
                  {group}
                </span>
                <ChevronRight className="size-3 shrink-0 text-muted-foreground/60" />
              </>
            )}
            <h1 className="min-w-0 truncate text-lg font-semibold tracking-tight">
              {title}
            </h1>
            {meta}
          </div>
          {hint && (
            <p className="m-0 mt-0.5 truncate text-xs leading-snug text-muted-foreground">
              {hint}
            </p>
          )}
        </div>
      </div>
      {actions && (
        <div className="flex shrink-0 items-center gap-2">{actions}</div>
      )}
    </header>
  );
}

/** Standard scrolling body for a route. */
export function PageBody({
  className,
  children,
}: {
  className?: string;
  children: ReactNode;
}) {
  return (
    <div className={cn("flex-1 overflow-auto px-6 py-6 lg:px-8", className)}>{children}</div>
  );
}

/** Centred empty / zero-state block. */
export function EmptyState({
  icon: Icon,
  title,
  description,
  action,
}: {
  icon: LucideIcon | ComponentType<{ className?: string }>;
  title: string;
  description?: ReactNode;
  action?: ReactNode;
}) {
  return (
    <div className="flex flex-col items-center justify-center px-6 py-16 text-center">
      <div className="mb-4 flex size-12 items-center justify-center rounded-xl bg-muted">
        <Icon className="size-5 text-muted-foreground" />
      </div>
      <p className="text-sm font-medium">{title}</p>
      {description && (
        <p className="mt-1 max-w-sm text-xs leading-relaxed text-muted-foreground">
          {description}
        </p>
      )}
      {action && <div className="mt-4">{action}</div>}
    </div>
  );
}

/** Inline alert strip, for route-level errors and warnings. */
export function Notice({
  tone = "error",
  icon: Icon,
  children,
  action,
}: {
  tone?: "error" | "warning" | "info";
  icon?: LucideIcon | ComponentType<{ className?: string }>;
  children: ReactNode;
  action?: ReactNode;
}) {
  const tones = {
    error: "border-destructive/30 bg-destructive/[0.07] text-destructive",
    warning: "border-warning/30 bg-warning/[0.07] text-warning",
    // Neutral: an FYI is not an alert, so it does not get an alert colour.
    info: "border-border bg-muted/50 text-foreground",
  } as const;

  return (
    <div
      className={cn(
        "mb-4 flex flex-wrap items-center justify-between gap-2 rounded-lg border px-4 py-2.5 text-xs",
        tones[tone]
      )}
    >
      <span className="flex min-w-0 items-start gap-2">
        {Icon && <Icon className="mt-px size-3.5 shrink-0" />}
        <span className="min-w-0 whitespace-pre-wrap leading-normal">
          {children}
        </span>
      </span>
      {action}
    </div>
  );
}

/** Centred loading block, matching EmptyState's proportions. */
export function LoadingState({ label }: { label: string }) {
  return (
    <div className="flex flex-col items-center justify-center px-6 py-16 text-center">
      <span className="mb-3 size-5 animate-spin rounded-full border-2 border-border border-t-primary" />
      <p className="text-xs text-muted-foreground">{label}</p>
    </div>
  );
}
