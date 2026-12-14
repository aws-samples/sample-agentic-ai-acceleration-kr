/**
 * The Content-Security-Policy of a platform page.
 *
 * Two directives, and deliberately no more (a full policy would have to account
 * for Next's inline scripts):
 *
 * - `frame-ancestors 'self'`: other sites may not frame the platform.
 * - `frame-src`: where a frame *inside* a platform page may go. The platform
 *   embeds exactly two things: artifacts, as `srcdoc` documents, which need no
 *   entry here, and MCP apps, from the sandbox origin. Without this an artifact
 *   could send out what the model had read by navigating its own frame (a
 *   link, a `meta refresh`, `location = …`), which the artifact's own policy
 *   (app/components/artifactFrame.mjs) cannot forbid: a document's policy does
 *   not govern where its frame goes next, its parent's does.
 *
 * The sandbox origin is only known at run time (the ALB's address), which is
 * why this is built per request in src/proxy.ts and not in next.config.ts.
 *
 * Plain .mjs so `node --test` can exercise it.
 */

// What `McpAppView` falls back to on a developer machine with no SANDBOX_ORIGIN.
const LOCAL_SANDBOX_ORIGIN = "http://localhost:3001";

/**
 * `value` if it is exactly an http(s) origin, else null. It goes into a
 * response header, so anything that is not scheme://host[:port] is dropped
 * rather than cleaned.
 *
 * @param {unknown} value
 * @returns {string | null}
 */
export function originOrNull(value) {
  if (typeof value !== "string") return null;
  const text = value.trim().replace(/\/$/, "");
  // The CSP source must name a literal host. URL accepts wildcard and
  // punctuation in DNS names, which carry a different meaning in a CSP header.
  if (!/^https?:\/\/(?:[a-z0-9.-]+|\[[a-f0-9:]+\])(?::[0-9]+)?$/i.test(text)) return null;
  let url;
  try {
    url = new URL(text);
  } catch {
    return null;
  }
  if (url.protocol !== "https:" && url.protocol !== "http:") return null;
  return url.origin;
}

/**
 * @param {unknown} sandboxOrigin the SANDBOX_ORIGIN environment value
 * @param {boolean} development whether this is `next dev`
 * @returns {string}
 */
export function pageCsp(sandboxOrigin, development = false) {
  const sandbox = originOrNull(sandboxOrigin) ?? (development ? LOCAL_SANDBOX_ORIGIN : null);
  return `frame-ancestors 'self'; frame-src ${sandbox ?? "'none'"}`;
}
