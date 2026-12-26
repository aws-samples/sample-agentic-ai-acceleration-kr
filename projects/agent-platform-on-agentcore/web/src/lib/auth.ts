/**
 * Client-side auth helpers: token storage, JWT parsing, and role resolution.
 *
 * Two logins produce the same AuthTokens shape:
 *
 * - **Cognito** (password form → backend /api/auth/login). The id_token's
 *   `cognito:groups` claim determines the role shown in the UI; the *access*
 *   token authorises API calls and is verified on the backend (core/auth.py).
 * - **OIDC** (Microsoft Entra ID, Authorization Code + PKCE in the browser,
 *   lib/oidc.ts). There the *id_token* is the API bearer — it carries the
 *   groups and the client-id audience the server checks — and the role is
 *   whatever the server's admin rules say, so it is fetched from
 *   /api/auth/session rather than parsed here.
 *
 * `providerId` records which one a session came from; it decides which token
 * goes in the Authorization header and which refresh path to use. Here we only
 * read payloads for display and routing — the role check in the UI is a
 * convenience, not a control.
 */

import { randomId } from "@/lib/utils";
import { sha256Bytes } from "@/lib/oidcCore.mjs";

export type Role = "admin" | "user";

/** The provider id the server uses for the Cognito password login. */
export const COGNITO_PROVIDER_ID = "cognito";

export interface AuthTokens {
  /** Browser login identifier, retained across token rotation. */
  sessionId?: string;
  accessToken: string;
  idToken: string;
  refreshToken: string;
  /** Absolute epoch ms when the access token expires. */
  expiresAt: number;
  /** "cognito" or an OIDC provider id ("entra"). Missing = legacy Cognito session. */
  providerId?: string;
}

export interface AuthUser {
  sub?: string;
  username: string;
  email?: string;
  name?: string;
  role: Role;
  groups: string[];
  /** Team names from `team:` groups (see server/core/auth.py TEAM_GROUP_PREFIX). */
  teams: string[];
  /** Which login produced this session. */
  provider?: string;
}

/** Same prefix as server/core/auth.py TEAM_GROUP_PREFIX. */
export const TEAM_GROUP_PREFIX = "team:";

/** The team names a group list encodes: `team:finance` -> `finance`. */
export function teamsOf(groups: string[]): string[] {
  const out: string[] = [];
  for (const g of groups) {
    if (typeof g === "string" && g.startsWith(TEAM_GROUP_PREFIX)) {
      const name = g.slice(TEAM_GROUP_PREFIX.length);
      if (name && !out.includes(name)) out.push(name);
    }
  }
  return out;
}

/** True for a session that signed in through an OIDC provider, not Cognito. */
export function isOidcSession(tokens: AuthTokens | null): boolean {
  return !!tokens?.providerId && tokens.providerId !== COGNITO_PROVIDER_ID;
}

/** The token the API expects as bearer for this session. */
export function apiToken(tokens: AuthTokens | null): string {
  if (!tokens) return "";
  return isOidcSession(tokens) ? tokens.idToken : tokens.accessToken;
}

const STORAGE_KEY = "deep-agent-auth";

/** Decode a JWT payload (no signature check). Returns null on malformed input. */
export function decodeJwtPayload(token: string): Record<string, any> | null {
  try {
    const payload = token.split(".")[1];
    if (!payload) return null;
    const base64 = payload.replace(/-/g, "+").replace(/_/g, "/");
    const json = decodeURIComponent(
      atob(base64)
        .split("")
        .map((c) => "%" + ("00" + c.charCodeAt(0).toString(16)).slice(-2))
        .join("")
    );
    return JSON.parse(json);
  } catch {
    return null;
  }
}

/**
 * Resolve the app user (role, email) from an id_token.
 *
 * Authoritative for Cognito, whose admin group is always `admin`. For an OIDC
 * session this is only the fallback when /api/auth/session is unreachable: the
 * deployment names its own admin group there, so the role here may be wrong
 * (it can only ever under-report; the server enforces the real one).
 */
export function userFromIdToken(idToken: string, providerId?: string): AuthUser | null {
  const claims = decodeJwtPayload(idToken);
  if (!claims) return null;

  const groups: string[] = Array.isArray(claims["cognito:groups"])
    ? claims["cognito:groups"]
    : Array.isArray(claims["groups"])
      ? claims["groups"]
      : [];
  const cognito = !providerId || providerId === COGNITO_PROVIDER_ID;
  const role: Role = cognito && groups.includes("admin") ? "admin" : "user";
  const email = claims["email"] || claims["preferred_username"];

  // Matches server/core/identity.py for owner labels, self checks and the
  // session's UI cache. The API authorizes requests with the verified bearer.
  const { iss, sub } = claims;
  if (typeof iss !== "string" || !iss || typeof sub !== "string" || !sub) return null;
  const pair = JSON.stringify([iss.replace(/\/+$/, ""), sub]);
  const digest = sha256Bytes(new TextEncoder().encode(pair));
  const principal = "p1-" + Array.from(digest, byte => byte.toString(16).padStart(2, "0")).join("");
  return {
    sub: principal,
    username:
      claims["cognito:username"] || claims["username"] || claims["preferred_username"] || claims["sub"] || "",
    email: typeof email === "string" && email.includes("@") ? email : undefined,
    name: typeof claims["name"] === "string" ? claims["name"] : undefined,
    role,
    groups,
    teams: teamsOf(groups),
    provider: providerId ?? COGNITO_PROVIDER_ID,
  };
}

export function loadTokens(): AuthTokens | null {
  if (typeof window === "undefined") return null;
  const raw = localStorage.getItem(STORAGE_KEY);
  if (!raw) return null;
  try {
    const stored = JSON.parse(raw) as AuthTokens;
    if (!stored || typeof stored.idToken !== "string") return null;
    return stored.sessionId ? stored : saveTokens(stored);
  } catch {
    return null;
  }
}

export function saveTokens(tokens: AuthTokens): AuthTokens {
  const next = tokens.sessionId ? tokens : { ...tokens, sessionId: randomId() };
  if (typeof window !== "undefined") localStorage.setItem(STORAGE_KEY, JSON.stringify(next));
  return next;
}

export function clearTokens(): void {
  if (typeof window === "undefined") return;
  localStorage.removeItem(STORAGE_KEY);
}

/** Build an expiresAt (epoch ms) from a Cognito expires_in (seconds). */
export function expiresAtFrom(expiresInSeconds?: number): number {
  const seconds = expiresInSeconds && expiresInSeconds > 0 ? expiresInSeconds : 3600;
  return Date.now() + seconds * 1000;
}

/** True when the token is expired or within `skewMs` of expiring. */
export function isExpiring(tokens: AuthTokens, skewMs = 60_000): boolean {
  return Date.now() >= tokens.expiresAt - skewMs;
}

/**
 * Authorization header for API calls, or {} when there is no session.
 *
 * Cognito: the access token, not the id_token — Cognito puts cognito:groups on
 * both, but the access token is the API authorisation token. OIDC: the
 * id_token, which is the one carrying groups and the audience the server checks.
 */
export function authHeaders(tokens = loadTokens()): Record<string, string> {
  const token = apiToken(tokens);
  if (!token) return {};
  return { Authorization: `Bearer ${token}` };
}

/**
 * End a Cognito session on the server by revoking its refresh token.
 *
 * Best effort: any failure is swallowed, and the caller clears the local tokens
 * either way. The wait is capped so a slow server cannot hold up the logout.
 */
export async function revokeCognitoSession(refreshToken: string, timeoutMs = 3000): Promise<void> {
  const apiBase = process.env.NEXT_PUBLIC_API_URL ?? "";
  const request = fetch(`${apiBase}/api/auth/logout`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ refresh_token: refreshToken }),
    // Lets the request finish if the page unloads right after the click.
    keepalive: true,
  }).then(
    () => undefined,
    () => undefined,
  );
  let timer: ReturnType<typeof setTimeout> | undefined;
  const timeout = new Promise<void>((resolve) => {
    timer = setTimeout(resolve, timeoutMs);
  });
  await Promise.race([request, timeout]);
  clearTimeout(timer);
}

/**
 * Notified whenever the stored session changes underneath React — either
 * refreshed by `refreshSession` or cleared because the refresh failed. The
 * AuthProvider subscribes so a session that dies mid-request still lands on the
 * login screen instead of leaving the UI on a dead-token error.
 */
type SessionListener = (tokens: AuthTokens | null) => void;
const sessionListeners = new Set<SessionListener>();

export function onSessionChange(listener: SessionListener): () => void {
  sessionListeners.add(listener);
  const onStorage = (event: StorageEvent) => {
    if (event.storageArea === localStorage && (event.key === STORAGE_KEY || event.key === null)) {
      listener(loadTokens());
    }
  };
  window.addEventListener("storage", onStorage);
  return () => {
    window.removeEventListener("storage", onStorage);
    sessionListeners.delete(listener);
  };
}

function emitSessionChange(tokens: AuthTokens | null): void {
  for (const listener of sessionListeners) listener(tokens);
}

/**
 * In-flight refresh, shared by every caller.
 *
 * A 401 rarely arrives alone: the thread list, the artifact panel and the
 * registry all revalidate together, so each would otherwise spend the refresh
 * token on its own call. Cognito hands out a new access token per call but the
 * responses race, and the losers write a stale token back to storage. Holding
 * one promise means the first 401 refreshes and the rest await that result.
 */
let inFlightRefresh: { tokens: AuthTokens; promise: Promise<AuthTokens | null> } | null = null;

export function sameCredential(a: AuthTokens | null, b: AuthTokens | null): boolean {
  return !!a && !!b && a.sessionId === b.sessionId && a.refreshToken === b.refreshToken &&
    a.accessToken === b.accessToken && a.idToken === b.idToken;
}

async function exchangeRefreshToken(current: AuthTokens): Promise<AuthTokens | null> {
  if (!current.refreshToken) return null;
  if (isOidcSession(current)) {
    const { refreshTokens } = await import("@/lib/oidc");
    return refreshTokens(current.refreshToken, current.providerId!);
  }
  const apiBase = process.env.NEXT_PUBLIC_API_URL ?? "";
  const response = await fetch(`${apiBase}/api/auth/refresh`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ refresh_token: current.refreshToken }),
  });
  if (!response.ok) throw new Error(`refresh failed: ${response.status}`);
  const data = await response.json();
  // Only the refresh handler's explicit rejection ends this login. An edge
  // block or an incomplete token response leaves the credential available.
  if (data.success === false) return null;
  if (data.success !== true || !data.access_token || !data.id_token) {
    throw new Error("Incomplete refresh response");
  }
  return {
    ...current,
    accessToken: data.access_token,
    refreshToken: data.refresh_token || current.refreshToken,
    idToken: data.id_token,
    expiresAt: expiresAtFrom(data.expires_in),
  };
}

async function refreshCurrent(current: AuthTokens): Promise<AuthTokens | null> {
  const initial = loadTokens();
  if (!initial || initial.sessionId !== current.sessionId) return null;
  if (!sameCredential(initial, current)) return initial;
  let next: AuthTokens | null;
  try {
    next = await exchangeRefreshToken(current);
  } catch {
    // A transient outage leaves the session available for a later attempt.
    return null;
  }
  const stored = loadTokens();
  if (!stored || current.sessionId !== stored.sessionId) return null;
  if (!sameCredential(stored, current)) return stored;
  if (!next?.idToken) {
    clearTokens();
    emitSessionChange(null);
    return null;
  }
  const saved = saveTokens({ ...next, sessionId: current.sessionId });
  emitSessionChange(saved);
  return saved;
}

/** Join a refresh only for the credential that started this request. */
export async function refreshSession(current = loadTokens()): Promise<AuthTokens | null> {
  const stored = loadTokens();
  if (!current || !stored || current.sessionId !== stored.sessionId) return null;
  if (!sameCredential(stored, current)) return stored;
  if (inFlightRefresh && sameCredential(inFlightRefresh.tokens, current)) return inFlightRefresh.promise;
  // A rotating refresh token is single-use across tabs as well as within one.
  const promise = typeof navigator !== "undefined" && navigator.locks
    ? navigator.locks.request(`agent-platform-refresh-${current.sessionId}`, () => refreshCurrent(current))
    : refreshCurrent(current);
  const flight = { tokens: current, promise };
  inFlightRefresh = flight;
  try {
    return await flight.promise;
  } finally {
    if (inFlightRefresh === flight) inFlightRefresh = null;
  }
}
