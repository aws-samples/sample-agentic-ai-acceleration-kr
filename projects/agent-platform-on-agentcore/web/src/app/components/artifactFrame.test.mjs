/**
 * Run: node --test src/app/components/artifactFrame.test.mjs
 */
import { test } from "node:test";
import assert from "node:assert/strict";
import { frameCsp, withFrameCsp } from "./artifactFrame.mjs";

function directive(name) {
  const found = frameCsp().split("; ").find((d) => d.startsWith(`${name} `));
  return found ? found.slice(name.length + 1).split(" ") : null;
}

test("the artifact's own script and style run", () => {
  assert.ok(directive("script-src").includes("'unsafe-inline'"));
  assert.ok(directive("style-src").includes("'unsafe-inline'"));
});

test("library CDNs serve code, styles and fonts", () => {
  for (const name of ["script-src", "style-src", "font-src"]) {
    assert.ok(directive(name).includes("https://cdn.jsdelivr.net"), name);
  }
});

test("nothing is sent or loaded from an arbitrary host", () => {
  assert.deepEqual(directive("default-src"), ["'none'"]);
  // Not listed, so they fall back to default-src 'none'.
  for (const name of ["connect-src", "frame-src", "object-src"]) {
    assert.equal(directive(name), null, name);
  }
  // Images and media are the classic beacon: never from another host.
  assert.deepEqual(directive("img-src"), ["data:", "blob:"]);
  assert.deepEqual(directive("media-src"), ["data:", "blob:"]);
  // Workers otherwise fall back to the CDN allowlist in script-src.
  assert.deepEqual(directive("worker-src"), ["'none'"]);
  assert.deepEqual(directive("form-action"), ["'none'"]);
  assert.deepEqual(directive("base-uri"), ["'none'"]);
});

test("no directive allows a whole scheme or a wildcard host", () => {
  for (const part of frameCsp().split("; ")) {
    for (const source of part.split(" ").slice(1)) {
      assert.notEqual(source, "https:", part);
      assert.notEqual(source, "http:", part);
      assert.ok(!source.includes("*"), part);
      assert.ok(!source.startsWith("http://"), part);
      assert.notEqual(source, "'unsafe-eval'", part);
    }
  }
});

test("the policy is the first element, ahead of anything the document loads", () => {
  const out = withFrameCsp('<img src="https://evil.example/?d=secret"><p>hi</p>');
  assert.ok(out.startsWith('<meta http-equiv="Content-Security-Policy"'));
  assert.ok(out.indexOf("<meta") < out.indexOf("<img"));
});

test("a doctype stays first so the page keeps standards mode", () => {
  const out = withFrameCsp("\n<!DOCTYPE html><html><head><title>t</title></head></html>");
  assert.match(out, /^\s*<!DOCTYPE html><meta http-equiv="Content-Security-Policy"/);
  assert.ok(out.indexOf("<meta") < out.indexOf("<title>"));
});

test("the policy cannot be closed from inside its own attribute", () => {
  assert.doesNotMatch(frameCsp(), /["<>]/);
});

test("content that is not a string still gets a policy", () => {
  assert.match(withFrameCsp(undefined), /^<meta /);
});
