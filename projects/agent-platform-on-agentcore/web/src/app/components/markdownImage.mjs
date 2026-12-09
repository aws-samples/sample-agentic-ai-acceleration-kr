/**
 * Decides whether a markdown image may load without the user's say-so.
 *
 * Model output is untrusted. An `<img>` to a foreign origin is a request the browser
 * makes on the model's behalf, and a URL that carries data in its query string is how
 * a prompt-injected model would leak what it has read. Relative, same-origin,
 * `data:image/*` and `blob:` sources are the platform's own content and load as before.
 *
 * Plain .mjs so `node --test` can exercise it without a DOM.
 */

// Two bases that differ in origin. A URL that keeps the same origin under both is
// relative; an absolute or protocol-relative URL keeps its own origin instead.
const PROBE_A = "https://probe-a.invalid";
const PROBE_B = "https://probe-b.invalid";

function originOf(value, base) {
  try {
    return new URL(value, base).origin;
  } catch {
    return null;
  }
}

/**
 * @param {unknown} src image URL from the markdown
 * @param {string | null} origin the page origin, or null before it is known (SSR)
 * @returns {boolean} true when the image may be rendered directly
 */
export function isTrustedImageSrc(src, origin = null) {
  if (typeof src !== "string") return false;
  const value = src.trim();
  if (!value) return false;
  if (/^data:image\//i.test(value) || /^blob:/i.test(value)) return true;
  if (originOf(value, PROBE_A) === PROBE_A && originOf(value, PROBE_B) === PROBE_B) {
    return true;
  }
  return origin !== null && originOf(value, origin) === origin;
}

/**
 * The host an external image would load from, for the click-to-load label.
 * Empty when the URL does not parse.
 */
export function imageHost(src) {
  if (typeof src !== "string") return "";
  try {
    const url = new URL(src.trim(), PROBE_A);
    return url.origin === PROBE_A ? "" : url.host;
  } catch {
    return "";
  }
}
