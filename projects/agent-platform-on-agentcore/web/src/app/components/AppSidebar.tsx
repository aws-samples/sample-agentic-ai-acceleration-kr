"use client";

import { usePathname } from "next/navigation";
import Link from "next/link";
import { Fragment, type ReactNode } from "react";
import {
  MessagesSquare,
  Library,
  Blocks,
  Wrench,
  LogOut,
  PanelLeftClose,
  PanelLeft,
  BookOpen,
  SquarePen,
  type LucideIcon,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";
import { NAV_GROUPS, type NavGroupKey } from "@/lib/navigation";

export interface NavItem {
  key: string;
  label: string;
  icon: LucideIcon;
  /** Route to navigate to. Omit for action-only items (use onClick). */
  href?: string;
  /** Custom click handler (e.g. toggling a panel or opening a dialog). */
  onClick?: () => void;
  /** Numeric badge (e.g. threads requiring attention). */
  badge?: number;
  /** Whether the item should be rendered as active. */
  active?: boolean;
  /** Renders the item non-interactive. */
  disabled?: boolean;
  /** Roles allowed to see this item. Omit for "visible to everyone". */
  roles?: Array<"admin" | "user">;
  /** Which labelled group the item is listed under. */
  group?: NavGroupKey;
}

interface AppSidebarProps {
  collapsed: boolean;
  onToggleCollapsed: () => void;
  /** Primary navigation, rendered under its group labels. */
  items: NavItem[];
  /** Product name shown in the header when expanded. */
  title?: string;
  /** Rendered at the very bottom (the account button). */
  footer?: ReactNode;
  /**
   * Controls placed in the section's title row, next to "새 대화" (e.g. the
   * thread status filter).
   */
  headerAction?: ReactNode;
  /**
   * The recent-conversation list. Rendered under navigation and given the
   * leftover height; hidden while collapsed.
   */
  section?: ReactNode;
}

function SidebarButton({
  item,
  collapsed,
  isActive,
}: {
  item: NavItem;
  collapsed: boolean;
  isActive: boolean;
}) {
  const Icon = item.icon;

  const content = (
    <>
      <span className="relative flex-shrink-0">
        <Icon className={cn("size-[18px]", isActive ? "text-foreground" : "text-muted-foreground group-hover/nav:text-foreground")} />
        {item.badge !== undefined && item.badge > 0 && (
          <span
            className={cn(
              "absolute -right-1.5 -top-1.5 inline-flex min-h-3.5 min-w-3.5 items-center justify-center",
              "rounded-full bg-destructive px-1 text-[9px] font-bold leading-none text-destructive-foreground"
            )}
          >
            {item.badge}
          </span>
        )}
      </span>
      {!collapsed && <span className="truncate">{item.label}</span>}
    </>
  );

  const className = cn(
    "group/nav relative flex h-9 items-center gap-3 rounded-md px-3 text-sm",
    "transition-colors duration-150 ease-snap outline-none",
    "focus-visible:ring-2 focus-visible:ring-ring/40",
    collapsed && "mx-auto w-10 justify-center px-0",
    isActive
      ? // A quiet fill on the dimmed rail: the current route is marked
        // without spending the accent, and in ink rather than a lighter grey.
        "bg-foreground/[0.07] font-medium text-foreground"
      : "font-normal text-muted-foreground hover:bg-foreground/[0.045] hover:text-foreground"
  );

  const inner = item.href ? (
    <Link
      href={item.href}
      className={className}
      aria-current={isActive ? "page" : undefined}
    >
      {content}
    </Link>
  ) : (
    <button
      type="button"
      onClick={item.onClick}
      className={cn(className, "w-full text-left")}
      aria-current={isActive ? "page" : undefined}
    >
      {content}
    </button>
  );

  if (!collapsed) return inner;

  return (
    <Tooltip>
      <TooltipTrigger asChild>{inner}</TooltipTrigger>
      <TooltipContent side="right">{item.label}</TooltipContent>
    </Tooltip>
  );
}

/** The product mark. A filled tile so it reads as a logo, not as a nav icon. */
export function BrandMark({ className }: { className?: string }) {
  return (
    <span
      aria-hidden
      className={cn(
        "flex size-8 shrink-0 items-center justify-center rounded-md bg-primary text-primary-foreground",
        className
      )}
    >
      <svg viewBox="0 0 16 16" className="size-4" fill="none">
        <path d="M3 12.5 8 3l5 9.5" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
        <path d="M5.2 9h5.6" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" />
      </svg>
    </span>
  );
}

export function AppSidebar({
  collapsed,
  onToggleCollapsed,
  items,
  title = "Agent Platform",
  footer,
  headerAction,
  section,
}: AppSidebarProps) {
  const pathname = usePathname();

  const isItemActive = (item: NavItem) =>
    item.active ?? (item.href ? pathname === item.href : false);

  const showSection = !!section && !collapsed;

  // Items without a group (none today) are listed last rather than dropped.
  const grouped = [
    ...NAV_GROUPS.map((g) => ({
      key: g.key as string,
      label: g.label,
      items: items.filter((i) => i.group === g.key),
    })),
    { key: "other", label: "", items: items.filter((i) => !i.group) },
  ].filter((g) => g.items.length > 0);

  return (
    <TooltipProvider delayDuration={0}>
      <aside
        className={cn(
          // One expanded width for every route. Sizing to the section instead
          // made the whole page shift sideways on navigation.
          "flex h-full flex-col bg-sidebar transition-[width] duration-200 ease-snap",
          collapsed ? "w-[72px]" : "w-[272px]"
        )}
      >
        {/* Header: brand + collapse toggle. */}
        <div
          className={cn(
            "flex h-16 flex-shrink-0 items-center px-4",
            collapsed ? "justify-center" : "justify-between"
          )}
        >
          {!collapsed && (
            <Link
              href="/"
              className="flex min-w-0 items-center gap-3 rounded-md pl-1 text-foreground hover:text-foreground"
            >
              <BrandMark />
              <span className="flex min-w-0 flex-col leading-none">
                <span className="truncate text-sm font-semibold tracking-tight">
                  {title}
                </span>
                <span className="mt-1 truncate text-xxs text-muted-foreground">
                  AgentCore
                </span>
              </span>
            </Link>
          )}
          <Button
            variant="ghost"
            size="icon"
            onClick={onToggleCollapsed}
            className="size-8 text-muted-foreground"
            aria-label={collapsed ? "사이드바 펼치기" : "사이드바 접기"}
          >
            {collapsed ? (
              <PanelLeft className="size-4" />
            ) : (
              <PanelLeftClose className="size-4" />
            )}
          </Button>
        </div>

        {/* Navigation first: with eight destinations it is the map of the app,
            and grouping it by task is what keeps that map readable. */}
        <nav
          aria-label="주 메뉴"
          className="flex flex-shrink-0 flex-col gap-4 px-3 pb-4"
        >
          {grouped.map((group, gi) => (
            <Fragment key={group.key}>
              <div className="flex flex-col gap-1">
                {group.label &&
                  (collapsed ? (
                    gi > 0 && <div className="mx-4 mb-2 border-t border-border" />
                  ) : (
                    <span className="px-3 pb-1 text-xs font-medium text-muted-foreground">
                      {group.label}
                    </span>
                  ))}
                {group.items.map((item) => (
                  <SidebarButton
                    key={item.key}
                    item={item}
                    collapsed={collapsed}
                    isActive={isItemActive(item)}
                  />
                ))}
              </div>
            </Fragment>
          ))}
        </nav>

        {/* Recent conversations: the history, under the map, taking whatever
            height is left. The slot exists on every route, so the nav above
            never moves. */}
        <div className="flex min-h-0 flex-1 flex-col">
          {showSection && (
            <>
              <div className="mx-3 flex h-11 flex-shrink-0 items-center justify-between border-t border-border pl-3 pr-1 pt-1">
                <span className="text-xs font-medium text-muted-foreground">
                  최근 대화
                </span>
                <span className="flex items-center gap-0.5">
                  {headerAction}
                  <Tooltip>
                    <TooltipTrigger asChild>
                      <Button
                        asChild
                        variant="ghost"
                        size="icon-sm"
                        className="text-muted-foreground"
                      >
                        <Link href="/" aria-label="새 대화">
                          <SquarePen className="size-3.5" />
                        </Link>
                      </Button>
                    </TooltipTrigger>
                    <TooltipContent side="right">새 대화</TooltipContent>
                  </Tooltip>
                </span>
              </div>
              <div className="flex min-h-0 flex-1 flex-col">{section}</div>
            </>
          )}
        </div>

        {footer && (
          <div className="flex flex-shrink-0 flex-col px-3 pb-3 pt-2">
            {footer}
          </div>
        )}
      </aside>
    </TooltipProvider>
  );
}

// Re-export icons so callers can build nav items without extra imports.
export { MessagesSquare, Library, Blocks, Wrench, LogOut, BookOpen };
