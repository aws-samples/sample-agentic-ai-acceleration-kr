import { proxyToBackend } from "@/lib/backend-proxy";

// nodejs: BACKEND_ORIGIN is read at runtime (edge inlines env at build).
// force-dynamic: never cache — every call proxies live, and stream responses
// must not be statically optimized.
export const runtime = "nodejs";
export const dynamic = "force-dynamic";

// Optional catch-all so both `/threads` (list) and `/threads/<id>/runs/stream`
// (SSE) resolve here.
export const GET = proxyToBackend;
export const POST = proxyToBackend;
export const PUT = proxyToBackend;
export const PATCH = proxyToBackend;
export const DELETE = proxyToBackend;
export const HEAD = proxyToBackend;
export const OPTIONS = proxyToBackend;
