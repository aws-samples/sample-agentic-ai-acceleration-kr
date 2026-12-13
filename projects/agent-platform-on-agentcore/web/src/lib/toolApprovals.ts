/**
 * Answering a tool confirmation card.
 *
 * The server writes the answer where the harness's waiting hook reads it; the
 * card itself changes when the stream reports the outcome
 * (`toolApprovalResolved`), not from this response — the same answer may have
 * come from another tab, a Stop, or the clock.
 */

import { authedFetch } from "@/lib/http";

// Each lib module declares its own API_BASE — see attachments.ts:12.
const API_BASE = process.env.NEXT_PUBLIC_API_URL ?? "";

export type ToolApprovalChoice = "allow_once" | "allow_for_thread" | "deny";

/**
 * `settled` is true when the question is answered after this call — by this
 * answer (200) or by an earlier one (409, already answered or lapsed).
 */
export async function decideToolApproval(
  threadId: string,
  toolCallId: string,
  decision: ToolApprovalChoice
): Promise<{ settled: boolean; message?: string }> {
  const response = await authedFetch(
    `${API_BASE}/threads/${encodeURIComponent(threadId)}/tool-approvals/${encodeURIComponent(toolCallId)}`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ decision }),
    }
  );
  if (response.ok || response.status === 409) return { settled: true };
  const body = await response.json().catch(() => ({}));
  return { settled: false, message: body?.detail || `요청을 보내지 못했습니다 (${response.status}).` };
}
