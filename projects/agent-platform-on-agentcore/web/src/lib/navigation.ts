/**
 * The app's information architecture, in one place.
 *
 * The sidebar renders these groups and the page header reads the same table to
 * show which group the current page belongs to. A page can use a longer
 * heading than its sidebar label.
 *
 * Groups follow what a person is doing, not what the backend calls it:
 *   workspace — using agents day to day (talk, give them documents, publish apps)
 *   build     — assembling and registering agents and their parts
 *   admin     — running the platform (usage, people, settings); admin-only
 */
import { Blocks, Library, MessagesSquare, Settings, type LucideIcon, AppWindow, ChartColumn, BookOpen } from "lucide-react";

export type NavGroupKey = "workspace" | "build" | "admin";

export interface NavEntry {
  key: string;
  label: string;
  icon: LucideIcon;
  href: string;
  group: NavGroupKey;
  sections?: ReadonlyArray<{ href: string; label: string }>;
  /** Roles allowed to see this item. Omit for "visible to everyone". */
  roles?: Array<"admin" | "user">;
}

export const NAV_GROUPS: Array<{ key: NavGroupKey; label: string }> = [
  { key: "workspace", label: "워크스페이스" },
  { key: "build", label: "빌드" },
  { key: "admin", label: "관리" },
];

export const OPERATIONS_SECTIONS = [
  { href: "/insights", label: "에이전트 현황" },
  { href: "/org", label: "조직 관리" },
] as const;

export const NAV_ENTRIES: NavEntry[] = [
  { key: "chats", label: "대화", icon: MessagesSquare, href: "/", group: "workspace" },
  { key: "knowledge", label: "지식 베이스", icon: BookOpen, href: "/knowledge", group: "workspace" },
  // Present only where the server runs hosted apps; AppShell drops it otherwise.
  { key: "apps", label: "앱", icon: AppWindow, href: "/apps", group: "workspace" },
  { key: "registry", label: "레지스트리", icon: Library, href: "/registry", group: "build" },
  { key: "harness", label: "에이전트 하네스", icon: Blocks, href: "/harness", group: "build" },
  // The server gates these on admin too; hiding them only removes a door a
  // plain user cannot walk through anyway.
  { key: "operations", label: "운영", icon: ChartColumn, href: OPERATIONS_SECTIONS[0].href, sections: OPERATIONS_SECTIONS, group: "admin", roles: ["admin"] },
  { key: "settings", label: "설정", icon: Settings, href: "/settings", group: "admin", roles: ["admin"] },
];

/** Match the top-level route, including sections grouped under one sidebar item. */
export function navEntryFor(pathname: string): NavEntry | undefined {
  const root = "/" + pathname.split("/")[1];
  return NAV_ENTRIES.find((entry) =>
    entry.href === root || entry.sections?.some((section) => section.href === root),
  );
}

export function navGroupLabel(key: NavGroupKey): string {
  return NAV_GROUPS.find((g) => g.key === key)?.label ?? "";
}
