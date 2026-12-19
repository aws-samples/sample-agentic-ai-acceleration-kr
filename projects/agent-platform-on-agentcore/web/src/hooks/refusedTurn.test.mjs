import assert from "node:assert/strict";
import { test } from "node:test";

import { isRefusal, withoutUnsentTurn } from "./refusedTurn.mjs";

const named = (name) => Object.assign(new Error("x"), { name });

test("a 4xx answer to the turn is a refusal: nothing ran, nothing was saved", () => {
  assert.equal(isRefusal(named("TurnRefusedError")), true);
  assert.equal(isRefusal(named("RunInFlightError")), true);
});

test("a server fault or a dropped connection is not: the run may be going on the server", () => {
  assert.equal(isRefusal(new Error("HTTP 504: Gateway Timeout")), false);
  assert.equal(isRefusal(new TypeError("Failed to fetch")), false);
  assert.equal(isRefusal("boom"), false);
  assert.equal(isRefusal(undefined), false);
});

test("the message a refused turn put on screen comes off again", () => {
  const earlier = [{ id: "1", type: "human" }, { id: "2", type: "ai" }];
  const sent = { id: "3", type: "human" };
  assert.deepEqual(withoutUnsentTurn([...earlier, sent]), earlier);
});

test("with nothing unsent at the end the conversation is left alone", () => {
  const messages = [{ id: "1", type: "human" }, { id: "2", type: "ai" }];
  assert.equal(withoutUnsentTurn(messages), messages);
  assert.deepEqual(withoutUnsentTurn([]), []);
});
