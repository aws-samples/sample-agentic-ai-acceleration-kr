/**
 * Pure rules for the hosted apps page: labels, polling, name and file checks,
 * and the https-only link rule. No React, no fetch — what the tests pin.
 */

/** Server's POLL cadence while an app is provisioning. */
export const POLL_INTERVAL_MS = 3000;

const STEP_LABELS = {
  queued: "대기 중",
  close: "주소 내리는 중",
  "deploy:preview": "미리보기 배포 중",
  "verify:preview": "미리보기 확인 중",
  "deploy:production": "공개본 배포 중",
  "verify:production": "공개본 확인 중",
  reconcile: "대조 중",
};

/** The step the server is at, in words. Unknown steps read as plain progress. */
export function stepLabel(step) {
  return STEP_LABELS[step] || "처리 중";
}

const STATUS = {
  provisioning: ["처리 중", "warning"],
  live: ["사용 가능", "success"],
  error: ["오류", "destructive"],
  suspended: ["중지됨", "secondary"],
  deleting: ["삭제 중", "warning"],
};

/** Label and badge tone for a status. */
export function statusInfo(status) {
  const [label, tone] = STATUS[status] || [status || "알 수 없음", "secondary"];
  return { label, tone };
}

/** Who an audience setting lets in, as a short label. */
export function audienceLabel(visibility, team) {
  if (visibility === "team") return team || "팀";
  if (visibility === "org") return "조직 전체";
  return "본인";
}

/** The badge for who can open the production copy. */
export function visibilityLabel(app) {
  return audienceLabel(app.visibility, app.team);
}

/** The listing polls only while some app is still being provisioned. */
export function shouldPoll(apps) {
  return (apps || []).some((app) => app.status === "provisioning");
}

/**
 * An org-wide publish waits for an admin unless the caller is an admin acting on
 * someone else's app. Matches the server's rule; the response is still what
 * decides what happened.
 */
export function orgNeedsApproval({ isAdmin, isOwner }) {
  return !isAdmin || isOwner;
}

/** A team publish needs a team the caller may publish to. */
export function canPublish({ visibility, team, teams }) {
  if (visibility === "team") return Boolean(team) && (teams || []).includes(team);
  return true;
}

// Mirrors app_id_problem() and RESERVED_WORDS in server/models/hosted_app.py.
// Keep in step with the server; the server's 400 remains the authority.
const APP_ID_RE = /^[a-z][a-z0-9-]{1,26}[a-z0-9]$/;
const RESERVED_WORDS = [
  "login", "signin", "logon", "sso", "auth", "oauth", "password",
  "passwd", "account", "verify", "secure", "security", "admin", "support",
  "helpdesk", "billing", "payment", "aws", "amazon", "cognito", "microsoft",
  "entra", "okta", "google", "validate",
];

/** Why a name cannot be used, in Korean, or null when it can. */
export function appIdProblem(appId) {
  if (!appId) return "이름을 입력하세요.";
  if (!APP_ID_RE.test(appId)) {
    return "영문 소문자로 시작하고 소문자·숫자·하이픈 3~28자여야 합니다.";
  }
  if (appId.includes("--")) return "하이픈을 연속으로 쓸 수 없습니다.";
  const tokens = appId.split("-");
  for (const word of RESERVED_WORDS) {
    if (tokens.includes(word) || word === appId.replace(/-/g, "")) {
      return `'${word}'는 로그인·관리 화면으로 오인될 수 있어 쓸 수 없습니다.`;
    }
  }
  return null;
}

/** Shown under the name field: the name becomes part of the public address. */
export function addressHint(appId) {
  return appId
    ? `공개 주소에 '${appId}'가 들어갑니다.`
    : "이름은 공개 주소의 일부가 됩니다.";
}

/** The file types the server takes. Mirrors the accept list and the server's check. */
export const BUNDLE_ACCEPT = ".zip,.html,.htm";
const BUNDLE_EXT_RE = /\.(zip|html|htm)$/i;

/** Client-side refusal before the upload, or null. The server validates again. */
export function fileProblem(file, maxBytes) {
  if (!BUNDLE_EXT_RE.test(file.name || "")) {
    return "zip 파일 또는 HTML 파일(.html, .htm)만 올릴 수 있습니다.";
  }
  if (file.size > maxBytes) {
    return `파일이 너무 큽니다 (${formatBytes(file.size)}). 최대 ${formatBytes(maxBytes)}까지 올릴 수 있습니다.`;
  }
  return null;
}

/** A validation report with errors, or none yet, blocks submitting. */
export function reportBlocks(report) {
  return !report || !report.ok || (report.errors || []).length > 0;
}

/**
 * Only `https://` addresses become links. Anything else is shown as text, since
 * the address came from the server's record and a bundle author can influence it.
 */
export function httpsUrl(url) {
  if (typeof url !== "string" || !url.startsWith("https://")) return "";
  try {
    return new URL(url).protocol === "https:" ? url : "";
  } catch {
    return "";
  }
}

/** The newest version number, or null when there are none. */
export function latestVersion(versions) {
  const numbers = (versions || []).map((v) => v.n);
  return numbers.length ? Math.max(...numbers) : null;
}

const SEVERITY = { critical: "심각", high: "높음", medium: "보통", low: "낮음" };

export function severityLabel(severity) {
  return SEVERITY[severity] || severity || "";
}

/** One line for the admin's reconcile result. */
export function reconcileLine(summary) {
  return `검사 ${summary.checked}개 · 복구 ${summary.repaired.length} · 실패 ${summary.failed.length} · 고아 ${summary.orphans.length}`;
}

/** Quota as two counts: the caller's own apps, then everyone's. */
export function quotaLine(quota) {
  if (!quota) return "";
  return `내 앱 ${quota.mine}/${quota.per_user} · 전체 ${quota.used}/${quota.limit}`;
}

export function formatBytes(bytes) {
  if (bytes >= 1024 * 1024) return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
  if (bytes >= 1024) return `${Math.round(bytes / 1024)} KB`;
  return `${bytes} B`;
}

/** Local date and time for a server timestamp, or "" when there is none. */
export function formatDateTime(iso) {
  if (!iso) return "";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  return date.toLocaleString("ko-KR", { dateStyle: "short", timeStyle: "short" });
}

const HOST_RE = /^[a-z0-9-]+(\.[a-z0-9-]+)+$/;

const NONCE_RE = /^[A-Za-z0-9_-]{16,64}$/;

/**
 * What /apps/open was asked to open, from its query string: `{ host, path, nonce }`,
 * or null when the host is not a plain host name. `nonce` is what the app's own
 * page left in this browser (empty when the visit did not start there). The server decides whether it is
 * an app and whether the caller may open it; this only refuses nonsense early.
 */
export function openTarget(search) {
  const params = new URLSearchParams(search || "");
  const host = (params.get("host") || "").trim().toLowerCase();
  if (!HOST_RE.test(host)) return null;
  const path = params.get("path") || "/";
  const nonce = params.get("n") || "";
  return {
    host,
    path: path.startsWith("/") && !path.startsWith("//") ? path : "/",
    nonce: NONCE_RE.test(nonce) ? nonce : "",
  };
}

/**
 * The only address the browser is sent to after the server answers: the gate on
 * the very host that was asked for. Anything else is refused.
 */
export function gateUrl(url, host) {
  return typeof url === "string" && url.startsWith(`https://${host}/__gate/enter?`) ? url : "";
}

/**
 * What stands in for an app's picture until one is taken (or when it failed):
 * the title's first letter on a hue fixed by the app id, so neighbouring cards
 * stay tellable apart and an app keeps its colour across visits and renames.
 * `{ letter, hue }`, hue in degrees.
 */
export function placeholderArt(appId, title) {
  const source = (title || "").trim() || appId || "?";
  const letter = Array.from(source)[0].toUpperCase();
  let hash = 0;
  for (const ch of appId || source) hash = (hash * 31 + ch.codePointAt(0)) >>> 0;
  return { letter, hue: hash % 360 };
}

/** Where a version's source conversation opens, or null when none is recorded. */
export function sourceHref(source) {
  if (!source || !source.thread_id) return null;
  return `/?threadId=${encodeURIComponent(source.thread_id)}`;
}

/** What a version was made from, in one line, or "" for versions with no record. */
export function sourceLine(version) {
  const source = version.source;
  if (source) return `대화의 artifact "${source.title || source.artifact_id}" v${source.artifact_version}`;
  return version.filename || "";
}

/** The file name an HTML artifact is uploaded under: its title, kept readable. */
export function artifactBundleName(title) {
  const base = (title || "").replace(/[\\/\u0000-\u001f]+/g, " ").trim().slice(0, 120);
  return `${base || "artifact"}.html`;
}

/**
 * The app a conversation's page was already published as, among those the
 * caller manages: the one that took a version from it most recently.
 *
 * @template {{ can_manage: boolean, versions?: Array<{ uploaded_at: string, source?: { artifact_id: string } | null }> }} A
 * @param {A[]} apps
 * @param {string} artifactId
 * @returns {A | null}
 */
export function appOfArtifact(apps, artifactId) {
  let found = null;
  let latest = "";
  for (const app of apps) {
    if (!app.can_manage) continue;
    for (const version of app.versions ?? []) {
      if (version.source?.artifact_id === artifactId && version.uploaded_at >= latest) {
        found = app;
        latest = version.uploaded_at;
      }
    }
  }
  return found;
}

/**
 * What the Apps page offers about the app builder.
 *
 * @param {{ configured: boolean, harness_arn: string | null, status: string | null, outdated: boolean } | null} builder
 * @param {boolean} isAdmin
 * @returns {{ chat: boolean, setup: "create" | "update" | null, waiting: boolean }}
 */
export function builderOffer(builder, isAdmin) {
  if (!builder?.configured) return { chat: false, setup: null, waiting: false };
  if (!builder.harness_arn) return { chat: false, setup: isAdmin ? "create" : null, waiting: false };
  const settled = builder.status === "READY" || builder.status === "UPDATE_FAILED";
  return {
    // While it is updated, AgentCore keeps serving the version before.
    chat: settled || builder.status === "UPDATING",
    setup: isAdmin && settled && builder.outdated ? "update" : null,
    waiting: builder.status === "CREATING" || builder.status === "UPDATING",
  };
}
