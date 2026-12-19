/**
 * Which hyperlinks from a previewed document may be followed.
 *
 * A .docx is drawn into the platform's own DOM, and its hyperlinks come from
 * the file, which an agent wrote and anything the agent read may have steered.
 * Only web and mail links are kept; a `javascript:` link there would run with
 * the session.
 *
 * Plain .mjs so `node --test` can exercise it without a DOM.
 */

const DOCUMENT_LINK_SCHEMES = new Set(["http:", "https:", "mailto:"]);

/**
 * A hyperlink taken from a document, if it is one a preview may follow.
 *
 * Absolute web and mail links only. Parsed rather than matched on a prefix: the
 * URL parser is what the browser uses, and it ignores the leading spaces, tabs
 * and newlines that get `java\nscript:` past a string test. A relative link has
 * no meaning here (it would resolve against the platform's own address), and
 * neither does a bookmark inside the document.
 *
 * @param {unknown} href
 * @returns {string | null} the normalised URL, or null to drop the link
 */
export function safeDocumentHref(href) {
  if (typeof href !== "string" || !href.trim()) return null;
  let url;
  try {
    url = new URL(href);
  } catch {
    return null;
  }
  return DOCUMENT_LINK_SCHEMES.has(url.protocol) ? url.href : null;
}
