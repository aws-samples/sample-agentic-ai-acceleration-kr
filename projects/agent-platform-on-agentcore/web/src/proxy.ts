import { NextResponse } from "next/server";

import { pageCsp } from "@/lib/pageCsp.mjs";

/**
 * Sets the page Content-Security-Policy per request (see lib/pageCsp.mjs).
 *
 * Here and not in next.config.ts `headers()`: that list is fixed at build time,
 * and `frame-src` names the MCP Apps sandbox origin, which the task only learns
 * at run time (SANDBOX_ORIGIN, the same value /client-config hands the browser).
 */
export function proxy() {
  const response = NextResponse.next();
  response.headers.set(
    "Content-Security-Policy",
    pageCsp(process.env.SANDBOX_ORIGIN, process.env.NODE_ENV === "development"),
  );
  return response;
}

export const config = {
  // Pages only. The backend proxy routes (/api, /threads) stream and carry no
  // document; /sandbox and /sandbox-proxy.js are the MCP Apps sandbox, framed
  // from another origin on purpose with a policy of their own; the rest is
  // static.
  matcher: [
    "/((?!api(?:/|$)|threads(?:/|$)|client-config$|sandbox(?:/|$)|sandbox-proxy\\.js$|_next/|favicon\\.ico$).*)",
  ],
};
