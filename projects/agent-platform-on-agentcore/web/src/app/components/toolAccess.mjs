/**
 * Pure rules behind the chat's tool-access chip and the tool-call denial box.
 * No React, no fetch.
 */
import { remainingLabel } from "../org/toolGrants.mjs";

/** The periods a person may ask for; the server caps a grant at TOOL_GRANT_MAX_DAYS. */
export const REQUEST_DAYS = [7, 30, 90];

/** The server enforces the same floor and answers with its own text when it refuses. */
export const MIN_REASON = 10;

/** Fired on `window` to open the access list from outside the chip (a denied tool call). */
export const OPEN_TOOL_ACCESS_EVENT = "tool-access:open";

export const canSubmitRequest = (reason) => String(reason ?? "").trim().length >= MIN_REASON;

const GATE_MARKER = /^\[identity-gate:([a-z_]+)\]/;

/** `{ code }` only when the text STARTS with the gate's marker; a marker quoted mid-text is not a denial. */
export function gateDenial(resultText) {
  if (typeof resultText !== "string") return null;
  const m = GATE_MARKER.exec(resultText);
  return m ? { code: m[1] } : null;
}

/** "도구 5/9", or null when there is nothing to show (the chip is then not rendered). */
export function chipLabel(access) {
  if (!access || access.available !== true) return null;
  return `도구 ${access.allowed}/${access.total}`;
}

const DENIED = {
  team: "내 팀에 없는 도구",
  grant_required: "쓰기 도구 · 권한 필요",
  agent_role: "이 에이전트의 권한 밖",
};

/** One status line for a tool row: an allowed tool by its basis, a denied one by its reason. */
export function accessLine(tool, nowSeconds = Math.floor(Date.now() / 1000)) {
  if (!tool.allowed) return DENIED[tool.reason] ?? "";
  switch (tool.basis) {
    case "admin":
      return "관리자";
    case "shared":
      return "모두 사용";
    case "team":
      return tool.team ? `${tool.team} 팀` : "내 팀";
    case "conditioned":
      return tool.team ? `${tool.team} 팀 · 조건부` : "조건부";
    case "personal":
      return `개인 권한 · ${remainingLabel(tool.expires_at, nowSeconds)}`;
    default:
      return "";
  }
}
