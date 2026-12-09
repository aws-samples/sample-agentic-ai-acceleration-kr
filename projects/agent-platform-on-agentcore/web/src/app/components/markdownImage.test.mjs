/**
 * Run: node --test src/app/components/markdownImage.test.mjs
 */
import { test } from "node:test";
import assert from "node:assert/strict";
import { imageHost, isTrustedImageSrc } from "./markdownImage.mjs";

const PAGE = "https://app.example.com";

test("relative paths load without a page origin", () => {
  assert.equal(isTrustedImageSrc("/charts/a.png"), true);
  assert.equal(isTrustedImageSrc("charts/a.png"), true);
  assert.equal(isTrustedImageSrc("./a.png", PAGE), true);
});

test("same-origin absolute URLs load once the origin is known", () => {
  assert.equal(isTrustedImageSrc("https://app.example.com/a.png", PAGE), true);
  // Before the origin is known (SSR) the same URL is not trusted yet.
  assert.equal(isTrustedImageSrc("https://app.example.com/a.png", null), false);
});

test("data:image and blob: sources load", () => {
  assert.equal(isTrustedImageSrc("data:image/png;base64,AAAA"), true);
  assert.equal(isTrustedImageSrc("data:IMAGE/jpeg;base64,AAAA"), true);
  assert.equal(isTrustedImageSrc("blob:https://app.example.com/uuid"), true);
});

test("foreign origins are not trusted, including the exfiltration form", () => {
  assert.equal(isTrustedImageSrc("https://attacker.example/?d=secret", PAGE), false);
  assert.equal(isTrustedImageSrc("https://attacker.example/x.png", null), false);
  assert.equal(isTrustedImageSrc("http://attacker.example/x.png", PAGE), false);
});

test("protocol-relative and backslash tricks do not pass as relative", () => {
  assert.equal(isTrustedImageSrc("//attacker.example/x.png", PAGE), false);
  assert.equal(isTrustedImageSrc("/\\attacker.example/x.png", PAGE), false);
  assert.equal(isTrustedImageSrc("\\\\attacker.example\\x.png", PAGE), false);
});

test("other schemes and empty values are rejected", () => {
  assert.equal(isTrustedImageSrc("javascript:alert(1)", PAGE), false);
  assert.equal(isTrustedImageSrc("data:text/html,<script>x</script>", PAGE), false);
  assert.equal(isTrustedImageSrc("", PAGE), false);
  assert.equal(isTrustedImageSrc("   ", PAGE), false);
  assert.equal(isTrustedImageSrc(undefined, PAGE), false);
});

test("imageHost names the host of an external image", () => {
  assert.equal(imageHost("https://attacker.example:8443/x?d=1"), "attacker.example:8443");
  assert.equal(imageHost("//cdn.example.net/a.png"), "cdn.example.net");
});

test("imageHost is empty for same-origin, relative and unparseable sources", () => {
  assert.equal(imageHost("/a.png"), "");
  assert.equal(imageHost("data:image/png;base64,AAAA"), "");
  assert.equal(imageHost("http://[bad"), "");
  assert.equal(imageHost(42), "");
});
