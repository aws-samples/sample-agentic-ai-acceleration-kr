// This must run without React: an old HTML response can lose the very chunk
// that would hydrate the page. Limit recovery to bootstrap so drafts in a
// running app survive unrelated network or lazy-load failures.
export const BOOTSTRAP_RECOVERY_SCRIPT = `(() => {
  const key = "bap.bootstrapReload";
  function retry(rawUrl) {
    if (!rawUrl || document.readyState === "complete") return;
    const url = new URL(rawUrl, location.href);
    if (url.origin !== location.origin || !url.pathname.startsWith("/_next/static/")) return;
    try {
      const now = Date.now();
      if (now - Number(sessionStorage.getItem(key)) < 60000) return;
      sessionStorage.setItem(key, String(now));
    } catch { return; }
    location.reload();
  }
  function onError(event) {
    const el = event.target;
    if (el.tagName === "SCRIPT") retry(el.src);
    if (el.tagName === "LINK" && el.rel === "stylesheet") retry(el.href);
  }
  addEventListener("error", onError, true);
  addEventListener("load", () => removeEventListener("error", onError, true), { once: true });
  // A parser-discovered script can finish fetching before this inline listener.
  for (const entry of performance.getEntriesByType("resource")) {
    if (entry.initiatorType === "script" && entry.responseStatus >= 400) retry(entry.name);
  }
})();`;
