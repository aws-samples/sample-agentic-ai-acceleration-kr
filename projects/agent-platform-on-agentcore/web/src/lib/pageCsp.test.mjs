/**
 * Run: node --test src/lib/pageCsp.test.mjs
 */
import { test } from "node:test";
import assert from "node:assert/strict";
import { originOrNull, pageCsp } from "./pageCsp.mjs";

test("frames may go to the sandbox origin and nowhere else", () => {
  assert.equal(
    pageCsp("https://agent.example.com:8443"),
    "frame-ancestors 'self'; frame-src https://agent.example.com:8443",
  );
  assert.equal(pageCsp("http://alb-1.us-west-2.elb.amazonaws.com:8081/"),
    "frame-ancestors 'self'; frame-src http://alb-1.us-west-2.elb.amazonaws.com:8081");
  assert.equal(originOrNull("https://Sandbox.example:443"), "https://sandbox.example");
  assert.equal(originOrNull("http://[::1]:3001"), "http://[::1]:3001");
});

test("without a sandbox origin no frame may be navigated anywhere", () => {
  for (const unset of [undefined, "", "   ", null]) {
    assert.equal(pageCsp(unset), "frame-ancestors 'self'; frame-src 'none'");
  }
});

test("a developer machine gets the local sandbox port", () => {
  assert.equal(pageCsp("", true), "frame-ancestors 'self'; frame-src http://localhost:3001");
  // A configured origin still wins.
  assert.equal(pageCsp("http://localhost:4001", true), "frame-ancestors 'self'; frame-src http://localhost:4001");
});

test("a value that is not exactly an origin never reaches the header", () => {
  for (const bad of [
    "https://a.example; script-src *",
    "https://a.example https://evil.example",
    "https://a.example/path",
    "https://a.example?x=1",
    "https://user@a.example",
    "*",
    "https://*",
    "https://*.example",
    "https://a.example;",
    "https:",
    "javascript:alert(1)",
    "data:text/html,x",
    "a.example",
    "https://a.example\r\nX-Injected: 1",
    7,
  ]) {
    assert.equal(originOrNull(bad), null, String(bad));
    assert.equal(pageCsp(bad), "frame-ancestors 'self'; frame-src 'none'");
  }
});
