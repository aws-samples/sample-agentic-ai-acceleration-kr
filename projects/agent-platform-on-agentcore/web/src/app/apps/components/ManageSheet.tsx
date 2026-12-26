"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import Link from "next/link";
import { ChevronDown, ChevronRight, ExternalLink, RefreshCw, TriangleExclamationPoint, LoaderCircle, Trash } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/sheet";
import { Notice, LoadingState } from "@/app/components/PageHeader";
import {
  addAppVersion,
  deleteApp,
  getApp,
  listVersionFiles,
  publishApp,
  retryApp,
  type AppVersion,
  type AppView,
  type AppVisibility,
  type PublishBody,
  type VersionFile,
} from "@/lib/apps";
import { cn } from "@/lib/utils";
import {
  POLL_INTERVAL_MS,
  audienceLabel,
  canPublish,
  formatBytes,
  formatDateTime,
  httpsUrl,
  latestVersion,
  orgNeedsApproval,
  reportBlocks,
  sourceHref,
  sourceLine,
  stepLabel,
} from "../appsLogic.mjs";
import { BundlePicker, type BundleSelection } from "./BundlePicker";
import { AppStatusChip, VisibilityTag } from "./AppCard";

/**
 * Everything an owner or admin does to one app. Opened from a card; loads the
 * full record (with the manage-only fields) and keeps polling it while the server
 * is still provisioning.
 */
export function ManageSheet({
  appId,
  onClose,
  isAdmin,
  teams,
  onChanged,
}: {
  appId: string | null;
  onClose: () => void;
  isAdmin: boolean;
  teams: string[];
  /** Called after any change, so the listing behind the sheet catches up. */
  onChanged: () => void;
}) {
  const [app, setApp] = useState<AppView | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [selection, setSelection] = useState<BundleSelection | null>(null);
  const [deleteOpen, setDeleteOpen] = useState(false);

  // The id the sheet is showing right now. A response for an earlier app must not
  // land on top of the one the user has opened since.
  const current = useRef<string | null>(null);
  useEffect(() => {
    current.current = appId;
  }, [appId]);

  const refresh = useCallback(async () => {
    if (!appId) return;
    try {
      const next = await getApp(appId);
      if (current.current === appId) {
        setApp(next);
        setLoadError(null);
      }
    } catch (e) {
      if (current.current === appId) {
        setLoadError(e instanceof Error ? e.message : String(e));
      }
    }
  }, [appId]);

  useEffect(() => {
    setApp(null);
    setLoadError(null);
    setActionError(null);
    setSelection(null);
    setDeleteOpen(false);
    if (appId) void refresh();
  }, [appId, refresh]);

  const status = app?.status;
  useEffect(() => {
    if (!appId || status !== "provisioning") return;
    const timer = setInterval(() => void refresh(), POLL_INTERVAL_MS);
    return () => clearInterval(timer);
  }, [appId, status, refresh]);

  /** Runs one action: shows its error, takes the server's record back, and tells the listing. */
  const run = async (key: string, action: () => Promise<AppView | null>) => {
    setBusy(key);
    setActionError(null);
    try {
      const next = await action();
      if (next && current.current === next.app_id) setApp(next);
      onChanged();
    } catch (e) {
      setActionError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  };

  const retry = () => {
    if (!app) return;
    void run("retry", () => retryApp(app.app_id));
  };

  const upload = () => {
    if (!app || !selection) return;
    const file = selection.file;
    void run("upload", async () => {
      const next = await addAppVersion(app.app_id, file);
      setSelection(null);
      toast.success("새 버전을 올렸습니다. 미리보기에 먼저 배포됩니다.");
      return next;
    });
  };

  const removeApp = () => {
    if (!app) return;
    const id = app.app_id;
    void run("delete", async () => {
      await deleteApp(id);
      setDeleteOpen(false);
      onClose();
      return null;
    });
  };

  const publish = (body: PublishBody) => {
    if (!app) return;
    void run("publish", async () => {
      const next = await publishApp(app.app_id, body);
      if (next.pending) {
        toast.success("관리자 승인을 기다립니다.");
      } else {
        toast.success("공개 설정을 바꿨습니다.");
      }
      return next;
    });
  };

  const open = appId !== null;
  const onSheetOpenChange = (next: boolean) => {
    if (!next) onClose();
  };
  const title = app?.title || appId || "";

  return (
    <>
      <Sheet open={open} onOpenChange={onSheetOpenChange}>
        <SheetContent className="overflow-y-auto sm:max-w-xl">
          <SheetHeader>
            <SheetTitle>{title}</SheetTitle>
            <SheetDescription className="text-xs">
              <span className="font-mono">{appId}</span>
              {/* Who published it moved here from the card: it matters when
                  managing an app, not when picking one to open. */}
              {app?.owner_email && <> · 게시 {app.owner_email}</>}
            </SheetDescription>
          </SheetHeader>

          {loadError && (
            <Notice tone="error" icon={TriangleExclamationPoint}>
              {loadError}
            </Notice>
          )}
          {!app && !loadError && <LoadingState label="앱 정보를 불러오는 중…" />}

          {app && (
            <div className="grid gap-5">
              {actionError && (
                <Notice tone="error" icon={TriangleExclamationPoint}>
                  {actionError}
                </Notice>
              )}

              <StatusSection app={app} busy={busy !== null} onRetry={retry} retrying={busy === "retry"} />

              <AddressSection app={app} />

              <PublishSection
                key={app.app_id}
                app={app}
                teams={teams}
                isAdmin={isAdmin}
                busy={busy !== null}
                onPublish={publish}
              />

              <VersionsSection
                app={app}
                selection={selection}
                onSelect={setSelection}
                uploading={busy === "upload"}
                busy={busy !== null}
                onUpload={upload}
              />

              {app.can_manage && (
                <section className="grid gap-2 border-t border-border pt-4">
                  <div>
                    <Button
                      variant="outline"
                      size="sm"
                      className="text-destructive hover:text-destructive"
                      disabled={busy !== null || app.status === "provisioning"}
                      onClick={() => setDeleteOpen(true)}
                    >
                      <Trash className="size-3.5" />
                      앱 삭제
                    </Button>
                  </div>
                </section>
              )}
            </div>
          )}
        </SheetContent>
      </Sheet>

      <Dialog
        open={deleteOpen}
        onOpenChange={(next) => {
          if (busy === null) setDeleteOpen(next);
        }}
      >
        <DialogContent>
          <DialogHeader>
            <DialogTitle>'{title}' 삭제</DialogTitle>
            <DialogDescription>
              삭제하면 공개 주소와 미리보기가 사라집니다.
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="outline" disabled={busy !== null} onClick={() => setDeleteOpen(false)}>
              취소
            </Button>
            <Button variant="destructive" disabled={busy !== null} onClick={removeApp}>
              {busy === "delete" && <LoaderCircle className="size-4 animate-spin" />}
              삭제
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}

function StatusSection({
  app,
  busy,
  onRetry,
  retrying,
}: {
  app: AppView;
  busy: boolean;
  onRetry: () => void;
  retrying: boolean;
}) {
  return (
    <section className="grid gap-2">
      <div className="flex flex-wrap items-center gap-1.5">
        <AppStatusChip app={app} />
        <VisibilityTag app={app} />
      </div>

      {app.status === "provisioning" && (
        <Notice tone="info">{stepLabel(app.step)}</Notice>
      )}

      {app.status === "error" && (
        <Notice
          tone="error"
          icon={TriangleExclamationPoint}
          action={
            <Button size="sm" variant="outline" disabled={busy} onClick={onRetry}>
              {retrying ? (
                <LoaderCircle className="size-3.5 animate-spin" />
              ) : (
                <RefreshCw className="size-3.5" />
              )}
              다시 시도
            </Button>
          }
        >
          {app.stalled
            ? "작업이 멈춘 것 같습니다."
            : app.error?.message || "작업이 실패했습니다."}
          {app.error?.step && ` (실패 단계: ${stepLabel(app.error.step)})`}
        </Notice>
      )}

      {app.status === "suspended" && (
        <Notice tone="warning" icon={TriangleExclamationPoint}>
          관리자가 중지했습니다.{app.suspended_reason ? ` ${app.suspended_reason}` : ""}
        </Notice>
      )}
    </section>
  );
}

/**
 * The two addresses. Only an https address is a link; anything else is text, and
 * the production address is never framed inside the platform.
 */
function AddressSection({ app }: { app: AppView }) {
  const production = httpsUrl(app.url);
  const preview = httpsUrl(app.preview_url ?? "");
  return (
    <section className="grid gap-2">
      <AddressRow label="공개 주소" url={production} raw={app.url} />
      <AddressRow label="미리보기 주소" url={preview} raw={app.preview_url ?? ""} />
    </section>
  );
}

function AddressRow({ label, url, raw }: { label: string; url: string; raw: string }) {
  return (
    <div className="grid gap-0.5 text-sm">
      <span className="text-xs text-muted-foreground">{label}</span>
      {url ? (
        <a
          href={url}
          target="_blank"
          rel="noopener noreferrer"
          className="inline-flex min-w-0 items-center gap-1 break-all text-primary hover:underline"
        >
          <ExternalLink className="size-3.5 shrink-0" />
          {url}
        </a>
      ) : (
        <span className={cn("text-xs", raw ? "break-all font-mono" : "text-muted-foreground")}>
          {raw || "아직 없습니다."}
        </span>
      )}
    </div>
  );
}

/**
 * Who can open the production copy, and which version it is. Its state starts
 * from the record once, which is why the parent keys it by app id; the version
 * defaults to the newest one until the user picks another.
 */
function PublishSection({
  app,
  teams,
  isAdmin,
  busy,
  onPublish,
}: {
  app: AppView;
  teams: string[];
  isAdmin: boolean;
  busy: boolean;
  onPublish: (body: PublishBody) => void;
}) {
  const [visibility, setVisibility] = useState<AppVisibility>(app.visibility);
  const [teamPick, setTeamPick] = useState<string | null>(null);
  const [versionPick, setVersionPick] = useState<number | null>(null);
  const [note, setNote] = useState("");

  const versions = app.versions ?? [];
  const needsApproval = orgNeedsApproval({ isAdmin, isOwner: app.is_owner });
  const team = teamPick ?? app.team ?? teams[0] ?? "";
  const version = versionPick ?? latestVersion(versions);
  const ready =
    versions.length > 0 &&
    version !== null &&
    canPublish({ visibility, team, teams }) &&
    app.status !== "provisioning" &&
    app.status !== "deleting";

  const pending = app.pending;

  const options: { value: AppVisibility; label: string }[] = [
    { value: "private", label: "본인만" },
    { value: "team", label: "팀 공개" },
    { value: "org", label: needsApproval ? "조직 전체 공개 (관리자 승인 필요)" : "조직 전체 공개" },
  ];

  return (
    <section className="grid gap-3 border-t border-border pt-4">
      <h3 className="text-base font-semibold">공개 범위</h3>

      <p className="text-xs text-muted-foreground">
        공개본 {app.published_version ? `v${app.published_version}` : "없음"} · 미리보기{" "}
        {app.preview_version ? `v${app.preview_version}` : "없음"}
      </p>

      {pending && (
        <Notice tone="info">
          <span className="grid gap-0.5">
            <span className="font-medium">
              승인 대기 중: {audienceLabel(pending.visibility, pending.team)} · v{pending.version}
            </span>
            <span>
              요청 {pending.requested_by_email}
              {pending.requested_at ? ` · ${formatDateTime(pending.requested_at)}` : ""}
            </span>
            {pending.note && <span>메모: {pending.note}</span>}
          </span>
        </Notice>
      )}

      <div role="radiogroup" aria-label="공개 범위" className="grid gap-1.5 sm:grid-cols-3">
        {options.map((option) => {
          const active = visibility === option.value;
          return (
            <button
              key={option.value}
              type="button"
              role="radio"
              aria-checked={active}
              disabled={busy}
              onClick={() => setVisibility(option.value)}
              className={cn(
                "rounded-md border px-2.5 py-2 text-left text-xs transition-colors duration-150",
                "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring/50",
                active ? "border-primary bg-primary-tint/50 font-medium" : "hover:bg-muted/50"
              )}
            >
              {option.label}
            </button>
          );
        })}
      </div>

      {visibility === "team" && (
        <div className="grid gap-2">
          <Label htmlFor="publish-team">팀</Label>
          {teams.length === 0 ? (
            <p className="text-xs text-muted-foreground">공개할 수 있는 팀이 없습니다.</p>
          ) : (
            <Select value={team} onValueChange={setTeamPick}>
              <SelectTrigger id="publish-team">
                <SelectValue placeholder="팀 선택" />
              </SelectTrigger>
              <SelectContent>
                {teams.map((name) => (
                  <SelectItem key={name} value={name}>
                    {name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          )}
        </div>
      )}

      {visibility === "org" && (
        <div className="grid gap-2">
          <Label htmlFor="publish-note">메모 (선택)</Label>
          <Input
            id="publish-note"
            value={note}
            onChange={(e) => setNote(e.target.value)}
            maxLength={500}
          />
          {needsApproval && (
            <p className="text-xs text-muted-foreground">관리자가 승인하면 공개됩니다.</p>
          )}
        </div>
      )}

      {/* Narrowing to the owner keeps the published version as it is. */}
      {versions.length > 0 && visibility !== "private" && (
        <div className="grid gap-2">
          <Label htmlFor="publish-version">공개할 버전</Label>
          <Select value={version ? String(version) : ""} onValueChange={(v) => setVersionPick(Number(v))}>
            <SelectTrigger id="publish-version">
              <SelectValue placeholder="버전 선택" />
            </SelectTrigger>
            <SelectContent>
              {[...versions]
                .sort((a, b) => b.n - a.n)
                .map((v) => (
                  <SelectItem key={v.n} value={String(v.n)}>
                    v{v.n} · {formatDateTime(v.uploaded_at)}
                  </SelectItem>
                ))}
            </SelectContent>
          </Select>
        </div>
      )}

      <div>
        <Button
          size="sm"
          disabled={!ready || busy}
          onClick={() =>
            onPublish({
              visibility,
              team: visibility === "team" ? team : undefined,
              version: visibility === "private" ? undefined : version ?? undefined,
              note: visibility === "org" && note.trim() ? note.trim() : undefined,
            })
          }
        >
          적용
        </Button>
      </div>
    </section>
  );
}

function VersionsSection({
  app,
  selection,
  onSelect,
  uploading,
  busy,
  onUpload,
}: {
  app: AppView;
  selection: BundleSelection | null;
  onSelect: (next: BundleSelection | null) => void;
  uploading: boolean;
  busy: boolean;
  onUpload: () => void;
}) {
  const versions = [...(app.versions ?? [])].sort((a, b) => b.n - a.n);
  const served = app.served ?? {};

  return (
    <section className="grid gap-3 border-t border-border pt-4">
      <h3 className="text-base font-semibold">버전</h3>

      {versions.length === 0 ? (
        <p className="text-xs text-muted-foreground">아직 올린 버전이 없습니다.</p>
      ) : (
        <ul className="grid gap-2">
          {versions.map((v) => (
            <li key={v.n} className="grid gap-1 rounded-md border p-2.5 text-xs">
              <div className="flex flex-wrap items-center gap-1.5">
                <span className="font-mono font-semibold">v{v.n}</span>
                {served.production === v.n && <Badge shape="tag" variant="success">공개</Badge>}
                {served.preview === v.n && <Badge shape="tag" variant="info">미리보기</Badge>}
                <span className="text-muted-foreground">
                  {formatDateTime(v.uploaded_at)} · {v.uploaded_by_email} · {formatBytes(v.size)} · 파일 {v.files}개
                </span>
              </div>
              <VersionOrigin version={v} />
              <VersionFiles appId={app.app_id} n={v.n} />
              {v.warnings.map((message, i) => (
                <p key={i} className="text-warning">
                  {message}
                </p>
              ))}
              {v.external_refs.length > 0 && (
                <p className="text-muted-foreground">
                  외부 주소를 참조하는 리소스 {v.external_refs.length}개는 로드되지 않습니다.
                </p>
              )}
            </li>
          ))}
        </ul>
      )}

      {app.can_manage && (
        <div className="grid gap-3 rounded-md border border-dashed p-3">
          <h4 className="text-sm font-semibold">새 버전 올리기</h4>
          <BundlePicker
            selection={selection}
            onSelect={onSelect}
            disabled={busy}
          />
          <div>
            <Button
              size="sm"
              disabled={busy || !selection || reportBlocks(selection.report)}
              onClick={onUpload}
            >
              {uploading && <LoaderCircle className="size-3.5 animate-spin" />}
              올리기
            </Button>
          </div>
        </div>
      )}
    </section>
  );
}

/** What the version was made from: the conversation artifact, or the uploaded file. */
function VersionOrigin({ version }: { version: AppVersion }) {
  const line = sourceLine(version);
  if (!line) return null;
  const href = sourceHref(version.source);
  return (
    <p className="text-muted-foreground">
      출처:{" "}
      {href ? (
        <Link href={href} className="text-primary hover:underline">
          {line}
        </Link>
      ) : (
        <span className="break-all">{line}</span>
      )}
    </p>
  );
}

/** The files in one version, fetched the first time the list is opened. */
function VersionFiles({ appId, n }: { appId: string; n: number }) {
  const [open, setOpen] = useState(false);
  const [files, setFiles] = useState<VersionFile[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  const toggle = () => {
    const next = !open;
    setOpen(next);
    if (!next || files) return;
    setError(null);
    listVersionFiles(appId, n)
      .then(setFiles)
      .catch((e) => setError(e instanceof Error ? e.message : String(e)));
  };

  return (
    <div className="grid gap-1">
      <button
        type="button"
        onClick={toggle}
        aria-expanded={open}
        className="inline-flex w-fit items-center gap-1 text-muted-foreground hover:text-foreground"
      >
        {open ? <ChevronDown className="size-3.5" /> : <ChevronRight className="size-3.5" />}
        파일 목록
      </button>
      {open && error && <p className="text-destructive">{error}</p>}
      {open && !error && !files && (
        <LoaderCircle className="size-3.5 animate-spin text-muted-foreground" />
      )}
      {open && files && (
        <ul className="max-h-48 overflow-y-auto rounded-md bg-muted px-2 py-1.5 font-mono">
          {files.map((file) => (
            <li key={file.path} className="flex justify-between gap-3">
              <span className="break-all">{file.path}</span>
              <span className="shrink-0 text-muted-foreground">{formatBytes(file.size)}</span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
