import assert from "node:assert/strict";
import { test } from "node:test";
import { closeViewerTransport, fetchRuntimeSandboxOrigin } from "./viewer";

test("a later viewer can retry config while concurrent viewers share the request", async () => {
  Object.defineProperty(globalThis, "window", { value: { location: new URL("https://platform.example") } });
  let calls = 0;
  globalThis.fetch = async () => ++calls === 1 ? new Response(null, { status: 503 })
    : Response.json({ sandboxOrigin: "https://sandbox.example/" });
  const first = fetchRuntimeSandboxOrigin();
  assert.equal(first, fetchRuntimeSandboxOrigin());
  await assert.rejects(first, /503/);
  assert.equal(await fetchRuntimeSandboxOrigin(), "https://sandbox.example");
  assert.equal(await fetchRuntimeSandboxOrigin(), "https://sandbox.example");
  assert.equal(calls, 2);
});

test("the frame transport closes on graceful shutdown and on an unresponsive frame", async () => {
  for (const acknowledged of [true, false]) {
    let requests = 0, responses = 0, closed = 0;
    const transport = {
      onmessage: (message: object) => { if ("method" in message) requests++; else responses++; },
      close: async () => { closed++; },
    };
    const done = closeViewerTransport({
      teardownResource: async (_, options) => {
        assert.equal(options?.timeout, 1000);
        transport.onmessage({ method: "tools/call" });
        transport.onmessage({ id: 1, result: {} });
        if (!acknowledged) throw new Error("Timed out waiting for frame");
        return {};
      },
    }, transport);
    await done;
    assert.deepEqual([requests, responses, closed], [0, 1, 1]);
  }
});
