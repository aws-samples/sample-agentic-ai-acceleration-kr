"use client";

import { Suspense, useEffect, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { Settings } from "lucide-react";

import { PageBody, PageHeader } from "@/app/components/PageHeader";
import { useRequireRole } from "@/app/components/AppShell";
import { McpInspector } from "@/app/components/McpInspector";
import { RateCardPanel } from "@/app/insights/components/RateCardPanel";
import { PlotStack } from "@/app/insights/components/charts";
import { SectionCard } from "@/components/ui/section-card";
import { Switch } from "@/components/ui/switch";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import {
  MENU_LABELS,
  fetchNavVisibility,
  putNavVisibility,
  type MenuKey,
  type NavVisibility,
} from "@/lib/settings";

/**
 * Platform settings: the things an admin edits that change what the other
 * pages show. Three tabs, each a thing an admin does rarely and deliberately:
 *
 * - **메뉴**: which sidebar menus plain users see. Admins always see all.
 * - **모델 토큰 가격**: the rate card the ledger prices turns with. Started as an
 *   Insights widget; among a page of figures a form reads as one more chart.
 * - **MCP 도구**: the MCP inspector, formerly its own top-level menu.
 *
 * `?tab=` selects the tab, so the old `/mcp` route can land on the inspector.
 * 팀 관리는 /org (`?tab=teams` 는 거기로 보낸다).
 *
 * The rate window is fixed at 30 days: this page asks "which models has the
 * platform run, and is each one priced", and a week can miss a model that ran
 * ten days ago and still has unpriced turns on the dashboard.
 */
const RATE_WINDOW_DAYS = 30;
const TABS = ["menus", "rates", "mcp"] as const;
type Tab = (typeof TABS)[number];

/** One switch per menu a plain user can see; saved on every flip. */
function MenuVisibility() {
  const [state, setState] = useState<NavVisibility | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    let live = true;
    fetchNavVisibility()
      .then((value) => {
        if (live) setState(value);
      })
      .catch((err) => {
        if (live) setError(err instanceof Error ? err.message : String(err));
      });
    return () => {
      live = false;
    };
  }, []);

  const toggle = async (key: MenuKey, visible: boolean) => {
    if (!state) return;
    const hidden = visible
      ? state.hidden.filter((entry) => entry !== key)
      : [...state.hidden.filter((entry) => entry !== key), key];
    setSaving(true);
    setError(null);
    try {
      setState(await putNavVisibility(hidden));
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSaving(false);
    }
  };

  if (error && !state) {
    return <p className="text-xs text-destructive">{error}</p>;
  }
  if (!state) {
    return <p className="text-xs text-muted-foreground">불러오는 중…</p>;
  }

  return (
    <div className="space-y-3">
      <ul className="divide-y divide-border rounded-md border border-border">
        {state.menus.map((key) => {
          const visible = !state.hidden.includes(key);
          return (
            <li key={key} className="flex items-center justify-between gap-4 px-3 py-2.5">
              <div>
                <div className="text-sm">{MENU_LABELS[key] ?? key}</div>
                <div className="text-xs text-muted-foreground">
                  {visible ? "일반 사용자에게 보입니다" : "일반 사용자에게 숨겨져 있습니다"}
                </div>
              </div>
              <Switch
                checked={visible}
                disabled={saving}
                onCheckedChange={(checked) => toggle(key, checked)}
                aria-label={`${MENU_LABELS[key] ?? key} 메뉴 노출`}
              />
            </li>
          );
        })}
      </ul>
      <p className="text-xs text-muted-foreground">
        대화는 항상 보이고, 인사이트·조직·설정은 관리자 전용이라 여기 없습니다. 숨긴 메뉴는 사이드바에서만 사라집니다.
        {!state.persisted && " 저장소가 연결되지 않아 이 설정은 저장되지 않습니다."}
      </p>
      {error && <p className="text-xs text-destructive">{error}</p>}
    </div>
  );
}

function SettingsPageInner() {
  const router = useRouter();
  const params = useSearchParams();
  const requested = params.get("tab");
  useEffect(() => {
    if (requested === "teams") router.replace("/org?tab=teams");
  }, [requested, router]);
  const tab: Tab = (TABS as readonly string[]).includes(requested ?? "") ? (requested as Tab) : "menus";

  return (
    <>
      <PageHeader
        icon={Settings}
        title="설정"
        hint="플랫폼 전체에 적용되는 설정을 관리합니다"
      />
      <PageBody>
        <div className="mx-auto flex w-full max-w-6xl flex-col gap-4">
          {/* Native history, as on /org: a tab is a view of this page, not a
              router navigation that can stall uncommitted. */}
          <Tabs
            value={tab}
            onValueChange={(value) => window.history.replaceState(null, "", `/settings?tab=${value}`)}
          >
            <TabsList variant="line">
              <TabsTrigger value="menus">메뉴</TabsTrigger>
              <TabsTrigger value="rates">모델 토큰 가격</TabsTrigger>
              <TabsTrigger value="mcp">MCP 도구</TabsTrigger>
            </TabsList>
            <TabsContent value="menus">
              <SectionCard
                title="메뉴 노출"
                description="일반 사용자의 사이드바에 보일 메뉴를 정합니다. 바꾸면 바로 저장됩니다."
                bodyClassName="@container"
              >
                <MenuVisibility />
              </SectionCard>
            </TabsContent>
            <TabsContent value="rates">
              <SectionCard
                title="모델 토큰 가격"
                description={`이 스택이 제공하는 모델과 최근 ${RATE_WINDOW_DAYS}일에 실행된 모델입니다.`}
                bodyClassName="@container"
              >
                <PlotStack>
                  <RateCardPanel days={RATE_WINDOW_DAYS} />
                </PlotStack>
              </SectionCard>
            </TabsContent>
            <TabsContent value="mcp">
              <SectionCard
                title="MCP 도구"
                description="MCP 서버에 연결해 도구 목록을 확인하고 하나씩 호출해 봅니다. 게이트웨이나 외부 MCP 서버가 살아 있는지 점검할 때 씁니다."
                bodyClassName="@container"
              >
                <McpInspector />
              </SectionCard>
            </TabsContent>
          </Tabs>
        </div>
      </PageBody>
    </>
  );
}

/** Admin-only route: non-admins are redirected home. */
export default function SettingsPage() {
  const { allowed, role } = useRequireRole(["admin"]);
  const router = useRouter();

  useEffect(() => {
    if (role != null && !allowed) {
      router.replace("/");
    }
  }, [allowed, role, router]);

  if (!allowed) {
    return (
      <div className="flex flex-1 items-center justify-center">
        <p className="text-sm text-muted-foreground">접근 권한이 없습니다.</p>
      </div>
    );
  }

  // `useSearchParams` needs a Suspense boundary for the static prerender.
  return (
    <Suspense
      fallback={
        <div className="flex flex-1 items-center justify-center">
          <p className="text-sm text-muted-foreground">불러오는 중…</p>
        </div>
      }
    >
      <SettingsPageInner />
    </Suspense>
  );
}
