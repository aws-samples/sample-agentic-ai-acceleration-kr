import assert from "node:assert/strict";
import { test } from "node:test";
import { attachWhenStarted, promoteStarted, stillWaiting } from "./turnQueue.mjs";

const q = (id) => ({ message: { id, type: "human", content: id } });
const m = (id, type = "human") => ({ id, type, content: id });
const idle = new Error("idle");
const options = (over = {}) => ({
  isIdle: (e) => e === idle, signal: new AbortController().signal, tries: 3, delayMs: 1, ...over,
});

test("a request that already started is not shown as waiting too", () => {
  assert.deepEqual(stillWaiting([q("a"), q("b")], [m("a"), m("x", "ai")]), [q("b")]);
  assert.deepEqual(stillWaiting(undefined, []), []);
});

test("the question of the joined run moves from the queue into the conversation", () => {
  const next = promoteStarted([m("1"), m("2", "ai")], [q("a"), q("b")], ["1", "2", "a"]);
  assert.deepEqual(next.messages.map((x) => x.id), ["1", "2", "a"]);
  assert.deepEqual(next.queued, [q("b")]);
});

test("a question the stored transcript already had is not added twice", () => {
  const next = promoteStarted([m("a")], [q("a")], ["a"]);
  assert.deepEqual(next.messages.map((x) => x.id), ["a"]);
  assert.deepEqual(next.queued, []);
});

test("joining any other run leaves both lists as they are", () => {
  const messages = [m("1")];
  const queued = [q("a")];
  const next = promoteStarted(messages, queued, ["1"]);
  assert.equal(next.messages, messages);
  assert.equal(next.queued, queued);
});

test("the gap between two turns is waited out", async () => {
  let calls = 0;
  const got = await attachWhenStarted(async () => {
    if (++calls < 3) throw idle;
    return "stream";
  }, options());
  assert.equal(got, "stream");
});

test("a queue on hold is reported, a real failure is thrown", async () => {
  assert.equal(await attachWhenStarted(async () => { throw idle; }, options()), null);
  await assert.rejects(attachWhenStarted(async () => { throw new Error("500"); }, options()), /500/);
});

test("nothing more is asked once the person has left", async () => {
  const controller = new AbortController();
  let calls = 0;
  const got = await attachWhenStarted(async () => {
    calls++;
    controller.abort();
    throw idle;
  }, options({ signal: controller.signal }));
  assert.equal(got, null);
  assert.equal(calls, 1);
});
