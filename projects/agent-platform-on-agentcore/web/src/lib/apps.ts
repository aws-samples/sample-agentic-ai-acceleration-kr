/**
 * Client for the hosted apps API at /api/apps/*.
 *
 * Uploads are answered as soon as the record is written; the hosting work runs
 * on the server afterwards, so `status` is a progress report. The page polls the
 * listing while any app is PROVISIONING.
 *
 * Every error carries the server's Korean `detail` as-is (see AppApiError).
 */

import { authedFetch } from "./http";

export type AppStatus = "provisioning" | "live" | "error" | "suspended" | "deleting";
export type AppVisibility = "private" | "team" | "org";

/** Values the server reports as `step` while an operation runs. */
export type AppStep =
  | "queued"
  | "close"
  | "deploy:preview"
  | "verify:preview"
  | "deploy:production"
  | "verify:production"
  | "reconcile";

/** The bundle's files as stored, after validation. */
/** The conversation artifact a version was published from. */
export interface VersionSource {
  artifact_id: string;
  artifact_version: number;
  thread_id: string;
  title: string;
}

/** Names the artifact an upload comes from; the server looks up the rest. */
export interface ArtifactRef {
  artifactId: string;
  version: number;
}

export interface VersionFile {
  path: string;
  size: number;
}

export interface AppVersion {
  n: number;
  sha256: string;
  size: number;
  files: number;
  uploaded_by_email: string;
  uploaded_at: string;
  /** Empty on versions uploaded before this was recorded. */
  filename?: string;
  source?: VersionSource | null;
  warnings: string[];
  external_refs: string[];
}

export interface AppError {
  step: string;
  message: string;
  at: string;
}

/** An org-wide publish an admin has not decided yet. */
export interface PendingPublish {
  visibility: AppVisibility;
  team?: string | null;
  version: number;
  requested_by_email: string;
  requested_at: string;
  note: string;
}

export interface DriftFinding {
  kind: string;
  severity: string;
  env: string;
  detail: string;
  at: string;
}

/**
 * One app as the caller may see it. The fields after `is_owner` are present only
 * when `can_manage` is true, so they are optional here.
 */
export interface AppView {
  app_id: string;
  title: string;
  description: string;
  owner_email: string;
  visibility: AppVisibility;
  team: string | null;
  status: AppStatus;
  /** Production URL; empty when nothing is published. */
  url: string;
  published_version: number | null;
  updated_at: string;
  created_at: string;
  can_manage: boolean;
  is_owner: boolean;
  /**
   * The version whose picture this caller may see (the published copy first,
   * then, for whoever manages it, the preview), or null when none was taken.
   */
  thumbnail_version: number | null;

  step?: AppStep | string;
  error?: AppError | null;
  /** True when a provisioning run stopped moving and the server gave up on it. */
  stalled?: boolean;
  preview_url?: string;
  preview_version?: number | null;
  served?: { preview?: number; production?: number };
  versions?: AppVersion[];
  pending?: PendingPublish | null;
  suspended_at?: string;
  suspended_reason?: string;
  drift?: DriftFinding[];
  reconciled_at?: string;
}

export interface AppQuota {
  used: number;
  limit: number;
  mine: number;
  per_user: number;
}

export interface AppsListing {
  enabled: boolean;
  apps: AppView[];
  quota: AppQuota | null;
  /** Teams the caller may publish to. */
  teams: string[];
  is_admin: boolean;
  /** Pending org-wide requests. Admins only; 0 for everyone else. */
  pending: number;
}

/** What validating an upload found. `errors` non-empty means refused. */
export interface BundleReport {
  ok: boolean;
  errors: string[];
  warnings: string[];
  files: number;
  size: number;
  html_files: number;
  external_refs: string[];
  wrapper_stripped: string | null;
  /** What index.html's <title> and meta description say; "" when absent. */
  page_title: string;
  page_description: string;
}

export interface PublishBody {
  visibility: AppVisibility;
  team?: string;
  version?: number;
  note?: string;
}

export interface AdminOverview {
  configured: boolean;
  enabled: boolean;
  /** Apps are served at `<app>.<domain>`. */
  domain: string;
  /** How long a pass to an app lasts. */
  session_seconds: number;
  self_approval: boolean;
  /** `{}` before the first pass; afterwards the reconcile summary plus `at`. */
  last_reconcile: Partial<ReconcileSummary> & { at?: string; configured?: boolean };
  apps: AppView[];
  quota: AppQuota | null;
}

export interface ReconcileSummary {
  checked: number;
  repaired: Array<{ app_id: string; findings?: string[]; status?: string }>;
  failed: Array<{ app_id: string; message?: string; findings?: string[]; status?: string }>;
  /** App hosts that were being served with no record; the pass took them down. */
  orphans: string[];
}

/** An API error that keeps its status code. `message` is the server's Korean text. */
export class AppApiError extends Error {
  readonly status: number;

  constructor(status: number, message: string) {
    super(message);
    this.name = "AppApiError";
    this.status = status;
  }
}

const API_BASE = process.env.NEXT_PUBLIC_API_URL ?? "";

/**
 * Shows the server's `detail` when it is a sentence. FastAPI's own validation
 * errors put an array there in English; those are replaced with a Korean line.
 */
async function fail(response: Response): Promise<never> {
  const body = await response.json().catch(() => ({}));
  const detail = typeof body.detail === "string" ? body.detail : "";
  throw new AppApiError(
    response.status,
    detail || `요청을 처리하지 못했습니다 (HTTP ${response.status}).`
  );
}

async function request<T>(endpoint: string, options: RequestInit = {}): Promise<T> {
  const response = await authedFetch(`${API_BASE}${endpoint}`, options);
  if (!response.ok) await fail(response);
  return response.json();
}

/** Multipart POST/PUT. No Content-Type: the browser must supply the boundary. */
async function requestForm<T>(endpoint: string, form: FormData): Promise<T> {
  const response = await authedFetch(
    `${API_BASE}${endpoint}`,
    { method: "POST", body: form },
    true
  );
  if (!response.ok) await fail(response);
  return response.json();
}

export const MAX_BUNDLE_BYTES = 50 * 1024 * 1024;

export function listApps(): Promise<AppsListing> {
  return request<AppsListing>("/api/apps");
}

/** The agent that writes apps in the chat, if this deployment has one. */
export interface BuilderStatus {
  configured: boolean;
  harness_arn: string | null;
  status: string | null;
  /** It runs an older image than the deployment names. */
  outdated: boolean;
}

export function getBuilder(): Promise<BuilderStatus> {
  return request<BuilderStatus>("/api/apps/builder");
}

/** Admin: create the builder, or move it to the deployment's current image. */
export function ensureBuilder(): Promise<BuilderStatus> {
  return request<BuilderStatus>("/api/apps/builder", { method: "POST" });
}

export function getApp(appId: string): Promise<AppView> {
  return request<AppView>(`/api/apps/${encodeURIComponent(appId)}`);
}

/** Checks a bundle without storing it. Safe to call on every file choice. */
export function validateBundle(file: File): Promise<BundleReport> {
  const form = new FormData();
  form.append("file", file);
  return requestForm<BundleReport>("/api/apps/validate", form);
}

export function createApp(input: {
  appId: string;
  title: string;
  description: string;
  file: File;
  source?: ArtifactRef;
}): Promise<AppView> {
  const form = new FormData();
  form.append("app_id", input.appId);
  form.append("title", input.title);
  form.append("description", input.description);
  form.append("file", input.file);
  appendSource(form, input.source);
  return requestForm<AppView>("/api/apps", form);
}

function appendSource(form: FormData, source?: ArtifactRef) {
  if (!source) return;
  form.append("artifact_id", source.artifactId);
  form.append("artifact_version", String(source.version));
}

/** The files a version is made of, read from the stored bundle. */
export function listVersionFiles(appId: string, n: number): Promise<VersionFile[]> {
  return request<VersionFile[]>(
    `/api/apps/${encodeURIComponent(appId)}/versions/${n}/files`
  );
}

export function addAppVersion(
  appId: string,
  file: File,
  source?: ArtifactRef
): Promise<AppView> {
  const form = new FormData();
  form.append("file", file);
  appendSource(form, source);
  return requestForm<AppView>(`/api/apps/${encodeURIComponent(appId)}/versions`, form);
}

/**
 * Sets who can open the app. For "org" the response has `pending` set instead of
 * a changed visibility when the caller needs an admin's approval.
 */
export function publishApp(appId: string, body: PublishBody): Promise<AppView> {
  return request<AppView>(`/api/apps/${encodeURIComponent(appId)}/publish`, {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export function retryApp(appId: string): Promise<AppView> {
  return request<AppView>(`/api/apps/${encodeURIComponent(appId)}/retry`, {
    method: "POST",
  });
}

export async function deleteApp(appId: string): Promise<void> {
  const response = await authedFetch(
    `${API_BASE}/api/apps/${encodeURIComponent(appId)}`,
    { method: "DELETE" }
  );
  if (!response.ok) await fail(response);
}

/**
 * The picture on an app's card as an object URL, or null when it cannot be read.
 *
 * Fetched rather than put in `<img src>`: the route needs the Authorization
 * header, which a plain `<img>` does not send (see browserScreenshots.ts). The
 * caller owns the URL and must `URL.revokeObjectURL` it.
 */
export async function fetchAppThumbnail(appId: string, version: number): Promise<string | null> {
  try {
    const response = await authedFetch(
      `${API_BASE}/api/apps/${encodeURIComponent(appId)}/thumbnail/${version}`
    );
    if (!response.ok) return null;
    return URL.createObjectURL(await response.blob());
  } catch {
    return null;
  }
}

// ── admin ────────────────────────────────────────────────────────────────────

/**
 * Asks whether the caller may open an app host. The answer is an address on
 * that host which lets this browser in; a host the caller may not open and one
 * that does not exist are the same 404.
 */
export function openApp(host: string, path: string, nonce: string): Promise<{ url: string }> {
  return request<{ url: string }>("/api/apps/open", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ host, path, nonce }),
  });
}

export function getAdminOverview(): Promise<AdminOverview> {
  return request<AdminOverview>("/api/apps/admin/overview");
}

export function approveApp(appId: string): Promise<AppView> {
  return request<AppView>(`/api/apps/${encodeURIComponent(appId)}/approve`, {
    method: "POST",
  });
}

export function rejectApp(appId: string, reason: string): Promise<AppView> {
  return request<AppView>(`/api/apps/${encodeURIComponent(appId)}/reject`, {
    method: "POST",
    body: JSON.stringify({ reason }),
  });
}

export function suspendApp(appId: string, reason: string): Promise<AppView> {
  return request<AppView>(`/api/apps/${encodeURIComponent(appId)}/suspend`, {
    method: "POST",
    body: JSON.stringify({ reason }),
  });
}

export function resumeApp(appId: string): Promise<AppView> {
  return request<AppView>(`/api/apps/${encodeURIComponent(appId)}/resume`, {
    method: "POST",
  });
}

/** Compares every record with what AWS holds, and repairs what it can. */
export function reconcileApps(): Promise<ReconcileSummary> {
  return request<ReconcileSummary>("/api/apps/admin/reconcile", { method: "POST" });
}
