import assert from "node:assert/strict";
import { test } from "node:test";

import { accessLine, chipLabel, gateDenial, canSubmitRequest, REQUEST_DAYS, MIN_REASON } from "./toolAccess.mjs";

const NOW = 1_800_000_000;

test("only a result that starts with the gate marker is a gate denial", () => {
  assert.deepEqual(gateDenial("[identity-gate:grant_required] 권한 확인: ..."), { code: "grant_required" });
  assert.equal(gateDenial("Error: [identity-gate:x] in the middle"), null);
  assert.equal(gateDenial("[identity-gate:] empty"), null);
  assert.equal(gateDenial("[identity-gate:Bad1] upper"), null);
  assert.equal(gateDenial(undefined), null);
  assert.equal(gateDenial(null), null);
  assert.equal(gateDenial(42), null);
});

test("chip is hidden when access is unavailable", () => {
  assert.equal(chipLabel({ available: false }), null);
  assert.equal(chipLabel(null), null);
  assert.equal(chipLabel(undefined), null);
  assert.equal(chipLabel({ available: true, allowed: 5, total: 9 }), "도구 5/9");
  assert.equal(chipLabel({ available: true, allowed: 0, total: 0 }), "도구 0/0");
});

test("an allowed tool is described by its basis", () => {
  const t = (basis, extra = {}) => ({ allowed: true, basis, reason: "", team: "", ...extra });
  assert.equal(accessLine(t("admin"), NOW), "관리자");
  assert.equal(accessLine(t("shared"), NOW), "모두 사용");
  assert.equal(accessLine(t("team", { team: "data" }), NOW), "data 팀");
  assert.equal(accessLine(t("conditioned", { team: "data" }), NOW), "data 팀 · 조건부");
  assert.equal(accessLine(t("personal", { expires_at: NOW + 3 * 86400 + 5 }), NOW), "개인 권한 · 3일 남음");
  assert.equal(accessLine(t("personal", { expires_at: NOW + 7200 }), NOW), "개인 권한 · 2시간 남음");
});

test("an allowed tool without a team name reads without a leading blank", () => {
  const t = (basis) => ({ allowed: true, basis, reason: "", team: "" });
  assert.equal(accessLine(t("team"), NOW), "내 팀");
  assert.equal(accessLine(t("conditioned"), NOW), "조건부");
});

test("a denied tool is described by its reason", () => {
  const d = (reason) => ({ allowed: false, basis: "", reason });
  assert.equal(accessLine(d("team"), NOW), "내 팀에 없는 도구");
  assert.equal(accessLine(d("grant_required"), NOW), "쓰기 도구 · 권한 필요");
  assert.equal(accessLine(d("agent_role"), NOW), "이 에이전트의 권한 밖");
});

test("a denied tool ignores a stale basis and an unknown state reads empty", () => {
  assert.equal(accessLine({ allowed: false, basis: "admin", reason: "team" }, NOW), "내 팀에 없는 도구");
  assert.equal(accessLine({ allowed: false, basis: "", reason: "something_new" }, NOW), "");
  assert.equal(accessLine({ allowed: true, basis: "something_new" }, NOW), "");
});

test("accessLine defaults to the current time", () => {
  const soon = Math.floor(Date.now() / 1000) + 2 * 86400 + 60;
  assert.equal(accessLine({ allowed: true, basis: "personal", expires_at: soon }), "개인 권한 · 2일 남음");
});

test("a request needs a reason of at least ten characters after trimming", () => {
  assert.equal(MIN_REASON, 10);
  assert.deepEqual(REQUEST_DAYS, [7, 30, 90]);
  assert.equal(canSubmitRequest("   짧은 사유   "), false);
  assert.equal(canSubmitRequest("1234567890"), true);
  assert.equal(canSubmitRequest("  123456789  "), false);
  assert.equal(canSubmitRequest(""), false);
});
