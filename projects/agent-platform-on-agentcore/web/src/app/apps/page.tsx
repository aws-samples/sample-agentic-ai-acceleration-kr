"use client";

import { useCallback, useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { LoaderCircle, MessageSquarePlus, Plus, RefreshCw, AppWindow, TriangleExclamationPoint } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import {
  EmptyState,
  LoadingState,
  Notice,
  PageBody,
  PageHeader,
} from "@/app/components/PageHeader";
import {
  ensureBuilder,
  getBuilder,
  listApps,
  type AppsListing,
  type AppView,
  type BuilderStatus,
} from "@/lib/apps";
import { useAppShell } from "@/app/components/AppShell";
import { isChattable, listRegistryRecords } from "@/lib/registry";
import { AdminPanel } from "./components/AdminPanel";
import { AppCard } from "./components/AppCard";
import { CreateAppDialog } from "./components/CreateAppDialog";
import { ManageSheet } from "./components/ManageSheet";
import { POLL_INTERVAL_MS, builderOffer, quotaLine, shouldPoll } from "./appsLogic.mjs";

export default function AppsPage() {
  const [listing, setListing] = useState<AppsListing | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);
  const [manageId, setManageId] = useState<string | null>(null);
  const [tab, setTab] = useState<"apps" | "admin">("apps");
  const [builder, setBuilder] = useState<BuilderStatus | null>(null);
  const [builderBusy, setBuilderBusy] = useState(false);
  const router = useRouter();
  const { config, saveConfig } = useAppShell();

  const load = useCallback(async () => {
    try {
      setListing(await listApps());
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  // Provisioning runs on the server after the upload has been answered. Poll only
  // while some app is still in it; the list is cheap to fetch but pointless idle.
  const polling = shouldPoll(listing?.apps ?? []);
  useEffect(() => {
    if (!polling) return;
    const timer = setInterval(() => void load(), POLL_INTERVAL_MS);
    return () => clearInterval(timer);
  }, [polling, load]);

  const enabled = listing?.enabled ?? false;
  const isAdmin = listing?.is_admin ?? false;

  // Apart from the listing: trouble reading the builder must not hide the apps.
  const loadBuilder = useCallback(async () => {
    try {
      setBuilder(await getBuilder());
    } catch {
      setBuilder(null);
    }
  }, []);
  useEffect(() => {
    if (enabled) void loadBuilder();
  }, [enabled, loadBuilder]);

  const offer = builderOffer(builder, isAdmin);
  useEffect(() => {
    if (!offer.waiting) return;
    const timer = setInterval(() => void loadBuilder(), POLL_INTERVAL_MS);
    return () => clearInterval(timer);
  }, [offer.waiting, loadBuilder]);

  const setUpBuilder = async () => {
    setBuilderBusy(true);
    try {
      setBuilder(await ensureBuilder());
    } catch (e) {
      toast.error(e instanceof Error ? e.message : String(e));
    } finally {
      setBuilderBusy(false);
    }
  };

  const chatWithBuilder = async () => {
    setBuilderBusy(true);
    try {
      const record = (await listRegistryRecords()).find(
        (r) => r.harness_arn === builder?.harness_arn && isChattable(r)
      );
      if (!record) {
        toast.error("앱 빌더가 아직 레지스트리에 승인되지 않았습니다.");
        return;
      }
      saveConfig({
        ...(config ?? {}),
        selectedAgent: {
          recordId: record.record_id,
          name: record.name,
          description: record.description ?? undefined,
          agentRuntimeArn: record.agent_runtime_arn ?? undefined,
          harnessArn: record.harness_arn ?? undefined,
          qualifier: record.qualifier ?? undefined,
        },
      });
      router.push("/");
    } catch (e) {
      toast.error(e instanceof Error ? e.message : String(e));
    } finally {
      setBuilderBusy(false);
    }
  };
  const pending = listing?.pending ?? 0;

  const onCreated = (app: AppView) => {
    void load();
    // Open the new app's panel straight away so its progress is visible.
    if (app.can_manage) setManageId(app.app_id);
  };

  const appsBody = listing && (
    <div className="grid gap-4">
      {listing.quota && (
        <p className="text-xs text-muted-foreground">{quotaLine(listing.quota)}</p>
      )}
      {listing.apps.length === 0 ? (
        <EmptyState
          icon={AppWindow}
          title="아직 올라온 앱이 없습니다"
          description={
            offer.chat
              ? "대화로 만들거나, 빌드한 폴더를 zip으로 묶어 올리면 됩니다."
              : "빌드한 폴더를 zip으로 묶어 올리면 됩니다."
          }
          action={
            <Button size="sm" onClick={() => setCreating(true)}>
              <Plus className="size-3.5" />
              앱 올리기
            </Button>
          }
        />
      ) : (
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3 2xl:grid-cols-4">
          {listing.apps.map((app) => (
            <AppCard key={app.app_id} app={app} onManage={(a) => setManageId(a.app_id)} />
          ))}
        </div>
      )}
    </div>
  );

  return (
    <>
      <PageHeader
        icon={AppWindow}
        title="앱"
        hint="만든 웹 앱을 올리면 조직 로그인 뒤에서 호스팅합니다"
        actions={
          <>
            <Button variant="outline" size="sm" onClick={() => void load()}>
              <RefreshCw className="size-3.5" />
              새로고침
            </Button>
            {offer.setup && (
              <Button variant="outline" size="sm" disabled={builderBusy} onClick={setUpBuilder}>
                {builderBusy && <LoaderCircle className="size-3.5 animate-spin" />}
                {offer.setup === "create" ? "앱 빌더 만들기" : "앱 빌더 업데이트"}
              </Button>
            )}
            {offer.waiting && (
              <Button variant="outline" size="sm" disabled>
                <LoaderCircle className="size-3.5 animate-spin" />
                앱 빌더 준비 중
              </Button>
            )}
            <Button
              variant={offer.chat ? "outline" : "default"}
              size="sm"
              disabled={!enabled}
              onClick={() => setCreating(true)}
            >
              <Plus className="size-3.5" />
              앱 올리기
            </Button>
            {offer.chat && (
              <Button size="sm" disabled={builderBusy} onClick={chatWithBuilder}>
                <MessageSquarePlus className="size-3.5" />
                대화로 만들기
              </Button>
            )}
          </>
        }
      />

      <PageBody>
        {error && (
          <Notice tone="error" icon={TriangleExclamationPoint}>
            {error}
          </Notice>
        )}

        {!listing && !error && <LoadingState label="앱 목록을 불러오는 중…" />}

        {listing && !enabled && (
          <EmptyState
            icon={AppWindow}
            title="이 배포에서는 앱 호스팅이 켜져 있지 않습니다"
          />
        )}

        {listing && enabled && !isAdmin && appsBody}

        {listing && enabled && isAdmin && (
          <Tabs value={tab} onValueChange={(v) => setTab(v as "apps" | "admin")}>
            <TabsList variant="line">
              <TabsTrigger value="apps">앱</TabsTrigger>
              <TabsTrigger value="admin">
                관리{pending > 0 ? ` · 대기 ${pending}` : ""}
              </TabsTrigger>
            </TabsList>
            <TabsContent value="apps" className="mt-4">
              {appsBody}
            </TabsContent>
            <TabsContent value="admin" className="mt-4">
              <AdminPanel onChanged={() => void load()} />
            </TabsContent>
          </Tabs>
        )}
      </PageBody>

      <CreateAppDialog open={creating} onOpenChange={setCreating} onCreated={onCreated} />

      <ManageSheet
        appId={manageId}
        onClose={() => setManageId(null)}
        isAdmin={isAdmin}
        teams={listing?.teams ?? []}
        onChanged={() => void load()}
      />
    </>
  );
}
