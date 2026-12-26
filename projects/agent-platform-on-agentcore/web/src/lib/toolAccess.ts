/**
 * The signed-in person's own tool access on the selected agent, and the
 * request/cancel calls behind the chat's "권한 요청". Needs only a session.
 */
import { authedFetch } from "./http";

const API_BASE = process.env.NEXT_PUBLIC_API_URL ?? "";

export interface ToolAccessRow {
  tool: string;
  write: boolean;
  allowed: boolean;
  basis: string;
  reason: string;
  team: string;
  expires_at: number | null;
  requestable: boolean;
  request: { status: string; requested_at: string; request_id: string; version: number } | null;
}

export type ToolAccess =
  | { available: false }
  | { available: true; mode: string; allowed: number; total: number; tools: ToolAccessRow[] };

export interface ToolGrantRequestBody {
  tool: string;
  reason: string;
  days: number;
  thread_id?: string;
  record_id?: string;
}

async function request<T>(endpoint: string, init?: RequestInit): Promise<T> {
  const response = await authedFetch(`${API_BASE}${endpoint}`, {
    ...init,
    headers: { "Content-Type": "application/json", ...(init?.headers ?? {}) },
  });
  if (!response.ok) {
    const err = await response.json().catch(() => ({ detail: response.statusText }));
    // The server's own text (Korean) is shown as is.
    throw new Error(typeof err.detail === "string" && err.detail ? err.detail : `HTTP ${response.status}`);
  }
  if (response.status === 204) return undefined as T;
  return response.json();
}

export const fetchToolAccess = (recordId: string) =>
  request<ToolAccess>(`/api/tool-grants/access?record_id=${encodeURIComponent(recordId)}`);

export const requestToolGrant = (body: ToolGrantRequestBody) =>
  request<unknown>("/api/tool-grants/requests", { method: "POST", body: JSON.stringify(body) });

export const cancelToolGrantRequest = (tool: string, row: NonNullable<ToolAccessRow["request"]>) =>
  request<void>(`/api/tool-grants/requests/${encodeURIComponent(tool)}?request_id=${encodeURIComponent(row.request_id)}&version=${row.version}`, { method: "DELETE" });
