import assert from "node:assert/strict";
import { test } from "node:test";
import { runInNewContext } from "node:vm";
import { BOOTSTRAP_RECOVERY_SCRIPT } from "./bootstrap-recovery";

function browser(storage = new Map<string, string>(), earlyFailures: string[] = []) {
  const listeners = new Map<string, (event: unknown) => void>();
  const document = { readyState: "loading" };
  const calls: string[] = [];
  const location = {
    origin: "https://console.example",
    href: "https://console.example/threads/current?view=chat#last",
    reload: () => calls.push(location.href),
  };
  runInNewContext(BOOTSTRAP_RECOVERY_SCRIPT, {
    URL, location, document,
    addEventListener: listeners.set.bind(listeners),
    removeEventListener: listeners.delete.bind(listeners),
    sessionStorage: { getItem: storage.get.bind(storage), setItem: storage.set.bind(storage) },
    performance: {
      getEntriesByType: () => earlyFailures.map(name => ({ name, initiatorType: "script", responseStatus: 404 })),
    },
  });
  return { calls, document, location, error: (target: object) => listeners.get("error")?.({ target }) };
}

test("a failed bootstrap chunk reloads the same URL once across document loads", () => {
  const storage = new Map<string, string>();
  const script = { tagName: "SCRIPT", src: "/_next/static/chunks/retired.js" };
  const first = browser(storage);
  first.error(script);
  first.error(script);
  assert.deepEqual(first.calls, [first.location.href]);
  const next = browser(storage, [script.src]);
  next.error(script);
  assert.deepEqual(next.calls, []);
  assert.equal(browser(new Map(), [script.src]).calls.length, 1);
});

test("external, unrelated and post-bootstrap resource failures preserve the page", () => {
  const page = browser();
  page.error({ tagName: "SCRIPT", src: "https://app.example/_next/static/app.js" });
  page.error({ tagName: "SCRIPT", src: "/apps/demo.js" });
  page.error({ tagName: "LINK", rel: "prefetch", href: "/_next/static/chunks/optional.js" });
  page.document.readyState = "complete";
  page.error({ tagName: "LINK", rel: "stylesheet", href: "/_next/static/app.css" });
  assert.deepEqual(page.calls, []);
});
