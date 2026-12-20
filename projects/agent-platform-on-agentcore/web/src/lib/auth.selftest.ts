/** Session transitions across asynchronous refresh and HTTP responses (run with tsx). */
import assert from "node:assert/strict";
import { test } from "node:test";
import { clearTokens, loadTokens, refreshSession, saveTokens, userFromIdToken } from "./auth";
import { authedFetch } from "./http";
import { refreshTokens } from "./oidc";

const items = new Map<string, string>();
Object.defineProperty(globalThis, "window", { value: { location: { origin: "https://console.example" } } });
Object.defineProperty(globalThis, "localStorage", { value: {
  getItem: (key: string) => items.get(key) ?? null,
  setItem: (key: string, value: string) => items.set(key, value),
  removeItem: (key: string) => items.delete(key),
} });
function login(name: string) {
  return saveTokens({ accessToken: name, idToken: name, refreshToken: name, expiresAt: Date.now() + 3600000 });
}
function pendingResponse() {
  let resolve!: (response: Response) => void;
  const promise = new Promise<Response>((done) => { resolve = done; });
  return { promise, resolve };
}
const rotated = () => Response.json({ success: true, id_token: "new-id", access_token: "new-access", refresh_token: "rotated" });

test("a late refresh neither restores a logout nor clears a replacement login", async () => {
  for (const signOut of [true, false]) {
    const original = login("alice");
    const response = pendingResponse();
    globalThis.fetch = () => response.promise;
    const pending = refreshSession(original);
    if (signOut) clearTokens(); else login("bob");
    response.resolve(signOut ? rotated() : new Response(null, { status: 401 }));
    assert.equal(await pending, null);
    assert.equal(loadTokens()?.idToken, signOut ? undefined : "bob");
  }
});

test("concurrent and late 401s share the same rotation; 503 preserves the credential", async () => {
  const original = login("alice");
  let calls = 0;
  globalThis.fetch = async () => { calls++; return rotated(); };
  const [a, b] = await Promise.all([refreshSession(original), refreshSession(original)]);
  assert.equal(a?.refreshToken, "rotated");
  assert.equal(a?.sessionId, original.sessionId);
  assert.deepEqual(a, b);
  assert.deepEqual(await refreshSession(original), a);
  assert.equal(calls, 1);
  globalThis.fetch = async () => new Response(null, { status: 503 });
  assert.equal(await refreshSession(), null);
  assert.deepEqual(loadTokens(), a);
});

test("a write refused after an account switch is never replayed as the next user", async () => {
  login("alice");
  const response = pendingResponse();
  const sent: (string | null)[] = [];
  globalThis.fetch = (_, init) => {
    sent.push(new Headers(init?.headers).get("authorization"));
    return response.promise;
  };
  const pending = authedFetch("/api/test", { method: "POST" });
  login("bob");
  response.resolve(new Response(null, { status: 401 }));
  assert.equal((await pending).status, 401);
  assert.deepEqual(sent, ["Bearer alice"]);
});

test("a removed OIDC provider never falls back to another provider", async () => {
  const requests: string[] = [];
  globalThis.fetch = async (url) => {
    requests.push(String(url));
    return Response.json({ providers: [{ kind: "oidc", id: "other", issuer_url: "https://idp.example",
      client_id: "other-client", redirect_uri: "https://console.example/callback" }] });
  };
  await assert.rejects(refreshTokens("test-refresh", "removed"));
  assert.equal(requests.length, 1);
  assert.ok(requests[0].includes("/api/auth/config"));
});


test("display ownership uses the server's issuer-qualified ID", () => {
  const idToken = (iss: string) => "." + Buffer.from(JSON.stringify({ iss, sub: "test-한글#1" })).toString("base64url") + ".";
  assert.equal(userFromIdToken(idToken("https://issuer/"))?.sub, "p1-afdb8582b4197b78f172c446508513f1319f9dfc9cda055ba8c74c488892ccd5");
  assert.notEqual(userFromIdToken(idToken("https://other"))?.sub, userFromIdToken(idToken("https://issuer"))?.sub);
});

test("only a confirmed Cognito rejection ends the login", async () => {
  const original = login("cognito-user");
  for (const response of [
    new Response("Forbidden", { status: 403 }),
    new Response(null, { status: 429 }),
    new Response(null, { status: 401 }),
    Response.json({ success: true }),
  ]) {
    globalThis.fetch = async () => response;
    assert.equal(await refreshSession(), null);
    assert.deepEqual(loadTokens(), original);
  }
  globalThis.fetch = async () => Response.json({ success: false, error: "세션이 만료되었습니다." });
  assert.equal(await refreshSession(), null);
  assert.equal(loadTokens(), null);
});

test("OIDC keeps its credential on an edge block, rate limit, or malformed token response", async () => {
  const original = saveTokens({ ...login("oidc-user"), providerId: "other" });
  const issuer = "https://idp.example";
  let refusal = new Response("Forbidden", { status: 403 });
  globalThis.fetch = async (url) => {
    if (String(url).includes("/auth/config")) return Response.json({ providers: [
      { kind: "oidc", id: "other", client_id: "client", redirect_uri: "https://console.example/callback", issuer_url: issuer },
    ] });
    if (String(url).includes(".well-known")) return Response.json({ issuer, token_endpoint: issuer + "/token" });
    return refusal;
  };
  for (const response of [refusal, new Response(null, { status: 429 }), Response.json({})]) {
    refusal = response;
    assert.equal(await refreshSession(), null);
    assert.deepEqual(loadTokens(), original);
  }
  refusal = Response.json({ error: "invalid_grant" }, { status: 400 });
  assert.equal(await refreshSession(), null);
  assert.equal(loadTokens(), null);
});
