"""/api/apps: who reaches what, and how refusals are shaped."""
import os
import sys

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import core.auth as auth  # noqa: E402
import routes.apps as apps_routes  # noqa: E402
from app_hosting_fakes import ADMIN, MEMBER, NONCE, OUTSIDER, OWNER, bundle, make_service  # noqa: E402
from services.app_site_store import NONCE_COOKIE  # noqa: E402

ZIP = {"file": ("demo.zip", bundle(), "application/zip")}


@pytest.fixture
def service(monkeypatch):
    service = make_service()
    monkeypatch.setattr(apps_routes, "_service_override", service)
    return service


@pytest.fixture
def client(service):
    application = FastAPI()
    application.include_router(apps_routes.router)

    def as_user(user):
        application.dependency_overrides[auth.current_user] = lambda: user
        return TestClient(application, raise_server_exceptions=False)

    return as_user


def create(client, user=OWNER, app_id="demo"):
    return client(user).post("/api/apps", data={"app_id": app_id, "title": "Demo"}, files=ZIP)


def test_no_session_is_401(service, monkeypatch):
    monkeypatch.setattr(auth.config, "AUTH_ENFORCED", True, raising=False)
    monkeypatch.setattr(auth.config, "COGNITO_USER_POOL_ID", "pool", raising=False)
    application = FastAPI()
    application.include_router(apps_routes.router)
    anonymous = TestClient(application)
    for method, path in [("GET", "/api/apps"), ("POST", "/api/apps"), ("POST", "/api/apps/validate"),
                         ("GET", "/api/apps/demo"), ("DELETE", "/api/apps/demo"), ("POST", "/api/apps/demo/publish"),
                         ("POST", "/api/apps/demo/versions"), ("POST", "/api/apps/demo/retry"),
                         ("POST", "/api/apps/demo/approve"), ("POST", "/api/apps/demo/suspend"),
                         ("GET", "/api/apps/admin/overview"), ("POST", "/api/apps/admin/reconcile"),
                         ("POST", "/api/apps/open")]:
        assert anonymous.request(method, path).status_code == 401, (method, path)


@pytest.mark.parametrize("method,path,body", [
    ("POST", "/api/apps/demo/approve", None),
    ("POST", "/api/apps/demo/reject", {"reason": "x"}),
    ("POST", "/api/apps/demo/suspend", {"reason": "x"}),
    ("POST", "/api/apps/demo/resume", None),
    ("GET", "/api/apps/admin/overview", None),
    ("POST", "/api/apps/admin/reconcile", None),
])
def test_decisions_are_admin_only_even_for_the_owner(client, method, path, body):
    create(client)
    assert client(OWNER).request(method, path, json=body).status_code == 403
    assert client(ADMIN).request(method, path, json=body).status_code not in (401, 403)


def test_upload_answers_at_once_and_the_app_goes_live_behind_it(client, service):
    response = create(client)
    assert response.status_code == 200, response.text
    app = client(OWNER).get("/api/apps/demo").json()
    assert app["status"] == "live" and app["preview_url"].startswith("https://")
    assert [a["app_id"] for a in client(OWNER).get("/api/apps").json()["apps"]] == ["demo"]


def test_an_app_you_cannot_see_is_404_not_403(client):
    create(client)
    assert client(OUTSIDER).get("/api/apps/demo").status_code == 404
    assert client(OUTSIDER).delete("/api/apps/demo").status_code == 404
    assert client(OUTSIDER).post("/api/apps/demo/publish", json={"visibility": "org"}).status_code == 404
    assert client(OUTSIDER).get("/api/apps").json()["apps"] == []


def test_a_team_member_sees_the_published_app_but_cannot_change_it(client):
    create(client)
    assert client(OWNER).post("/api/apps/demo/publish", json={"visibility": "team", "team": "hr"}).status_code == 200
    seen = client(MEMBER).get("/api/apps/demo")
    assert seen.status_code == 200 and "versions" not in seen.json()
    assert client(MEMBER).delete("/api/apps/demo").status_code == 403
    assert client(MEMBER).post("/api/apps/demo/versions", files=ZIP).status_code == 403


def test_refusals_carry_the_reason(client):
    bad = {"file": ("demo.zip", bundle({"k.js": b"AKIAIOSFODNN7EXAMPLE"}), "application/zip")}
    response = client(OWNER).post("/api/apps", data={"app_id": "demo"}, files=bad)
    assert response.status_code == 400 and "AWS" in response.json()["detail"]
    assert client(OWNER).post("/api/apps", data={"app_id": "company-login"}, files=ZIP).status_code == 400
    report = client(OWNER).post("/api/apps/validate", files=bad).json()
    assert report["ok"] is False and report["errors"]


def test_a_taken_name_and_a_busy_app(client, service):
    create(client)
    assert create(client, MEMBER).status_code == 400
    service.publish(OWNER, "demo", apps_routes.PublishBody(visibility="team", team="hr"))  # claimed, not converged
    assert client(OWNER).delete("/api/apps/demo").status_code == 409


def test_everything_is_501_when_hosting_is_off(monkeypatch):
    monkeypatch.setattr(apps_routes, "_service_override", make_service(enabled=False))
    application = FastAPI()
    application.include_router(apps_routes.router)
    application.dependency_overrides[auth.current_user] = lambda: OWNER
    client = TestClient(application, raise_server_exceptions=False)
    assert client.post("/api/apps", data={"app_id": "demo"}, files=ZIP).status_code == 501
    assert client.get("/api/apps").status_code in (200, 501)


# ── opening an app ───────────────────────────────────────────────────────────
PREVIEW_HOST = "demo--preview.apps.example.com"


def test_opening_hands_out_an_address_on_the_apps_own_host(client):
    create(client)
    response = client(OWNER).post("/api/apps/open", json={"host": PREVIEW_HOST, "path": "/a?b=1", "nonce": NONCE})
    assert response.status_code == 200
    assert response.json()["url"].startswith(f"https://{PREVIEW_HOST}/__gate/enter?ticket=")


def test_a_host_you_may_not_open_and_one_that_does_not_exist_look_the_same(client):
    create(client)
    refused = client(MEMBER).post("/api/apps/open", json={"host": PREVIEW_HOST})
    missing = client(MEMBER).post("/api/apps/open", json={"host": "nothing.apps.example.com"})
    assert refused.status_code == missing.status_code == 404
    assert refused.json() == missing.json()


def test_entering_sets_host_only_cookies_and_goes_to_the_page(client):
    from urllib.parse import parse_qs, urlparse
    create(client)
    url = client(OWNER).post("/api/apps/open", json={"host": PREVIEW_HOST, "path": "/a?b=1", "nonce": NONCE}).json()["url"]
    query = parse_qs(urlparse(url).query)
    application = FastAPI()
    application.include_router(apps_routes.router)
    anonymous = TestClient(application)        # no session: the ticket is the credential
    response = anonymous.get("/api/apps/gate/enter", params={"ticket": query["ticket"][0], "path": query["path"][0]},
                             cookies={NONCE_COOKIE: NONCE}, follow_redirects=False)
    assert response.status_code == 302 and response.headers["location"] == "/a?b=1"
    assert response.headers["cache-control"] == "no-store" and response.headers["referrer-policy"] == "no-referrer"
    every = response.headers.get_list("set-cookie")
    # Copies another app may have planted for a parent domain are cleared...
    cleared = [c for c in every if "domain=" in c.lower()]
    assert len(cleared) == 6 and all("max-age=0" in c.lower() for c in cleared)
    assert {c.lower().split("domain=")[1].split(";")[0] for c in cleared} == {"apps.example.com", "example.com"}
    # ...the nonce is spent...
    assert any(c.startswith(NONCE_COOKIE + "=") and "max-age=0" in c.lower() for c in every)
    # ...and the pass is set for this host alone.
    cookies = [c for c in every if c.startswith("CloudFront-") and "domain=" not in c.lower()]
    assert sorted(c.split("=")[0] for c in cookies) == ["CloudFront-Key-Pair-Id", "CloudFront-Policy", "CloudFront-Signature"]
    for cookie in cookies:
        lowered = cookie.lower()
        assert "httponly" in lowered and "secure" in lowered and "samesite=lax" in lowered and "path=/" in lowered
        assert "domain=" not in lowered and "max-age=900" in lowered


@pytest.mark.parametrize("path", ["//evil.example/x", "https://evil.example", "/\\evil.example"])
def test_entering_never_sends_the_browser_to_another_site(client, path):
    from urllib.parse import parse_qs, urlparse
    create(client)
    url = client(OWNER).post("/api/apps/open", json={"host": PREVIEW_HOST, "nonce": NONCE}).json()["url"]
    ticket = parse_qs(urlparse(url).query)["ticket"][0]
    response = client(OWNER).get("/api/apps/gate/enter", params={"ticket": ticket, "path": path},
                                 cookies={NONCE_COOKIE: NONCE}, follow_redirects=False)
    assert response.status_code == 302 and response.headers["location"] == "/"


def test_entering_without_a_good_ticket_sets_nothing(client):
    create(client)
    response = client(OWNER).get("/api/apps/gate/enter", params={"ticket": "forged.ticket"}, follow_redirects=False)
    assert response.status_code == 403 and "set-cookie" not in response.headers


# ── what a version was made from ─────────────────────────────────────────────
SOURCE_HTML = b"<!doctype html><title>Report</title>"
SOURCE_FILE = {"file": ("report.html", SOURCE_HTML, "text/html")}


class _Artifacts:
    """One artifact, `art1` v2, produced in thread `th1`."""

    def _require_configured(self):
        pass

    def _require_version(self, artifact_id, version):
        from models.artifact import ArtifactVersion
        from services.artifact_service import ArtifactNotFound
        if (artifact_id, version) != ("art1", 2):
            raise ArtifactNotFound("no such artifact")
        return ArtifactVersion(artifact_id="art1", version=2, thread_id="th1", title="분기 보고서",
                               kind="html", s3_key="k", size_bytes=len(SOURCE_HTML), created_at="2026-12-14T00:00:00+00:00")

    def binary_body(self, artifact_id, version):
        return SOURCE_HTML, "report.html", "text/html"


class _Threads:
    """`th1` belongs to OWNER."""

    def require_owned(self, thread_id, sub, is_admin=False):
        from services.thread_service import ThreadForbidden
        if sub != OWNER.sub and not is_admin:
            raise ThreadForbidden("not yours")


@pytest.fixture
def artifacts(monkeypatch):
    monkeypatch.setattr(apps_routes, "artifact_service", _Artifacts())
    monkeypatch.setattr(apps_routes, "thread_service", _Threads())


def test_a_version_remembers_the_name_of_the_file_it_was_made_from(client):
    version = create(client).json()["versions"][0]
    assert version["filename"] == "demo.zip" and version["source"] is None
    page = {"file": ("../보고서 최종.html", b"<!doctype html><title>t</title>", "text/html")}
    added = client(OWNER).post("/api/apps/demo/versions", files=page)
    assert added.json()["versions"][0]["filename"] == "보고서 최종.html"     # the name, not a path


def test_the_files_in_a_version_are_listed_for_those_who_manage_it(client):
    files = {"file": ("demo.zip", bundle({"assets/app.js": b"let a=1"}), "application/zip")}
    client(OWNER).post("/api/apps", data={"app_id": "demo", "title": "Demo"}, files=files)
    listed = client(OWNER).get("/api/apps/demo/versions/1/files")
    assert listed.status_code == 200
    assert [f["path"] for f in listed.json()] == ["assets/app.js", "index.html"]
    assert listed.json()[0]["size"] == 7
    assert client(OWNER).get("/api/apps/demo/versions/9/files").status_code == 404
    assert client(OUTSIDER).get("/api/apps/demo/versions/1/files").status_code == 404
    client(OWNER).post("/api/apps/demo/publish", json={"visibility": "team", "team": "hr"})
    assert client(MEMBER).get("/api/apps/demo/versions/1/files").status_code == 403


def test_a_version_made_from_an_artifact_says_which_conversation(client, artifacts):
    made = client(OWNER).post("/api/apps", files=SOURCE_FILE, data={
        "app_id": "demo", "title": "Demo", "artifact_id": "art1", "artifact_version": "2"})
    assert made.status_code == 200
    # The thread and title come from the artifact's record, not from the caller.
    assert made.json()["versions"][0]["source"] == {
        "artifact_id": "art1", "artifact_version": 2, "thread_id": "th1", "title": "분기 보고서"}
    added = client(OWNER).post("/api/apps/demo/versions", files=SOURCE_FILE,
                               data={"artifact_id": "art1", "artifact_version": "2"})
    assert added.json()["versions"][0]["source"]["thread_id"] == "th1"


def test_provenance_requires_the_recorded_artifact_bytes(client, artifacts):
    different = {"file": ("report.html", SOURCE_HTML.replace(b"Report", b"Edited"), "text/html")}
    data = {"app_id": "demo", "artifact_id": "art1", "artifact_version": "2"}
    assert client(OWNER).post("/api/apps", files=different, data=data).status_code == 400
    assert client(OWNER).post("/api/apps", files=SOURCE_FILE, data=data).status_code == 200
    assert client(OWNER).post("/api/apps/demo/versions", files=different, data=data).status_code == 400
    assert len(client(OWNER).get("/api/apps/demo").json()["versions"]) == 1


def test_an_artifact_that_is_not_yours_cannot_be_named_as_the_source(client, artifacts):
    stolen = client(OUTSIDER).post("/api/apps", files=ZIP, data={
        "app_id": "demo", "title": "Demo", "artifact_id": "art1", "artifact_version": "2"})
    assert stolen.status_code == 403
    missing = client(OWNER).post("/api/apps", files=ZIP, data={
        "app_id": "demo", "title": "Demo", "artifact_id": "nope", "artifact_version": "1"})
    assert missing.status_code == 404
    assert client(OWNER).get("/api/apps/demo").status_code == 404        # nothing was created


def test_parallel_launches_bind_each_ticket_to_its_own_host_cookie(client):
    from urllib.parse import parse_qs, urlparse

    create(client)
    browser = client(OWNER)
    tickets = []
    for i in (1, 2):
        selector = f"{i:012x}"
        nonce = "v2-" + selector + f"{i:048x}"
        url = browser.post("/api/apps/open", json={"host": PREVIEW_HOST, "path": f"/{i}", "nonce": nonce}).json()["url"]
        query = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
        assert query["attempt"] == selector and nonce not in url
        tickets.append(query)
        browser.cookies.set(f"{NONCE_COOKIE}-{selector}", nonce)

    def redeem(query):
        return browser.get("/api/apps/gate/enter", params=query, follow_redirects=False)

    # A mismatched tab may not spend either ticket.
    assert redeem({**tickets[0], "attempt": tickets[1]["attempt"]}).status_code == 403
    for query in reversed(tickets):
        response = redeem(query)
        assert response.status_code == 302 and response.headers["location"] == query["path"]
        names = [c.split("=")[0] for c in response.headers.get_list("set-cookie") if c.startswith(NONCE_COOKIE)]
        assert names == [f"{NONCE_COOKIE}-{query['attempt']}"]
        assert redeem(query).status_code == 403
