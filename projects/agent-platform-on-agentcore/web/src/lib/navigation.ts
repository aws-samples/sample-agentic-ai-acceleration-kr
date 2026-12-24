/**
 * The app's information architecture, in one place.
 *
 * The sidebar renders these groups and the page header reads the same table to
 * show where a route sits ("관리 › 인사이트"), so a menu that moves group or
 * changes name changes in both at once.
 *
 * Groups follow what a person is doing, not what the backend calls it:
 *   workspace — using agents day to day (talk, give them documents, publish apps)
 *   build     — assembling and registering agents and their parts
 *   admin     — running the platform (usage, people, settings); admin-only
 */
import {
  AppWindow,
  BarChart3,
  Blocks,
  BookOpen,
  Building2,
  Library,
  MessagesSquare,
  Settings,
  type LucideIcon,
} from "lucide-react";

export type NavGroupKey = "workspace" | "build" | "admin";

export interface NavEntry {
  key: string;
  label: string;
  icon: LucideIcon;
  href: string;
  group: NavGroupKey;
  /** Roles allowed to see this item. Omit for "visible to everyone". */
  roles?: Array<"admin" | "user">;
}

export const NAV_GROUPS: Array<{ key: NavGroupKey; label: string }> = [
  { key: "workspace", label: "워크스페이스" },
  { key: "build", label: "빌드" },
  { key: "admin", label: "관리" },
];

export const NAV_ENTRIES: NavEntry[] = [
  { key: "chats", label: "대화", icon: MessagesSquare, href: "/", group: "workspace" },
  { key: "knowledge", label: "지식 베이스", icon: BookOpen, href: "/knowledge", group: "workspace" },
  // Present only where the server runs hosted apps; AppShell drops it otherwise.
  { key: "apps", label: "앱", icon: AppWindow, href: "/apps", group: "workspace" },
  { key: "registry", label: "레지스트리", icon: Library, href: "/registry", group: "build" },
  { key: "harness", label: "에이전트 하네스", icon: Blocks, href: "/harness", group: "build" },
  // The server gates these on admin too; hiding them only removes a door a
  // plain user cannot walk through anyway.
  { key: "insights", label: "인사이트", icon: BarChart3, href: "/insights", group: "admin", roles: ["admin"] },
  { key: "org", label: "조직", icon: Building2, href: "/org", group: "admin", roles: ["admin"] },
  { key: "settings", label: "설정", icon: Settings, href: "/settings", group: "admin", roles: ["admin"] },
];

/** The entry a pathname belongs to: `/` exactly, anything else by prefix. */
export function navEntryFor(pathname: string): NavEntry | undefined {
  if (pathname === "/") return NAV_ENTRIES[0];
  return NAV_ENTRIES.find((e) => e.href !== "/" && pathname.startsWith(e.href));
}

export function navGroupLabel(key: NavGroupKey): string {
  return NAV_GROUPS.find((g) => g.key === key)?.label ?? "";
}
