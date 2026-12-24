/**
 * Pure rules behind the tool-grant screens: when a grant counts as live, how
 * its remaining time reads, which teams a "write" mark would catch, and which
 * approve period to preselect.
 */
import assert from "node:assert/strict";
import { test } from "node:test";

import {
  approveDays,
  changedReasons,
  grantState,
  remainingLabel,
  reapplyTarget,
  teamsLosingTool,
  writeNeedsReason,
} from "./toolGrants.mjs";
import { driftTitle, viewFromParams, viewQuery } from "./orgTable.mjs";

test("an active grant past its expiry reads as expired", () => {
  assert.equal(grantState({ status: "active", expires_at: 1000 }, 1000), "expired");
  assert.equal(grantState({ status: "active", expires_at: 1001 }, 1000), "active");
});

test("grants that are not active keep their own state", () => {
  for (const status of ["requested", "rejected", "revoked"]) {
    assert.equal(grantState({ status, expires_at: null }, 1000), status);
  }
});

test("an active grant with no expiry is never trusted", () => {
  assert.equal(grantState({ status: "active", expires_at: null }, 1000), "expired");
});

test("remaining time rounds down to days, then hours", () => {
  assert.equal(remainingLabel(1000 + 3 * 86400 + 5, 1000), "3일 남음");
  assert.equal(remainingLabel(1000 + 5 * 3600, 1000), "5시간 남음");
  assert.equal(remainingLabel(1000 + 60, 1000), "1시간 미만");
  assert.equal(remainingLabel(999, 1000), "만료됨");
});

test("remaining time at the expiry instant is already expired", () => {
  assert.equal(remainingLabel(1000, 1000), "만료됨");
  assert.equal(remainingLabel(null, 1000), "만료됨");
});

test("teams that list the tool without a reason would lose it", () => {
  const teams = [
    { name: "dx", allowed_tools: ["t___w"], tool_reasons: {} },
    { name: "ops", allowed_tools: ["t___w"], tool_reasons: { t___w: { reason: "x" } } },
    { name: "other", allowed_tools: ["t___r"], tool_reasons: {} },
  ];
  assert.deepEqual(teamsLosingTool("t___w", teams), ["dx"]);
});

test("a team with no tool_reasons field at all is counted too", () => {
  assert.deepEqual(teamsLosingTool("t___w", [{ name: "a", allowed_tools: ["t___w"] }]), ["a"]);
});

test("a team's write tools without a reason are listed, the reasoned ones are not", () => {
  const team = {
    allowed_tools: ["a___w1", "a___w2", "a___read", "@builtin"],
    tool_reasons: { a___w1: { reason: "월말 정산" } },
  };
  assert.deepEqual(writeNeedsReason(team, ["a___w1", "a___w2", "z___w3"]), ["a___w2"]);
});

test("a blank reason does not count", () => {
  const team = { allowed_tools: ["a___w1"], tool_reasons: { a___w1: { reason: "   " } } };
  assert.deepEqual(writeNeedsReason(team, ["a___w1"]), ["a___w1"]);
});

test("approve defaults to the requested period when it is a choice, else the next one up", () => {
  assert.equal(approveDays(7), 7);
  assert.equal(approveDays(30), 30);
  assert.equal(approveDays(90), 90);
  assert.equal(approveDays(1), 7);
  assert.equal(approveDays(8), 30);
  assert.equal(approveDays(45), 90);
  assert.equal(approveDays(365), 90);
  assert.equal(approveDays(null), 7);
});

test("re-applying the platform forbid saves a tool with the marks it already has", () => {
  const view = { tools: ["a___x", "a___y", "a___z"], write: ["a___y"], team_only: ["a___z"] };
  assert.deepEqual(reapplyTarget(view), { tool: "a___z", write: false, team_only: true });
  assert.deepEqual(reapplyTarget({ ...view, team_only: [] }), { tool: "a___y", write: true, team_only: false });
  assert.deepEqual(reapplyTarget({ ...view, team_only: [], write: [] }), { tool: "a___x", write: false, team_only: false });
  assert.equal(reapplyTarget({ tools: [], write: [], team_only: [] }), null);
});

test("a write tool that is also team-only keeps both marks when re-applied", () => {
  const view = { tools: ["a___z"], write: ["a___z"], team_only: ["a___z"] };
  assert.deepEqual(reapplyTarget(view), { tool: "a___z", write: true, team_only: true });
});

test("the platform forbid drift item has no team and still reads as a title", () => {
  assert.equal(driftTitle({ kind: "platform_forbid", team: "" }), "팀 전용 도구 정책 불일치");
  assert.equal(driftTitle({ kind: "missing_role", team: "dx" }), "실행 역할 없음 · dx");
});

test("the tools and grants views round-trip through the address", () => {
  assert.deepEqual(viewFromParams(new URLSearchParams("tab=tools")), { kind: "tools" });
  assert.deepEqual(viewFromParams(new URLSearchParams("tab=grants")), { kind: "grants" });
  assert.deepEqual(viewFromParams(new URLSearchParams("view=grants")), { kind: "grants" });
  assert.equal(viewQuery({ kind: "tools" }), "?view=tools");
  assert.equal(viewQuery({ kind: "grants" }), "?view=grants");
});

test("only reasons typed or edited are sent, so untouched ones keep their author and time", () => {
  const stored = { a___w1: { reason: "월말 정산에 필요", by: "x", at: "t" } };
  const typed = { a___w1: "월말 정산에 필요", a___w2: "  분기 마감 자동화  ", a___w3: "   ", a___r: "무시" };
  assert.deepEqual(changedReasons(["a___w1", "a___w2", "a___w3"], typed, stored), { a___w2: "분기 마감 자동화" });
  assert.deepEqual(changedReasons(["a___w1"], { a___w1: "다른 사유입니다 정말" }, stored), { a___w1: "다른 사유입니다 정말" });
});
