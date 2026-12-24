/**
 * Run: node --test src/app/components/documentLinks.test.mjs
 */
import { test } from "node:test";
import assert from "node:assert/strict";
import { safeDocumentHref } from "./documentLinks.mjs";

test("web and mail links in a document are kept", () => {
  assert.equal(safeDocumentHref("https://example.com/a?b=1"), "https://example.com/a?b=1");
  assert.equal(safeDocumentHref("http://example.com"), "http://example.com/");
  assert.equal(safeDocumentHref("mailto:someone@example.com"), "mailto:someone@example.com");
});

test("a link that would run or read something is dropped", () => {
  for (const href of [
    "javascript:alert(document.cookie)",
    "JaVaScRiPt:alert(1)",
    "  javascript:alert(1)",
    "java\nscript:alert(1)",
    "java\tscript:alert(1)",
    "data:text/html,<script>alert(1)</script>",
    "vbscript:msgbox(1)",
    "file:///etc/passwd",
    "blob:https://app.example.com/uuid",
  ]) {
    assert.equal(safeDocumentHref(href), null, href);
  }
});

test("relative links, bookmarks and empty links are dropped", () => {
  for (const href of ["", "   ", "#section", "/api/auth/logout", "page.html", "//evil.example", null, undefined, 7]) {
    assert.equal(safeDocumentHref(href), null, String(href));
  }
});
