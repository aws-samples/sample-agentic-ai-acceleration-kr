import assert from "node:assert/strict";
import { test } from "node:test";

import { REVIEW_ITEMS, reviewComplete } from "./reviewChecklist.mjs";

test("approval is offered only when every item is confirmed", () => {
  assert.equal(reviewComplete([]), false);
  assert.equal(reviewComplete(["source", "permissions"]), false);
  assert.equal(reviewComplete(REVIEW_ITEMS.map((item) => item.key)), true);
});

test("an item that is not on the list does not stand in for one that is", () => {
  assert.equal(reviewComplete(["source", "permissions", "vibes"]), false);
});
