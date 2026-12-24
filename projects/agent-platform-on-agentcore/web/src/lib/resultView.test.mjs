/**
 * How a tool's return value is shown in the chat.
 *
 * Run: node --test src/lib/resultView.test.mjs
 */
import assert from "node:assert/strict";
import { test } from "node:test";

import { resultView } from "./mcp-tools.ts";

test("a harness result, one JSON string, is shown as its tree", () => {
  const view = resultView('{"status":"SUCCESS","bytes":280}');

  assert.equal(view.kind, "json");
  assert.deepEqual(view.value, { status: "SUCCESS", bytes: 280 });
});

/* A Strands runtime relays the content blocks it stored — `[{text}|{json}]`,
   with no `type` field and no `content` wrapper — so the box used to draw the
   wrapper itself: a one-item array holding a string of escaped JSON. */
test("a runtime result's text block is unwrapped to the JSON inside it", () => {
  const view = resultView([{ text: '{"status":"SUCCESS","bytes":280}' }]);

  assert.equal(view.kind, "json");
  assert.deepEqual(view.value, { status: "SUCCESS", bytes: 280 });
});

test("a runtime result's json block is shown as that value", () => {
  const view = resultView([{ json: { code: 5 } }]);

  assert.equal(view.kind, "json");
  assert.deepEqual(view.value, { code: 5 });
});

test("a runtime result that is prose stays prose", () => {
  assert.deepEqual(resultView([{ text: "Navigated to https://example.com" }]), {
    kind: "text",
    text: "Navigated to https://example.com",
  });
});

test("an array that is not content blocks is still shown as data", () => {
  const view = resultView([{ name: "a" }, { name: "b" }]);

  assert.equal(view.kind, "json");
  assert.deepEqual(view.value, [{ name: "a" }, { name: "b" }]);
});
