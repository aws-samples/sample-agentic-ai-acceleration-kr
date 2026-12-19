/**
 * Pure rules behind the tool-grant screens (도구, 권한 요청, a person's grants).
 * No React, no fetch: what counts as live, how time reads, which teams a
 * "write" mark would catch.
 */

/** Approve offers these periods; the server caps a grant at TOOL_GRANT_MAX_DAYS (default 90). */
export const APPROVE_DAYS = [7, 30, 90];

/**
 * The state a grant row reads as right now. The row says "active" until the
 * server purges it, but it is valid only while `expires_at > now`, so an
 * active row without a future expiry reads as expired.
 */
export function grantState(grant, nowSeconds) {
  if (grant.status !== "active") return grant.status;
  return grant.expires_at != null && grant.expires_at > nowSeconds ? "active" : "expired";
}

/** "3일 남음", "5시간 남음", "1시간 미만"; "만료됨" at or past the expiry instant. */
export function remainingLabel(expiresAt, nowSeconds) {
  const left = expiresAt == null ? 0 : expiresAt - nowSeconds;
  if (left <= 0) return "만료됨";
  const days = Math.floor(left / 86400);
  if (days >= 1) return `${days}일 남음`;
  const hours = Math.floor(left / 3600);
  return hours >= 1 ? `${hours}시간 남음` : "1시간 미만";
}

const hasReason = (team, tool) => Boolean(((team.tool_reasons || {})[tool] || {}).reason?.trim());

/** Names of the teams that list `tool` without a reason: marking it "write" takes it from them. */
export function teamsLosingTool(tool, teams) {
  return teams.filter((t) => (t.allowed_tools || []).includes(tool) && !hasReason(t, tool)).map((t) => t.name);
}

/** The team's write tools that still lack a reason, in the team's own order. */
export function writeNeedsReason(team, writeTools) {
  const write = new Set(writeTools);
  return (team.allowed_tools || []).filter((t) => write.has(t) && !hasReason(team, t));
}

/** The preselected approve period: the requested one if offered, else the smallest offered one above it. */
export function approveDays(requested) {
  if (requested == null) return APPROVE_DAYS[0];
  return APPROVE_DAYS.find((d) => d >= requested) ?? APPROVE_DAYS[APPROVE_DAYS.length - 1];
}

/**
 * Which save re-applies the platform forbid policy. The server rewrites the
 * whole policy on every tool save, so any live tool saved with the marks it
 * already has does it; one that is already marked is preferred so the save
 * changes nothing else. `view` is the GET /tools body; null when it has no tool.
 */
export function reapplyTarget(view) {
  const teamOnly = new Set(view.team_only || []);
  const write = new Set(view.write || []);
  const tool = (view.team_only || [])[0] ?? (view.write || [])[0] ?? (view.tools || [])[0];
  if (tool === undefined) return null;
  return { tool, write: write.has(tool), team_only: teamOnly.has(tool) };
}

/**
 * The `tool_reasons` a team save sends: for the given (selected write) tools,
 * what was typed and differs from the stored reason. A reason sent for a tool
 * must be 10+ characters, so blank input is left out rather than sent empty.
 *
 * @returns {Record<string, string>}
 */
export function changedReasons(tools, typed, stored) {
  /** @type {Record<string, string>} */
  const out = {};
  for (const tool of tools) {
    const text = (typed[tool] || "").trim();
    if (text && text !== ((stored || {})[tool] || {}).reason) out[tool] = text;
  }
  return out;
}
