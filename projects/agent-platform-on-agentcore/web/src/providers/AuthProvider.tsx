"use client";

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { ApiClient } from "@/lib/api-client";
import {
  type AuthTokens,
  type AuthUser,
  type Role,
  COGNITO_PROVIDER_ID,
  apiToken,
  clearTokens,
  expiresAtFrom,
  isOidcSession,
  loadTokens,
  onSessionChange,
  refreshSession,
  revokeCognitoSession,
  saveTokens,
  sameCredential,
  userFromIdToken,
} from "@/lib/auth";

interface AuthContextValue {
  /** Current user, or null when not logged in. */
  user: AuthUser | null;
  /** True until the initial token load finishes (avoids login-flash). */
  initializing: boolean;
  role: Role | null;
  /** Cognito password login. */
  login: (
    username: string,
    password: string,
    session?: string
  ) => Promise<{ ok: boolean; error?: string; challenge?: { username: string; session: string } }>;
  /** Start an OIDC (Entra ID) login: redirects the browser to the provider. */
  loginWithProvider: (providerId: string, returnTo?: string) => Promise<void>;
  /** Adopt tokens from /auth/callback and resolve the profile from the server. */
  establishSession: (tokens: AuthTokens) => Promise<void>;
  /** Ends the session. Resolves once the server has been told (or timed out). */
  logout: () => Promise<void>;
}

const AuthContext = createContext<AuthContextValue | null>(null);

// Local-development auth bypass, the frontend half of the server's
// AUTH_ENFORCED=false: the server lets requests through as a local admin, so the
// UI skips the login screen and renders with a synthetic admin session instead
// of demanding Cognito credentials it has no pool to check. NEXT_PUBLIC_* is
// inlined at build time, so a production image built without it cannot be
// flipped at runtime — never set it for a deployed build.
const AUTH_DISABLED = process.env.NEXT_PUBLIC_AUTH_DISABLED === "true";
const LOCAL_DEV_USER: AuthUser = {
  username: "local",
  email: "local@dev",
  role: "admin",
  groups: ["admin"],
  teams: [],
};

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error("useAuth must be used within an AuthProvider");
  return ctx;
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const [tokens, setTokens] = useState<AuthTokens | null>(null);
  const [user, setUser] = useState<AuthUser | null>(
    AUTH_DISABLED ? LOCAL_DEV_USER : null
  );
  const [initializing, setInitializing] = useState(!AUTH_DISABLED);
  const refreshTimer = useRef<ReturnType<typeof setTimeout> | null>(null);

  const client = useMemo(() => new ApiClient(), []);

  /**
   * Turn stored tokens into the rendered user.
   *
   * Cognito: the id_token is authoritative (admin group is always `admin`), so
   * parse it locally. OIDC: the deployment names its admin group server-side,
   * so ask /api/auth/session — parsing the id_token here would demote every
   * Entra admin on refresh. If that call fails the token parse is the fallback;
   * it can only under-report the role, and the server enforces the real one.
   */
  const adoptSession = useCallback(async (next: AuthTokens) => {
    if (!sameCredential(next, loadTokens())) return false;
    setTokens(next);
    if (!isOidcSession(next)) {
      setUser(userFromIdToken(next.idToken, next.providerId ?? COGNITO_PROVIDER_ID));
      return true;
    }
    const fallback = userFromIdToken(next.idToken, next.providerId);
    setUser(previous => previous && previous.provider === next.providerId && previous.sub === fallback?.sub ? previous : null);
    try {
      const apiBase = process.env.NEXT_PUBLIC_API_URL ?? "";
      const res = await fetch(`${apiBase}/api/auth/session`, {
        method: "POST",
        headers: { Authorization: `Bearer ${apiToken(next)}` },
      });
      if (res.status === 401 || res.status === 403) {
        if (sameCredential(next, loadTokens())) {
          clearTokens();
          setUser(null);
          setTokens(null);
        }
        return false;
      }
      if (res.ok) {
        const profile = (await res.json()) as {
          sub: string;
          username?: string;
          email?: string;
          name?: string;
          role: Role;
          groups: string[];
          teams?: string[];
          provider?: string;
        };
        if (!sameCredential(next, loadTokens())) return false;
        setUser({
          sub: profile.sub,
          username: profile.email || profile.username || profile.sub,
          email: profile.email || undefined,
          name: profile.name || undefined,
          role: profile.role,
          groups: profile.groups,
          teams: profile.teams ?? [],
          provider: profile.provider,
        });
        return true;
      }
    } catch {
      // A temporary outage can still display the unprivileged token profile.
    }
    if (!sameCredential(next, loadTokens())) return false;
    setUser(fallback);
    return true;
  }, []);

  const establishSession = useCallback(async (next: AuthTokens) => {
    if (!await adoptSession(saveTokens(next))) throw new Error("로그인 세션을 확인할 수 없습니다.");
  }, [adoptSession]);

  const logout = useCallback(async () => {
    // A Cognito session also lives on the server: revoke its refresh token there
    // after clearing the browser. A later login must survive a slow revoke.
    const current = loadTokens();
    clearTokens();
    setTokens(null);
    setUser(null);
    if (refreshTimer.current) {
      clearTimeout(refreshTimer.current);
      refreshTimer.current = null;
    }
    if (current?.refreshToken && !isOidcSession(current)) {
      await revokeCognitoSession(current.refreshToken);
    }
  }, []);

  const login = useCallback(
    async (username: string, password: string, session?: string) => {
      try {
        const res = await client.login({ username, password, session });
        if (res.new_password_required) return { ok: false, challenge: res.new_password_required };
        if (!res.success || !res.id_token || !res.access_token) {
          return { ok: false, error: res.error || "로그인에 실패했습니다." };
        }
        await establishSession({
          accessToken: res.access_token,
          idToken: res.id_token,
          refreshToken: res.refresh_token || "",
          expiresAt: expiresAtFrom(res.expires_in),
          providerId: COGNITO_PROVIDER_ID,
        });
        return { ok: true };
      } catch (err) {
        return {
          ok: false,
          error: err instanceof Error ? err.message : "로그인에 실패했습니다.",
        };
      }
    },
    [client, establishSession]
  );

  const loginWithProvider = useCallback(async (providerId: string, returnTo = "/") => {
    const { beginLogin } = await import("@/lib/oidc");
    await beginLogin(providerId, returnTo);
  }, []);

  // Restore storage once, then follow refreshes and changes from other tabs.
  useEffect(() => {
    if (AUTH_DISABLED) return;
    let active = true;
    const adoptStored = async (next: AuthTokens | null) => {
      if (next && next.expiresAt <= Date.now()) {
        // The timer below refreshes this credential before restoring the app.
        setUser(null);
        setTokens(next);
        setInitializing(true);
        return;
      }
      if (next) await adoptSession(next);
      else {
        setTokens(null);
        setUser(null);
      }
      if (active) setInitializing(false);
    };
    const unsubscribe = onSessionChange((next) => { void adoptStored(next); });
    void adoptStored(loadTokens());
    return () => {
      active = false;
      unsubscribe();
    };
  }, [adoptSession]);

  useEffect(() => {
    if (!tokens || AUTH_DISABLED) return;
    let active = true;
    const renew = async () => {
      if (!sameCredential(tokens, loadTokens())) return;
      const next = await refreshSession(tokens);
      if (active && !next && sameCredential(tokens, loadTokens())) {
        // The IdP was unavailable. A rejected credential has already been cleared.
        refreshTimer.current = setTimeout(renew, 30_000);
      }
    };
    const delay = Math.max(0, tokens.expiresAt - Date.now() - 60_000);
    refreshTimer.current = setTimeout(renew, delay);
    return () => {
      active = false;
      if (refreshTimer.current) clearTimeout(refreshTimer.current);
    };
  }, [tokens]);

  const value: AuthContextValue = {
    user,
    initializing,
    role: user?.role ?? null,
    login,
    loginWithProvider,
    establishSession,
    logout,
  };

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}
