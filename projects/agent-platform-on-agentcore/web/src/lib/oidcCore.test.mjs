import { test } from "node:test";
import assert from "node:assert/strict";
import {
  base64UrlEncode,
  sha256Challenge,
  sha256Bytes,
  buildAuthorizeUrl,
  parseCallbackParams,
  authConfigUrl,
  nonceMatches,
} from "./oidcCore.mjs";

test("base64UrlEncode is url-safe and unpadded", () => {
  const out = base64UrlEncode(new Uint8Array([251, 255, 191]));
  assert.ok(!out.includes("+") && !out.includes("/") && !out.includes("="));
});

test("sha256Challenge matches the RFC 7636 test vector", async () => {
  // RFC 7636 Appendix B
  const verifier = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk";
  const challenge = await sha256Challenge(verifier);
  assert.equal(challenge, "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM");
});

test("the pure-JS fallback digests like crypto.subtle", async () => {
  // The plain-HTTP ALB has no crypto.subtle; the fallback must produce the
  // identical challenge or the token exchange fails with invalid_grant.
  const verifier = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk";
  const fallback = base64UrlEncode(sha256Bytes(new TextEncoder().encode(verifier)));
  assert.equal(fallback, "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM");
  // And on an input longer than one 64-byte block.
  const long = "x".repeat(200);
  const viaSubtle = base64UrlEncode(
    new Uint8Array(await globalThis.crypto.subtle.digest("SHA-256", new TextEncoder().encode(long)))
  );
  assert.equal(base64UrlEncode(sha256Bytes(new TextEncoder().encode(long))), viaSubtle);
});

test("buildAuthorizeUrl includes the required params", () => {
  const url = new URL(
    buildAuthorizeUrl({
      authorizationEndpoint: "https://idp/authorize",
      clientId: "c1",
      redirectUri: "https://app/auth/callback",
      scopes: "openid profile email",
      state: "st",
      nonce: "no",
      codeChallenge: "ch",
    })
  );
  assert.equal(url.origin + url.pathname, "https://idp/authorize");
  assert.equal(url.searchParams.get("response_type"), "code");
  assert.equal(url.searchParams.get("client_id"), "c1");
  assert.equal(url.searchParams.get("redirect_uri"), "https://app/auth/callback");
  assert.equal(url.searchParams.get("scope"), "openid profile email");
  assert.equal(url.searchParams.get("state"), "st");
  assert.equal(url.searchParams.get("nonce"), "no");
  assert.equal(url.searchParams.get("code_challenge"), "ch");
  assert.equal(url.searchParams.get("code_challenge_method"), "S256");
  // Force the account picker every time; otherwise Entra silently reuses the
  // browser session and nobody can switch accounts.
  assert.equal(url.searchParams.get("prompt"), "select_account");
});

test("parseCallbackParams reads code/state/error", () => {
  assert.deepEqual(parseCallbackParams("?code=abc&state=xyz"), {
    code: "abc",
    state: "xyz",
    error: null,
  });
  assert.equal(parseCallbackParams("?error=access_denied").error, "access_denied");
});

test("authConfigUrl carries the page origin so the server can pick the matching redirect_uri", () => {
  // Same-origin GETs carry no Origin header, so the origin has to be explicit.
  assert.equal(
    authConfigUrl("", "http://localhost:3000"),
    "/api/auth/config?origin=http%3A%2F%2Flocalhost%3A3000"
  );
  assert.equal(
    authConfigUrl("https://api.example.com", "https://agents.example.com"),
    "https://api.example.com/api/auth/config?origin=https%3A%2F%2Fagents.example.com"
  );
  // No origin to send (server-side render): the plain URL.
  assert.equal(authConfigUrl("", undefined), "/api/auth/config");
});

test("nonceMatches accepts only the nonce this browser sent", () => {
  assert.equal(nonceMatches({ nonce: "n-1" }, "n-1"), true);
  assert.equal(nonceMatches({ nonce: "n-2" }, "n-1"), false);
  // An id_token without a nonce claim does not prove it belongs to this login.
  assert.equal(nonceMatches({ sub: "u" }, "n-1"), false);
  assert.equal(nonceMatches(null, "n-1"), false);
  // Nothing stored (cleared or never set) never matches, even a missing claim.
  assert.equal(nonceMatches({}, null), false);
  assert.equal(nonceMatches({ nonce: "" }, ""), false);
});
