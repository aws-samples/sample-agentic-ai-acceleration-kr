"use client";

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { SWRConfig } from "swr";
import { usePathname } from "next/navigation";
import { ChevronsUpDown, LogOut as LogOutIcon } from "lucide-react";
import { NAV_ENTRIES } from "@/lib/navigation";
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from "@/components/ui/popover";
import { getConfig, saveConfig, StandaloneConfig } from "@/lib/config";
import { getCapabilities } from "@/lib/capabilities";
import { fetchNavVisibility, type MenuKey } from "@/lib/settings";
import { ThreadList } from "@/app/components/ThreadList";
import {
  ThreadFilterButton,
  ThreadFilterProvider,
} from "@/app/components/ThreadFilter";
import { LoginScreen } from "@/app/components/LoginScreen";
import { ClientProvider } from "@/providers/ClientProvider";
import { AuthProvider, useAuth } from "@/providers/AuthProvider";
import { AppSidebar, type NavItem } from "@/app/components/AppSidebar";
import { ThemeToggle } from "@/app/components/ThemeToggle";
import type { Role } from "@/lib/auth";
import { cn } from "@/lib/utils";

const NAV_COLLAPSED_KEY = "app-nav-collapsed";

interface AppShellContextValue {
  appHostingEnabled: boolean;
  artifactStorageEnabled: boolean;
  /** Current persisted config, or null if not yet configured. */
  config: StandaloneConfig | null;
  /** Persist a new config and update shell state. */
  saveConfig: (config: StandaloneConfig) => void;
  /**
   * Refetch the sidebar thread list.
   *
   * The list lives in the shell while the chat that appends to it lives in the
   * page, so the two can no longer be wired by props — the chat calls this
   * after a turn to keep titles and timestamps current.
   */
  revalidateThreads: () => void;
}

const AppShellContext = createContext<AppShellContextValue | null>(null);

export function useAppShell(): AppShellContextValue {
  const ctx = useContext(AppShellContext);
  if (!ctx) {
    throw new Error("useAppShell must be used within an AppShell");
  }
  return ctx;
}

/**
 * The account button at the foot of the sidebar.
 *
 * One row — avatar, identity, role — that opens a menu holding the theme and
 * sign-out. Those are set once and rarely touched, so they do not need their
 * own permanent rows on the rail.
 */
function UserFooter({ collapsed }: { collapsed: boolean }) {
  const { user, logout } = useAuth();
  if (!user) return null;

  const identity = user.email || user.username;
  const initial = (identity || "?").charAt(0).toUpperCase();
  const isAdmin = user.role === "admin";

  const avatar = (
    <span className="flex size-7 flex-shrink-0 items-center justify-center rounded-full bg-primary-tint text-xs font-semibold text-primary ring-1 ring-primary/15">
      {initial}
    </span>
  );

  return (
    <Popover>
      <PopoverTrigger asChild>
        <button
          type="button"
          aria-label="계정 메뉴"
          className={cn(
            "flex w-full items-center gap-3 rounded-md p-1.5 pr-2.5 text-left transition-colors duration-150 hover:bg-foreground/[0.06]",
            "outline-none focus-visible:ring-2 focus-visible:ring-ring/40",
            collapsed && "justify-center"
          )}
        >
          {avatar}
          {!collapsed && (
            <>
              <span className="flex min-w-0 flex-1 flex-col leading-tight">
                <span className="truncate text-xs font-medium text-foreground">
                  {identity}
                </span>
                <span className="text-xxs text-muted-foreground">
                  {isAdmin ? "관리자" : "사용자"}
                </span>
              </span>
              <ChevronsUpDown className="size-3.5 shrink-0 text-muted-foreground" />
            </>
          )}
        </button>
      </PopoverTrigger>
      <PopoverContent side="top" align="start" className="w-64 p-2">
        <div className="flex items-center gap-2.5 px-2 py-2">
          {avatar}
          <span className="flex min-w-0 flex-col leading-tight">
            <span className="truncate text-sm font-medium">{identity}</span>
            <span className="text-xxs text-muted-foreground">
              {isAdmin ? "관리자" : "사용자"}
              {user.teams && user.teams.length > 0 ? ` · ${user.teams.join(", ")}` : ""}
            </span>
          </span>
        </div>
        <div className="my-1 border-t border-border" />
        <div className="flex items-center justify-between px-2 py-1.5">
          <span className="text-xs text-muted-foreground">테마</span>
          <ThemeToggle />
        </div>
        <div className="my-1 border-t border-border" />
        <button
          type="button"
          onClick={logout}
          className="flex w-full items-center gap-2.5 rounded-md px-2.5 py-2 text-sm text-foreground/80 hover:bg-accent hover:text-foreground"
        >
          <LogOutIcon className="size-4" />
          로그아웃
        </button>
      </PopoverContent>
    </Popover>
  );
}

/** The authenticated app: sidebar + main content. */
function AuthenticatedShell({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  const { role } = useAuth();

  const [config, setConfig] = useState<StandaloneConfig | null>(null);
  const [navCollapsed, setNavCollapsed] = useState(false);
  // Menus an admin hid from plain users (Settings → 메뉴 노출). Empty until the
  // read returns, so the sidebar never flashes a menu that then disappears —
  // the wrong way round would be worse. Admins are never filtered by it.
  const [hiddenMenus, setHiddenMenus] = useState<MenuKey[] | null>(null);
  // The "앱" menu exists only where the server runs hosted apps.
  const [appHostingEnabled, setAppHostingEnabled] = useState(false);
  const [artifactStorageEnabled, setArtifactStorageEnabled] = useState(false);

  // The thread list registers its refetch here so the chat can trigger it
  // through context. A ref keeps `revalidateThreads` stable, so handing it to
  // the chat does not re-run its effects.
  const revalidateThreadsRef = useRef<(() => void) | null>(null);
  const revalidateThreads = useCallback(() => {
    revalidateThreadsRef.current?.();
  }, []);
  const registerThreadsMutate = useCallback((mutate: () => void) => {
    revalidateThreadsRef.current = mutate;
  }, []);

  // Threads stay in the sidebar on every route: they are the app's history, not
  // a panel belonging to one page, and hiding them behind the Chats route meant
  // resuming a conversation from Registry or Knowledge took two clicks. It used
  // to wait for a registry selection, but basic chat needs none and every thread
  // resolves its own pinned agent when opened, so the rail is always shown.
  const showThreads = true;

  // Load persisted config + nav state on mount.
  useEffect(() => {
    setConfig(getConfig());

    if (typeof window !== "undefined") {
      // No saved choice yet: start collapsed on a narrow window, where a 256px
      // rail would take a third of a laptop-split or tablet screen.
      const saved = localStorage.getItem(NAV_COLLAPSED_KEY);
      setNavCollapsed(saved === null ? window.innerWidth < 1024 : saved === "1");
    }
  }, []);

  useEffect(() => {
    let live = true;
    getCapabilities()
      .then((caps) => {
        if (!live) return;
        setAppHostingEnabled(caps.appHostingEnabled === true);
        // Older servers support the listing but do not advertise the flag.
        setArtifactStorageEnabled(caps.artifactStorageEnabled !== false);
      })
      .catch(() => {
        // Preserve the listing on servers where capability discovery fails.
        if (live) setArtifactStorageEnabled(true);
      });
    return () => {
      live = false;
    };
  }, []);

  useEffect(() => {
    let live = true;
    fetchNavVisibility()
      .then((value) => {
        if (live) setHiddenMenus(value.hidden);
      })
      .catch(() => {
        // A failed read hides nothing: the setting is a preference, and losing
        // it must never cost someone a menu the server would still serve.
        if (live) setHiddenMenus([]);
      });
    return () => {
      live = false;
    };
  }, []);

  const toggleNavCollapsed = () => {
    setNavCollapsed((prev) => {
      const next = !prev;
      if (typeof window !== "undefined") {
        localStorage.setItem(NAV_COLLAPSED_KEY, next ? "1" : "0");
      }
      return next;
    });
  };

  const handleSaveConfig = (newConfig: StandaloneConfig) => {
    saveConfig(newConfig);
    setConfig(newConfig);
  };

  // The menu table lives in lib/navigation, shared with the page header's
  // breadcrumb. Only the hosted-apps entry depends on the deployment.
  const navItems: NavItem[] = NAV_ENTRIES.filter(
    (entry) => entry.key !== "apps" || appHostingEnabled
  ).map((entry) => ({ ...entry }));

  // Filter by role: items with `roles` require the current role to be included.
  // Then by the admin's menu setting, for plain users only — an admin sees
  // every menu regardless, so the setting cannot lock the Settings page away.
  const visibleItems = navItems.filter(
    (item) =>
      (!item.roles || (role != null && item.roles.includes(role))) &&
      (role === "admin" || !(hiddenMenus ?? []).includes(item.key as MenuKey))
  );

  // "Chats" is active for the root route (chat view).
  const itemsWithActive = visibleItems.map((item) =>
    item.href === "/"
      ? { ...item, active: pathname === "/" }
      : { ...item, active: !!item.href && pathname.startsWith(item.href) }
  );

  const contextValue: AppShellContextValue = {
    appHostingEnabled,
    artifactStorageEnabled,
    config,
    saveConfig: handleSaveConfig,
    revalidateThreads,
  };

  return (
    <ClientProvider>
      <AppShellContext.Provider value={contextValue}>
        {/* Above the sidebar because the filter's two halves are on either side
            of it: the trigger in the header, the filtering in the list. */}
        <ThreadFilterProvider>
          {/* The frame and the panel: the rail sits on a dimmed frame and the
              route is one inset panel on it, so navigation recedes and the
              content leads. The seam is the margin, not a rule. */}
          <div className="flex h-screen overflow-hidden bg-sidebar">
            <AppSidebar
              collapsed={navCollapsed}
              onToggleCollapsed={toggleNavCollapsed}
              items={itemsWithActive}
              footer={<UserFooter collapsed={navCollapsed} />}
              headerAction={showThreads ? <ThreadFilterButton /> : undefined}
              section={
                showThreads ? (
                  <ThreadList onMutateReady={registerThreadsMutate} />
                ) : undefined
              }
            />
            <main className="my-2 mr-2 flex min-w-0 flex-1 flex-col overflow-hidden rounded-xl border border-border/70 bg-background shadow-xs">
              {children}
            </main>
          </div>
        </ThreadFilterProvider>
      </AppShellContext.Provider>
    </ClientProvider>
  );
}

/** Decides between login screen and the authenticated app. */
function ShellGate({ children }: { children: ReactNode }) {
  const { user, initializing } = useAuth();
  const pathname = usePathname();

  // The OIDC callback is outside the gate: it is the page that *creates* the
  // session, so at render time there is no user yet. Gating it would swap in
  // the LoginScreen, completeLogin() would never run, and the authorization
  // code would bounce back to the login screen unexchanged — forever.
  if (pathname === "/auth/callback") return <>{children}</>;

  if (initializing) {
    return (
      <div className="flex h-screen items-center justify-center">
        <p className="text-sm text-muted-foreground">Loading…</p>
      </div>
    );
  }

  if (!user) {
    return <LoginScreen />;
  }

  return (
    <SWRConfig key={JSON.stringify([user.provider, user.sub ?? user.username])} value={{ provider: () => new Map() }}>
      <AuthenticatedShell>{children}</AuthenticatedShell>
    </SWRConfig>
  );
}

export function AppShell({ children }: { children: ReactNode }) {
  return (
    <AuthProvider>
      <ShellGate>{children}</ShellGate>
    </AuthProvider>
  );
}

/** Roles allowed on the current route; used by page-level guards. */
export function useRequireRole(allowed: Role[]): {
  allowed: boolean;
  role: Role | null;
} {
  const { role } = useAuth();
  return { allowed: role != null && allowed.includes(role), role };
}
