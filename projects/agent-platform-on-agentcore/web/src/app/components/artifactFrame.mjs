/**
 * What an agent-authored HTML or SVG artifact may load.
 *
 * An artifact is model output, and a model can be steered by anything it read: a
 * web page, a tool result, an uploaded file. The sandboxed iframe keeps the
 * document off the platform's origin but says nothing about the network, so an
 * `<img>` or a `fetch` to any host was a request the browser made on the model's
 * behalf the moment the artifact opened (and a new artifact opens by itself),
 * with whatever the model put in the URL.
 *
 * So the frame carries a policy. The artifact's own inline script and style run,
 * and it may load code, styles and fonts from the library CDNs below, because
 * that is how a model reaches for a chart library. Nothing else leaves: no image,
 * media, fetch, socket or form to another host. A request to one of these CDNs
 * can carry data in its path, but its logs are not the attacker's to read.
 *
 * There is no "load anyway" control on purpose: pressing it would reopen exactly
 * the path this closes, at the moment a person most wants to see the chart.
 *
 * The frame can still be *navigated* by its own script; the page's `frame-src`
 * (src/proxy.ts) is what stops that.
 *
 * Plain .mjs so `node --test` can exercise it without a DOM.
 */

// Public library CDNs: they serve published packages and keep their own logs.
const LIBRARY_HOSTS = [
  "https://cdn.jsdelivr.net",
  "https://cdnjs.cloudflare.com",
  "https://unpkg.com",
  "https://cdn.tailwindcss.com",
  "https://cdn.plot.ly",
  "https://d3js.org",
];
const FONT_STYLE_HOSTS = ["https://fonts.googleapis.com"];
const FONT_FILE_HOSTS = ["https://fonts.gstatic.com"];

const FRAME_CSP = [
  "default-src 'none'",
  `script-src 'unsafe-inline' ${LIBRARY_HOSTS.join(" ")}`,
  `style-src 'unsafe-inline' ${[...LIBRARY_HOSTS, ...FONT_STYLE_HOSTS].join(" ")}`,
  `font-src data: ${[...LIBRARY_HOSTS, ...FONT_FILE_HOSTS].join(" ")}`,
  "img-src data: blob:",
  "media-src data: blob:",
  "worker-src 'none'",
  "form-action 'none'",
  "base-uri 'none'",
].join("; ");

/** @returns {string} the Content-Security-Policy for an artifact frame */
export function frameCsp() {
  return FRAME_CSP;
}

const DOCTYPE = /^\s*<!doctype[^>]*>/i;

/**
 * The artifact's markup with the frame policy as its first element.
 *
 * A `<meta>` policy governs what the parser meets after it, so it has to come
 * before anything the document could load. It goes after a leading doctype and
 * not before it: an element ahead of the doctype puts the page in quirks mode.
 *
 * @param {unknown} content HTML as the agent wrote it
 * @returns {string}
 */
export function withFrameCsp(content) {
  const markup = typeof content === "string" ? content : "";
  const meta = `<meta http-equiv="Content-Security-Policy" content="${FRAME_CSP}">`;
  const doctype = DOCTYPE.exec(markup);
  if (!doctype) return meta + markup;
  return doctype[0] + meta + markup.slice(doctype[0].length);
}
