/**
 * The "오늘 / 일일 경고" cell: how today's spend reads against the team's alert.
 * Pure so the tiers can be pinned: no alert means no judgement, not "ok".
 */
import assert from "node:assert/strict";
import { test } from "node:test";

import { budgetLabel, budgetTone, changedAmount, formatBudgetCell, formatUsd } from "./teamBudget.mjs";

test("no alert → muted and no ratio", () => {
  assert.deepEqual(budgetTone(1_000_000, null), { tone: "muted", ratio: null });
  assert.deepEqual(budgetTone(1_000_000, 0), { tone: "muted", ratio: null });
});

test("unknown spend → muted even with an alert", () => {
  assert.deepEqual(budgetTone(null, 5), { tone: "muted", ratio: null });
});

test("under 80% ok, 80% and above warn, at or over the alert error", () => {
  assert.equal(budgetTone(3_900_000, 5).tone, "ok");
  assert.equal(budgetTone(4_000_000, 5).tone, "warn");
  assert.equal(budgetTone(5_000_000, 5).tone, "error");
  assert.equal(budgetTone(0, 5).tone, "ok");
});

test("ratio is spend over alert", () => {
  assert.equal(budgetTone(2_500_000, 5).ratio, 0.5);
});

test("cell text: spend / alert, or — for a missing side", () => {
  assert.equal(formatBudgetCell(2_500_000, 5), "$2.50 / 경고 $5.00");
  assert.equal(formatBudgetCell(0, 5), "$0.00 / 경고 $5.00");
  assert.equal(formatBudgetCell(2_500_000, null), "$2.50 / —");
  assert.equal(formatBudgetCell(null, 5), "— / 경고 $5.00");
});

test("amounts read in cents from $1 up and in four places below it", () => {
  assert.equal(formatUsd(620_000_000), "$620.00");
  assert.equal(formatUsd(38_200_000), "$38.20");
  assert.equal(formatUsd(123_400), "$0.1234");
  assert.equal(formatUsd(0), "$0.00");
  assert.equal(formatUsd(null), "—");
});

test("at or over the limit is blocked, whatever the alert says", () => {
  assert.equal(budgetTone(20_000_000, 5, 20).tone, "blocked");
  assert.equal(budgetTone(20_000_000, null, 20).tone, "blocked");
  assert.equal(budgetTone(25_000_000, 50, 20).tone, "blocked");
  assert.equal(budgetTone(20_000_000, 5, 20).ratio, 1);
});

test("under the limit the alert still decides the tone", () => {
  assert.equal(budgetTone(6_000_000, 5, 20).tone, "error");
  assert.equal(budgetTone(4_000_000, 5, 20).tone, "warn");
  assert.equal(budgetTone(1_000_000, 5, 20).tone, "ok");
});

test("a limit without an alert warns as it gets close", () => {
  assert.equal(budgetTone(15_000_000, null, 20).tone, "ok");
  assert.equal(budgetTone(16_000_000, null, 20).tone, "warn");
  assert.equal(budgetTone(16_000_000, null, 20).ratio, 0.8);
});

test("unknown spend is muted even with a limit", () => {
  assert.deepEqual(budgetTone(null, null, 20), { tone: "muted", ratio: null });
});

test("blocked has its own word", () => {
  assert.equal(budgetLabel("blocked"), "차단");
  assert.equal(budgetLabel("error"), "초과");
  assert.equal(budgetLabel("ok"), null);
});

test("cell text names the limit when there is one", () => {
  assert.equal(formatBudgetCell(2_500_000, 5, 20), "$2.50 / 경고 $5.00 · 한도 $20.00");
  assert.equal(formatBudgetCell(2_500_000, null, 20), "$2.50 / 한도 $20.00");
  assert.equal(formatBudgetCell(2_500_000, 5, null), "$2.50 / 경고 $5.00");
});

test("an amount field is sent only when the admin changed it", () => {
  // Unchanged: left out of the PATCH, so a value another admin set meanwhile survives.
  assert.equal(changedAmount("20", 20), undefined);
  assert.equal(changedAmount("20.0", 20), undefined);
  assert.equal(changedAmount("", null), undefined);
  assert.equal(changedAmount("  ", null), undefined);
  // Changed: the new number, or null to clear.
  assert.equal(changedAmount("25", 20), 25);
  assert.equal(changedAmount("", 20), null);
  assert.equal(changedAmount("5", null), 5);
});
