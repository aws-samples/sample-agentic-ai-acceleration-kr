import test from "node:test";
import assert from "node:assert/strict";

import {
  DEFAULT_LAYOUT,
  WIDGET_IDS,
  moveWidget,
  reconcileLayout,
  replaceViewWidgets,
  setSpan,
  spanClass,
  toggleWidget,
  visibleWidgets,
} from "./layoutModel.mjs";

const layout = () => DEFAULT_LAYOUT.widgets.map((w) => ({ ...w }));

test("the client's widget list matches the server's", () => {
  // The server validates layouts against its own WIDGET_IDS. If the two drift,
  // a widget the client offers is silently dropped on save and the user's change
  // appears to have been ignored. Kept as a literal rather than derived, because
  // the point is to fail when only one side is edited — which is what adding
  // `users` and `guardrail` to serve the per-user and governance panels did.
  assert.deepEqual(WIDGET_IDS, [
    "kpi",
    "trend",
    "cost_composition",
    "teams",
    "users",
    "leaderboard",
    "model_mix",
    "reuse",
    "policy",
    "guardrail",
  ]);
});

test("moveWidget reorders without mutating its input", () => {
  const before = layout();
  const after = moveWidget(before, "trend", "kpi");

  assert.equal(after[0].id, "trend");
  assert.equal(before[0].id, "kpi", "input must not be mutated");
});

test("moving a widget onto itself changes nothing", () => {
  const before = layout();
  assert.deepEqual(moveWidget(before, "kpi", "kpi"), before);
});

test("moving an unknown id is a no-op rather than a crash", () => {
  const before = layout();
  assert.deepEqual(moveWidget(before, "ghost", "kpi"), before);
  assert.deepEqual(moveWidget(before, "kpi", "ghost"), before);
});

test("toggleWidget flips visibility without reordering", () => {
  const after = toggleWidget(layout(), "reuse");
  assert.equal(after.find((w) => w.id === "reuse").visible, false);
  assert.deepEqual(after.map((w) => w.id), WIDGET_IDS);
});

test("setSpan accepts only half and full", () => {
  assert.equal(setSpan(layout(), "kpi", "half").find((w) => w.id === "kpi").span, "half");
  assert.equal(setSpan(layout(), "kpi", "quarter").find((w) => w.id === "kpi").span, "full");
});

test("visibleWidgets keeps order and drops the hidden", () => {
  const after = toggleWidget(layout(), "leaderboard");
  assert.deepEqual(
    visibleWidgets(after).map((w) => w.id),
    WIDGET_IDS.filter((id) => id !== "leaderboard"),
  );
});

test("spanClass maps to grid columns, not to pixel widths", () => {
  assert.match(spanClass("full"), /col-span-2/);
  assert.match(spanClass("half"), /col-span-1/);
  assert.match(spanClass("nonsense"), /col-span-2/);
});

test("reconcileLayout mirrors the server: unknown ids dropped, new ids appended", () => {
  const result = reconcileLayout({
    version: 1,
    widgets: [
      { id: "gone", span: "full", visible: true },
      { id: "trend", span: "half", visible: false },
    ],
  });

  assert.equal(result.widgets[0].id, "trend");
  assert.equal(result.widgets[0].visible, false);
  assert.deepEqual(
    new Set(result.widgets.map((w) => w.id)),
    new Set(WIDGET_IDS),
  );
});

test("reconcileLayout survives every shape of garbage", () => {
  for (const junk of [null, undefined, {}, { widgets: 3 }, { version: 99, widgets: [] }]) {
    assert.deepEqual(reconcileLayout(junk).widgets, DEFAULT_LAYOUT.widgets);
  }
});

test("a layout saved before the cost widgets existed gets them appended", () => {
  const result = reconcileLayout({
    version: 1,
    widgets: [
      { id: "kpi", span: "full", visible: true },
      { id: "trend", span: "full", visible: true },
    ],
  });
  const ids = result.widgets.map((w) => w.id);
  assert.deepEqual(ids.slice(0, 2), ["kpi", "trend"]);
  assert.ok(ids.includes("cost_composition") && ids.includes("model_mix"));
  assert.ok(result.widgets.find((w) => w.id === "model_mix").visible);
});

test("a layout saved while billed was its own widget is laid out in the default order", () => {
  const result = reconcileLayout({
    version: 1,
    widgets: [
      { id: "kpi", span: "full", visible: true },
      { id: "cost_composition", span: "half", visible: false },
      { id: "model_mix", span: "half", visible: true },
      { id: "billed", span: "full", visible: true },
      { id: "guardrail", span: "half", visible: true },
      { id: "users", span: "full", visible: true },
    ],
  });
  const ids = result.widgets.map((w) => w.id);
  assert.ok(!ids.includes("billed"));
  assert.deepEqual(ids, WIDGET_IDS);
  assert.equal(result.widgets.find((w) => w.id === "guardrail").span, "half", "stored span survives");
  assert.deepEqual(result.widgets.find((w) => w.id === "cost_composition"), {
    id: "cost_composition",
    span: "full",
    visible: true,
  });
  // Once saved without `billed`, the reader's own order wins.
  const saved = reconcileLayout(result);
  assert.deepEqual(reconcileLayout({ ...saved, widgets: moveWidget(saved.widgets, "cost_composition", "kpi") }).widgets[0].id, "cost_composition");
});

test("both old cost widgets hidden stays hidden after the merge", () => {
  const result = reconcileLayout({
    version: 1,
    widgets: [
      { id: "cost_composition", span: "half", visible: false },
      { id: "billed", span: "full", visible: false },
    ],
  });
  assert.equal(result.widgets.find((w) => w.id === "cost_composition").visible, false);
});

test("editing a view preserves hidden widgets and the interleaved slots of other views", () => {
  const widgets = [
    { id: "kpi", span: "full", visible: true },
    { id: "teams", span: "half", visible: false },
    { id: "trend", span: "half", visible: true },
    { id: "model_mix", span: "full", visible: true },
  ];
  const updated = [{ ...widgets[2], visible: false }, { ...widgets[0], span: "half" }];
  assert.deepEqual(replaceViewWidgets(widgets, updated), [updated[0], widgets[1], updated[1], widgets[3]]);
  assert.equal(widgets[0].id, "kpi");
});
