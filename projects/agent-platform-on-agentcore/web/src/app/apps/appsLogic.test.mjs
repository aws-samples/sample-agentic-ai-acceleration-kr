/**
 * The hosted apps page's rules: what a status reads as, when the list polls,
 * which names and files are refused before upload, and which URLs may be links.
 *
 * Run: node --test src/app/apps/appsLogic.test.mjs
 */
import assert from "node:assert/strict";
import { test } from "node:test";

import {
  addressHint,
  appOfArtifact,
  builderOffer,
  appIdProblem,
  canPublish,
  fileProblem,
  formatBytes,
  httpsUrl,
  latestVersion,
  orgNeedsApproval,
  placeholderArt,
  quotaLine,
  reconcileLine,
  reportBlocks,
  shouldPoll,
  stepLabel,
  statusInfo,
  visibilityLabel,
  openTarget,
  gateUrl,
} from "./appsLogic.mjs";

const MB = 1024 * 1024;

test("a provisioning step reads as plain progress, and unknown steps do not leak identifiers", () => {
  assert.equal(stepLabel("deploy:preview"), "미리보기 배포 중");
  assert.equal(stepLabel("queued"), "대기 중");
  assert.equal(stepLabel("some:new:step"), "처리 중");
  assert.equal(stepLabel(""), "처리 중");
});

test("status has a Korean label and a tone", () => {
  assert.deepEqual(statusInfo("live"), { label: "사용 가능", tone: "success" });
  assert.deepEqual(statusInfo("error"), { label: "오류", tone: "destructive" });
  assert.equal(statusInfo("mystery").label, "mystery");
});

test("visibility names the audience: the owner, the team, or the whole organisation", () => {
  assert.equal(visibilityLabel({ visibility: "private", team: null }), "본인");
  assert.equal(visibilityLabel({ visibility: "team", team: "data" }), "data");
  assert.equal(visibilityLabel({ visibility: "org", team: null }), "조직 전체");
});

test("the listing polls only while some app is provisioning", () => {
  assert.equal(shouldPoll([{ status: "live" }, { status: "provisioning" }]), true);
  assert.equal(shouldPoll([{ status: "live" }, { status: "error" }]), false);
  assert.equal(shouldPoll([]), false);
  assert.equal(shouldPoll(undefined), false);
});

test("an org-wide publish needs approval except when an admin publishes someone else's app", () => {
  assert.equal(orgNeedsApproval({ isAdmin: false, isOwner: false }), true);
  assert.equal(orgNeedsApproval({ isAdmin: false, isOwner: true }), true);
  assert.equal(orgNeedsApproval({ isAdmin: true, isOwner: true }), true);
  assert.equal(orgNeedsApproval({ isAdmin: true, isOwner: false }), false);
});

test("a team publish needs a team the caller may publish to; other choices never do", () => {
  assert.equal(canPublish({ visibility: "team", team: "data", teams: ["data"] }), true);
  assert.equal(canPublish({ visibility: "team", team: "", teams: ["data"] }), false);
  assert.equal(canPublish({ visibility: "team", team: "ops", teams: ["data"] }), false);
  assert.equal(canPublish({ visibility: "org", team: undefined, teams: [] }), true);
  assert.equal(canPublish({ visibility: "private", team: undefined, teams: [] }), true);
});

test("a name must match the server's rule", () => {
  assert.equal(appIdProblem(""), "이름을 입력하세요.");
  assert.equal(appIdProblem("ab"), "영문 소문자로 시작하고 소문자·숫자·하이픈 3~28자여야 합니다.");
  assert.equal(appIdProblem("Sales"), "영문 소문자로 시작하고 소문자·숫자·하이픈 3~28자여야 합니다.");
  assert.equal(appIdProblem("1sales"), "영문 소문자로 시작하고 소문자·숫자·하이픈 3~28자여야 합니다.");
  assert.equal(appIdProblem("a".repeat(29)), "영문 소문자로 시작하고 소문자·숫자·하이픈 3~28자여야 합니다.");
  assert.equal(appIdProblem("sales-dash"), null);
  assert.equal(appIdProblem("a-b-c"), null);
});

test("a name refuses double hyphens and words that look like a sign-in page", () => {
  assert.equal(appIdProblem("sales--dash"), "하이픈을 연속으로 쓸 수 없습니다.");
  assert.match(appIdProblem("my-login-page"), /'login'/);
  assert.match(appIdProblem("okta-tool"), /'okta'/);
  // The whole name counts once its hyphens are dropped: "sign-in" is "signin".
  assert.match(appIdProblem("sign-in"), /'signin'/);
  // But a reserved word inside a longer name is not the whole name, so it passes.
  assert.equal(appIdProblem("sign-in-ui"), null);
});

test("the address hint names the value the user typed", () => {
  assert.equal(addressHint(""), "이름은 공개 주소의 일부가 됩니다.");
  assert.equal(addressHint("sales-dash"), "공개 주소에 'sales-dash'가 들어갑니다.");
});

test("only zip and html files are accepted before upload, and the size limit applies", () => {
  assert.equal(fileProblem({ name: "site.zip", size: 1 }, 50 * MB), null);
  assert.equal(fileProblem({ name: "Index.HTML", size: 1 }, 50 * MB), null);
  assert.equal(fileProblem({ name: "page.htm", size: 1 }, 50 * MB), null);
  assert.match(fileProblem({ name: "notes.pdf", size: 1 }, 50 * MB), /zip 파일 또는 HTML/);
  assert.match(fileProblem({ name: "site.zip", size: 51 * MB }, 50 * MB), /최대 50\.0 MB/);
});

test("a report blocks submitting until it is ok and has no errors", () => {
  assert.equal(reportBlocks(null), true);
  assert.equal(reportBlocks({ ok: false, errors: ["index.html 없음"], warnings: [] }), true);
  assert.equal(reportBlocks({ ok: true, errors: ["x"], warnings: [] }), true);
  assert.equal(reportBlocks({ ok: true, errors: [], warnings: ["map 파일"] }), false);
});

test("only https addresses become links; everything else is refused", () => {
  assert.equal(httpsUrl("https://app.example.com/"), "https://app.example.com/");
  assert.equal(httpsUrl("http://app.example.com/"), "");
  assert.equal(httpsUrl("javascript:alert(1)"), "");
  assert.equal(httpsUrl("HTTPS://app.example.com/"), "");
  assert.equal(httpsUrl("https://"), "");
  assert.equal(httpsUrl(""), "");
  assert.equal(httpsUrl(undefined), "");
});

test("the newest version is the largest number, not the first listed", () => {
  assert.equal(latestVersion([{ n: 2 }, { n: 5 }, { n: 3 }]), 5);
  assert.equal(latestVersion([]), null);
  assert.equal(latestVersion(undefined), null);
});

test("quota and reconcile results read as counts", () => {
  assert.equal(
    quotaLine({ used: 10, limit: 50, mine: 2, per_user: 5 }),
    "내 앱 2/5 · 전체 10/50"
  );
  assert.equal(quotaLine(null), "");
  assert.equal(
    reconcileLine({ checked: 4, repaired: [{ app_id: "a" }], failed: [], orphans: ["x", "y"] }),
    "검사 4개 · 복구 1 · 실패 0 · 고아 2"
  );
});

test("sizes are shown in KB or MB", () => {
  assert.equal(formatBytes(500), "500 B");
  assert.equal(formatBytes(2048), "2 KB");
  assert.equal(formatBytes(3 * MB), "3.0 MB");
});

test("opening an app takes a plain host and a path on it", () => {
  assert.deepEqual(openTarget("?host=Demo.apps.example.com&path=%2Fa%3Fb%3D1"), {
    host: "demo.apps.example.com",
    path: "/a?b=1",
    nonce: "",
  });
  assert.deepEqual(openTarget("?host=demo--preview.apps.example.com"), {
    host: "demo--preview.apps.example.com",
    path: "/",
    nonce: "",
  });
  assert.equal(openTarget("?host=demo.apps.example.com&n=0123456789abcdef0123").nonce, "0123456789abcdef0123");
  assert.equal(openTarget("?host=demo.apps.example.com&n=short").nonce, "");
  assert.equal(openTarget("?host=demo.apps.example.com&n=has%20space%20in%20it%20000").nonce, "");
  assert.equal(openTarget("?host=//evil.example/x")?.host, undefined);
  assert.equal(openTarget("?host=demo.apps.example.com%2F..%40evil.example"), null);
  assert.equal(openTarget(""), null);
  assert.equal(openTarget("?host=demo.apps.example.com&path=%2F%2Fevil.example").path, "/");
  assert.equal(openTarget("?host=demo.apps.example.com&path=https%3A%2F%2Fevil.example").path, "/");
});

test("the browser is only ever sent to the gate of the host it asked for", () => {
  const host = "demo.apps.example.com";
  assert.equal(gateUrl(`https://${host}/__gate/enter?ticket=t`, host), `https://${host}/__gate/enter?ticket=t`);
  assert.equal(gateUrl(`https://evil.example/__gate/enter?ticket=t`, host), "");
  assert.equal(gateUrl(`https://${host}.evil.example/__gate/enter?ticket=t`, host), "");
  assert.equal(gateUrl(`https://${host}/elsewhere`, host), "");
  assert.equal(gateUrl(undefined, host), "");
});

test("placeholderArt: first letter of the title, a hue fixed by the id", () => {
  assert.deepEqual(placeholderArt("app-sales-dash", "분기 실적").letter, "분");
  assert.equal(placeholderArt("demo", "").letter, "D");
  const a = placeholderArt("app-sales-dash", "분기 실적");
  assert.equal(placeholderArt("app-sales-dash", "새 이름").hue, a.hue);
  assert.notEqual(placeholderArt("app-glossary", "x").hue, a.hue);
  assert.ok(a.hue >= 0 && a.hue < 360);
});

test("a version says what it was made from: the artifact when there is one, else the file", async () => {
  const { sourceHref, sourceLine, artifactBundleName } = await import("./appsLogic.mjs");
  const source = { artifact_id: "a1", artifact_version: 2, thread_id: "t 1/x", title: "분기 보고서" };
  assert.equal(sourceLine({ source, filename: "x.html" }), '대화의 artifact "분기 보고서" v2');
  assert.equal(sourceLine({ source: null, filename: "dist.zip" }), "dist.zip");
  assert.equal(sourceLine({}), "");                       // older versions recorded neither
  assert.equal(sourceHref(source), "/?threadId=t%201%2Fx");
  assert.equal(sourceHref(null), null);
  assert.equal(artifactBundleName("분기/보고서"), "분기 보고서.html");
  assert.equal(artifactBundleName("  "), "artifact.html");
});

test("opening the same app in two tabs leaves two independent short-lived host cookies", async () => {
  const { readFile } = await import("node:fs/promises");
  const { runInNewContext } = await import("node:vm");
  const template = await readFile(new URL("../../../../infra/modules/app_hosting/pages/denied.html", import.meta.url), "utf8");
  const script = template.match(/<script>([\s\S]+)<\/script>/)[1].replaceAll("${platform_url}", "https://platform.example");
  const cookies = new Map();
  for (const path of ["/first", "/second"]) {
    let redirect;
    let cookie;
    const storage = new Map();
    runInNewContext(script, {
      crypto: globalThis.crypto,
      location: { host: "demo.apps.example", pathname: path, search: "", hash: "", replace: (url) => { redirect = url; } },
      document: { set cookie(value) { cookie = value; } },
      sessionStorage: { getItem: storage.get.bind(storage), setItem: storage.set.bind(storage) },
    });
    const target = openTarget(new URL(redirect).search);
    const [, selector, proof] = /^v2-([a-f0-9]{12})([a-f0-9]{48})$/.exec(target.nonce);
    assert.equal(target.path, path);
    assert.equal(cookie, `__Host-gate-${selector}=v2-${selector}${proof}; Secure; Path=/; SameSite=Lax; Max-Age=300`);
    cookies.set(selector, proof);
  }
  assert.equal(cookies.size, 2);
});

test("publishing again finds the app the page was last published as", () => {
  const app = (id, can_manage, ...versions) => ({
    id, can_manage, versions: versions.map(([artifact_id, uploaded_at]) => ({ uploaded_at, source: artifact_id ? { artifact_id } : null })),
  });
  const apps = [
    app("older", true, ["a", "2026-12-01"], [null, "2026-12-30"]),
    app("newer", true, ["a", "2026-12-02"]),
    app("not-mine", false, ["a", "2026-12-31"]),
    { id: "listed-only", can_manage: true },
  ];
  assert.equal(appOfArtifact(apps, "a").id, "newer");
  assert.equal(appOfArtifact(apps, "b"), null);
});

test("the builder is offered once it can answer, its setup only to an admin", () => {
  const builder = (over) => ({ configured: true, harness_arn: "arn", status: "READY", outdated: false, ...over });
  assert.deepEqual(builderOffer(null, true), { chat: false, setup: null, waiting: false });
  assert.deepEqual(builderOffer(builder({ configured: false }), true), { chat: false, setup: null, waiting: false });
  assert.equal(builderOffer(builder({ harness_arn: null, status: null }), true).setup, "create");
  assert.equal(builderOffer(builder({ harness_arn: null, status: null }), false).setup, null);
  assert.deepEqual(builderOffer(builder({ status: "CREATING" }), true), { chat: false, setup: null, waiting: true });
  assert.deepEqual(builderOffer(builder(), false), { chat: true, setup: null, waiting: false });
  assert.equal(builderOffer(builder({ outdated: true }), true).setup, "update");
  assert.deepEqual(builderOffer(builder({ status: "UPDATING", outdated: true }), true), { chat: true, setup: null, waiting: true });
});
