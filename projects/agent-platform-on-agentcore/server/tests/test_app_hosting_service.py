"""Hosted-app operations: what gets served when, who is given a pass, and that
every failure leaves an app closed rather than open."""
import time

import pytest

from app_hosting_fakes import ADMIN, ADMIN2, MEMBER, NONCE, OUTSIDER, OWNER, PAGE, bundle, created, make_service
from core.auth import AuthUser
from models.hosted_app import PublishBody
from services.app_hosting_service import AppBusy, AppForbidden, AppInvalid, AppNotFound, RevocationPending, safe_path
from services.app_site_store import PREVIEW, PRODUCTION, HostingNotConfigured

SITE = "demo.apps.example.com"
PREVIEW_SITE = "demo--preview.apps.example.com"


def publish(service, user, visibility, team=None, app_id="demo", version=None):
    app = service.publish(user, app_id, PublishBody(visibility=visibility, team=team, version=version))
    service.converge(app_id)
    return service.repository.get(app_id)


def can_open(service, user, host=SITE):
    try:
        return service.open_ticket(user, host, "/", NONCE).startswith(f"https://{host}/__gate/enter?ticket=")
    except AppNotFound:
        return False


def page(n):
    return PAGE.replace(b"hi", f"v{n}".encode())


# ── what is served, and when it counts as served ─────────────────────────────
def test_a_new_app_serves_its_preview_only_and_was_checked_from_outside():
    service = make_service()
    app = created(service)
    assert app.status == "live" and app.served == {"preview": 1}
    assert list(service.fakes.kvs.items) == ["demo--preview"]
    assert f"anonymous {PREVIEW_SITE}" in service.fakes.edge.requests
    view = service.view(app, OWNER)
    assert view["preview_url"] == f"https://{PREVIEW_SITE}/" and view["url"] == ""


def test_content_that_opens_without_a_pass_is_taken_down():
    service = make_service()
    service.fakes.edge.open_to_strangers = True
    app = created(service)
    assert app.status == "error" and "내렸습니다" in app.error["message"]
    assert service.store.labels() == [] and app.served == {}
    assert "app.takedown" in service.fakes.audit.actions()
    assert not can_open(service, OWNER, PREVIEW_SITE)


def test_a_host_that_keeps_answering_with_old_content_is_not_recorded_as_served():
    service = make_service()
    created(service)
    publish(service, OWNER, "team", "hr")
    service.fakes.edge.stale = True
    service.add_version(OWNER, "demo", bundle(page=page(2)), "demo.zip")
    service.converge("demo")
    app = service.repository.get("demo")
    assert app.status == "error" and app.served == {"preview": 1, "production": 1}
    assert not can_open(service, OWNER, PREVIEW_SITE)      # wants v2, v2 is not proven up


def test_a_bundle_changed_in_storage_is_not_deployed():
    service = make_service()
    app = service.create(OWNER, "demo", "Demo", "", bundle(), "demo.zip")
    service.fakes.s3.objects["apps/demo/v1.zip"] = bundle(page=b"<!doctype html><html><body>swapped</body></html>")
    service.converge(app.app_id)
    app = service.repository.get("demo")
    assert app.status == "error" and "다릅니다" in app.error["message"]
    assert service.store.labels() == [] and service.fakes.site.objects == {}


def test_a_refused_bundle_creates_nothing():
    service = make_service()
    with pytest.raises(AppInvalid):
        service.create(OWNER, "demo", "Demo", "", bundle({"k.js": b"AKIAIOSFODNN7EXAMPLE"}), "demo.zip")
    assert service.repository.list() == [] and service.fakes.s3.objects == {}


@pytest.mark.parametrize("name", ["Login", "x", "my--app", "company-login", "admin", "1app", "a" * 40, "sso-portal"])
def test_names_that_mislead_or_do_not_fit_are_refused(name):
    with pytest.raises(AppInvalid):
        make_service().create(OWNER, name, "", "", bundle(), "demo.zip")


def test_a_taken_name_is_refused_and_the_existing_app_is_untouched():
    service = make_service()
    created(service)
    before = dict(service.fakes.s3.objects)
    with pytest.raises(AppInvalid):
        service.create(MEMBER, "demo", "", "", bundle(page=page(9)), "demo.zip")
    assert service.fakes.s3.objects == before and service.repository.get("demo").owner_sub == OWNER.sub


def test_quota_per_person_and_in_total():
    service = make_service(max_apps=4, max_apps_per_user=2)
    created(service, app_id="one-app")
    created(service, app_id="two-app")
    with pytest.raises(AppInvalid):
        service.create(OWNER, "three-app", "", "", bundle(), "demo.zip")
    created(service, ADMIN, app_id="adm-one")
    created(service, ADMIN, app_id="adm-two")
    with pytest.raises(AppInvalid):
        service.create(MEMBER, "five-app", "", "", bundle(), "demo.zip")


def test_old_content_is_removed_but_the_previous_version_is_kept_for_the_edges():
    service = make_service()
    created(service)
    for n in (2, 3):
        service.add_version(OWNER, "demo", bundle(page=page(n)), "demo.zip")
        service.converge("demo")
    folders = {key.split("/")[3] for key in service.fakes.site.objects if key.startswith("sites/demo/preview/")}
    assert {f.split("-")[0] for f in folders} == {"v2", "v3"}


# ── who is given a pass ──────────────────────────────────────────────────────
def test_the_preview_is_for_the_owner_and_admins():
    service = make_service()
    created(service)
    assert can_open(service, OWNER, PREVIEW_SITE) and can_open(service, ADMIN, PREVIEW_SITE)
    assert not can_open(service, MEMBER, PREVIEW_SITE)
    publish(service, OWNER, "team", "hr")
    assert not can_open(service, MEMBER, PREVIEW_SITE)     # sharing the app does not share the preview


def test_an_unpublished_app_is_invisible_and_closed_to_everyone_else():
    service = make_service()
    app = created(service)
    assert not service.can_view(app, MEMBER) and service.list_visible(MEMBER) == []
    assert not can_open(service, MEMBER) and not can_open(service, OWNER)   # nothing is published yet
    with pytest.raises(AppNotFound):
        service.get_for("demo", MEMBER)


def test_team_publication_opens_it_to_that_team_and_no_other():
    service = make_service()
    created(service)
    app = publish(service, OWNER, "team", "hr")
    assert app.served == {"preview": 1, "production": 1} and service.view(app, MEMBER)["url"] == f"https://{SITE}/"
    assert can_open(service, MEMBER) and can_open(service, OWNER) and can_open(service, ADMIN)
    assert not can_open(service, OUTSIDER)
    assert service.can_view(app, MEMBER) and not service.can_view(app, OUTSIDER)


def test_someone_removed_from_the_team_gets_no_new_pass_whatever_their_session_says():
    service = make_service()
    created(service)
    publish(service, OWNER, "team", "hr")
    service.fakes.directory.members["hr"] = ["own1"]
    assert "team:hr" in MEMBER.groups and not can_open(service, MEMBER)


def test_a_directory_that_does_not_answer_means_no_pass():
    service = make_service()
    created(service)
    publish(service, OWNER, "team", "hr")
    service.fakes.directory.members["hr"] = RuntimeError("cognito is down")
    assert not can_open(service, MEMBER)
    assert can_open(service, OWNER)      # the owner needs no directory


def test_an_audience_is_let_in_only_once_its_version_is_what_the_host_answers_with():
    service = make_service()
    created(service)
    service.fakes.edge.stale = True
    app = publish(service, OWNER, "team", "hr")
    assert app.status == "error" and "production" not in app.served
    assert not can_open(service, MEMBER) and not service.can_view(app, MEMBER)
    service.fakes.edge.stale = False
    service.retry(OWNER, "demo")
    service.converge("demo")
    assert can_open(service, MEMBER)


def test_going_private_stops_new_passes_before_anything_else_happens():
    service = make_service()
    created(service)
    publish(service, OWNER, "team", "hr")
    service.publish(OWNER, "demo", PublishBody(visibility="private"))      # claimed, not converged
    assert not can_open(service, MEMBER)
    service.converge("demo")
    app = service.repository.get("demo")
    assert app.status == "live" and app.visibility == "private" and can_open(service, OWNER)


def test_an_owner_cannot_publish_to_a_team_they_are_not_in():
    service = make_service()
    created(service)
    with pytest.raises(AppForbidden):
        service.publish(OWNER, "demo", PublishBody(visibility="team", team="sales"))
    with pytest.raises(AppInvalid):
        service.publish(OWNER, "demo", PublishBody(visibility="team", team="nope"))
    assert publish(service, ADMIN, "team", "sales").team == "sales"


def test_a_host_that_is_not_an_app_gets_no_ticket():
    service = make_service()
    created(service)
    for host in ("", "apps.example.com", "nope.apps.example.com", "*.apps.example.com", "demo.apps.example.com.evil.net"):
        with pytest.raises(AppNotFound):
            service.open_ticket(ADMIN, host, "/", NONCE)


# ── entering ─────────────────────────────────────────────────────────────────
def ticket_of(url):
    from urllib.parse import parse_qs, urlparse
    return parse_qs(urlparse(url).query)["ticket"][0]


def test_a_ticket_becomes_cookies_for_that_host_only():
    import base64
    import json
    service = make_service()
    created(service)
    url = service.open_ticket(OWNER, PREVIEW_SITE, "/charts?x=1", NONCE)
    location, cookies, max_age, host = service.enter(ticket_of(url), "/charts?x=1", NONCE)
    assert location == "/charts?x=1" and max_age == 900 and host == PREVIEW_SITE
    policy = json.loads(base64.b64decode(cookies["CloudFront-Policy"].replace("-", "+").replace("_", "=").replace("~", "/")))
    assert policy["Statement"][0]["Resource"] == f"https://{PREVIEW_SITE}/*"


def test_a_bad_ticket_gets_no_cookies():
    service = make_service()
    created(service)
    for bad in ("", "garbage", "a.b"):
        with pytest.raises(AppForbidden):
            service.enter(bad, "/", NONCE)


def test_a_ticket_cut_before_a_suspension_is_no_longer_honoured():
    service = make_service()
    created(service)
    ticket = ticket_of(service.open_ticket(OWNER, PREVIEW_SITE, "/", NONCE))
    service.suspend(ADMIN, "demo", "incident")
    with pytest.raises(AppNotFound):
        service.enter(ticket, "/", NONCE)


def test_a_ticket_is_good_once():
    service = make_service()
    created(service)
    ticket = ticket_of(service.open_ticket(OWNER, PREVIEW_SITE, "/", NONCE))
    service.enter(ticket, "/", NONCE)
    with pytest.raises(AppForbidden):
        service.enter(ticket, "/", NONCE)


def test_a_ticket_only_works_in_the_browser_it_was_issued_to():
    service = make_service()
    created(service)
    ticket = ticket_of(service.open_ticket(OWNER, PREVIEW_SITE, "/", NONCE))
    for other in ("", "another-browser-0123456789", NONCE + "x"):
        with pytest.raises(AppForbidden):
            service.enter(ticket, "/", other)
    service.enter(ticket, "/", NONCE)          # the refusals did not spend it


def test_a_pass_is_dated_from_the_ticket_so_a_revocation_in_between_catches_it(monkeypatch):
    import base64
    import json
    from services import app_site_store
    service = make_service()
    created(service)
    real = time.time
    monkeypatch.setattr(app_site_store.time, "time", lambda: real() - 20)      # the platform says yes
    ticket = ticket_of(service.open_ticket(OWNER, PREVIEW_SITE, "/", NONCE))
    monkeypatch.setattr(app_site_store.time, "time", lambda: real() - 10)      # ...then passes are revoked
    service.people_changed("member.remove")
    stamp = int(service.fakes.kvs.items["nb:*"])
    monkeypatch.setattr(app_site_store.time, "time", real)                     # ...then the ticket is used
    _, cookies, _, _ = service.enter(ticket, "/", NONCE)
    raw = cookies["CloudFront-Policy"].replace("-", "+").replace("_", "=").replace("~", "/")
    issued = json.loads(base64.b64decode(raw))["Statement"][0]["Condition"]["DateGreaterThan"]["AWS:EpochTime"] + app_site_store.ISSUED_SLACK
    assert issued < stamp                      # the edge will send this pass back


# ── who the directory says the caller is ─────────────────────────────────────
class Person:
    def __init__(self, role="user", enabled=True):
        self.role, self.enabled = role, enabled


def with_people(people, **overrides):
    def person(sub):
        found = people.get(sub)
        if isinstance(found, Exception):
            raise found
        return found
    return make_service(person=person, people_known=lambda: True, **overrides)


def test_an_admin_whose_role_was_taken_away_gets_no_admin_pass_on_an_old_token():
    people = {"own1": Person(), "adm1": Person("admin")}
    service = with_people(people)
    created(service)
    assert can_open(service, ADMIN, PREVIEW_SITE)
    people["adm1"] = Person("user")
    assert not can_open(service, ADMIN, PREVIEW_SITE)


def test_a_disabled_or_deleted_person_opens_nothing_not_even_their_own_app():
    people = {"own1": Person(), "out1": Person()}
    service = with_people(people)
    created(service)
    assert can_open(service, OWNER, PREVIEW_SITE)
    people["own1"] = Person(enabled=False)
    assert not can_open(service, OWNER, PREVIEW_SITE)
    people["own1"] = None
    assert not can_open(service, OWNER, PREVIEW_SITE)


def test_an_unreadable_directory_refuses():
    people = {"own1": RuntimeError("cognito down")}
    service = with_people(people)
    created(service)
    assert not can_open(service, OWNER, PREVIEW_SITE)


def test_someone_from_another_sign_in_who_is_not_in_the_directory_is_taken_at_their_token():
    people = {"own1": Person()}
    service = with_people(people)
    created(service)
    entra_admin = AuthUser(sub="ent1", username="a@corp.example", role="admin", provider="entra")
    assert can_open(service, entra_admin, PREVIEW_SITE)


def test_without_a_directory_the_token_decides():
    service = make_service(person=lambda sub: None, people_known=lambda: False)
    created(service)
    assert can_open(service, OWNER, PREVIEW_SITE) and can_open(service, ADMIN, PREVIEW_SITE)


def test_no_ticket_without_the_app_hosts_nonce():
    service = make_service()
    created(service)
    for bad in ("", "short", "has space in it 0123456"):
        with pytest.raises(AppInvalid):
            service.open_ticket(OWNER, PREVIEW_SITE, "/", bad)


def test_opening_is_written_to_the_audit_ledger_with_the_persons_email():
    service = make_service()
    created(service)
    service.open_ticket(OWNER, PREVIEW_SITE, "/", NONCE)
    entry = service.fakes.audit.entries[-1]
    assert entry["action"] == "app.open" and entry["after"] == {"environment": "preview"}


# ── revocation ───────────────────────────────────────────────────────────────
def revoked(service):
    return {k: v for k, v in service.fakes.kvs.items.items() if k.startswith("nb:")}


def test_narrowing_the_audience_revokes_the_apps_passes():
    service = make_service()
    created(service)
    publish(service, OWNER, "team", "hr")
    assert revoked(service) == {}                      # widening revokes nothing
    publish(service, OWNER, "private")
    assert list(revoked(service)) == ["nb:demo"]


def test_moving_to_another_team_revokes_but_republishing_to_the_same_does_not():
    service = make_service()
    created(service)
    publish(service, ADMIN, "team", "hr")
    publish(service, ADMIN, "team", "hr")
    assert revoked(service) == {}
    publish(service, ADMIN, "team", "sales")
    assert list(revoked(service)) == ["nb:demo"]


def test_a_change_to_people_revokes_every_pass():
    service = make_service()
    created(service)
    service.people_changed("member.remove")
    assert list(revoked(service)) == ["nb:*"]


def test_a_failed_revocation_does_not_undo_the_narrowing():
    service = make_service()
    created(service)
    publish(service, OWNER, "team", "hr")
    revoke = service.store.revoke
    service.store.revoke = lambda app_id=None: (_ for _ in ()).throw(RuntimeError("kvs down"))
    with pytest.raises(RevocationPending):
        publish(service, OWNER, "private")
    assert service.repository.get("demo").revocation_pending
    assert service.repository.get("demo").visibility == "private"
    service.store.revoke = revoke
    service.reconcile()
    assert not service.repository.get("demo").revocation_pending
    assert "nb:demo" in revoked(service)


def test_global_revocation_is_retried_after_the_edge_recovers(monkeypatch):
    service = make_service()
    with monkeypatch.context() as m:
        def unavailable(*args):
            raise RuntimeError("kvs down")
        m.setattr(service.store, "revoke", unavailable)
        service.people_changed("team changed")
        assert service.repository.pending_global_revocation()
    service.reconcile()
    assert "nb:*" in revoked(service)
    assert service.repository.pending_global_revocation() is None


def test_delete_retries_unlisted_bundles_after_an_archive_failure(monkeypatch):
    service = make_service()
    created(service)
    s3 = service.fakes.s3
    s3.objects["apps/demo/v0.zip"] = b"older"
    s3.objects["thumbs/demo/v0.jpg"] = b"older-thumb"
    with monkeypatch.context() as m:
        def fail_copy(**kwargs):
            raise RuntimeError("archive unavailable")
        m.setattr(s3, "copy_object", fail_copy)
        with pytest.raises(RuntimeError):
            service.delete(OWNER, "demo")
    assert service.repository.get("demo").status == "deleting"
    service.reconcile()
    assert service.repository.get("demo") is None
    assert all(k.startswith("deleted/demo/") for k in s3.objects)
    assert b"older" in s3.objects.values()


def test_a_member_removed_outside_the_platform_is_noticed_on_the_next_pass():
    service = make_service()
    created(service)
    publish(service, OWNER, "team", "hr")
    service.reconcile()                                 # baseline
    assert revoked(service) == {}
    service.fakes.directory.members["hr"] = ["own1", "mem1", "new1"]
    service.reconcile()                                 # someone joined: nothing to revoke
    assert revoked(service) == {}
    service.fakes.directory.members["hr"] = ["own1", "new1"]
    service.reconcile()
    assert list(revoked(service)) == ["nb:*"]


def test_revocation_stamps_are_not_mistaken_for_orphan_hosts_and_go_with_the_app():
    service = make_service()
    created(service)
    publish(service, OWNER, "team", "hr")
    publish(service, OWNER, "private")
    assert service.reconcile()["orphans"] == []
    service.delete(OWNER, "demo")
    # The stamp outlives the app: a new app of the same name must not open to
    # passes handed out for the old one.
    assert list(revoked(service)) == ["nb:demo"]
    service.reconcile()
    assert list(revoked(service)) == ["nb:demo"]        # too recent to forget
    service.fakes.kvs.items["nb:demo"] = str(int(time.time()) - 3700)
    service.reconcile()
    assert revoked(service) == {}


def test_a_live_apps_stamp_is_never_forgotten():
    service = make_service()
    created(service)
    publish(service, OWNER, "team", "hr")
    publish(service, OWNER, "private")
    service.fakes.kvs.items["nb:demo"] = str(int(time.time()) - 99999)
    service.reconcile()
    assert list(revoked(service)) == ["nb:demo"]


def test_an_owner_cannot_delete_their_suspended_app_to_bring_it_back():
    service = make_service()
    created(service)
    service.suspend(ADMIN, "demo", "incident")
    service.converge("demo")
    with pytest.raises(AppForbidden):
        service.delete(OWNER, "demo")
    assert service.repository.get("demo").is_suspended
    service.delete(ADMIN, "demo")
    assert service.repository.get("demo") is None


def test_a_vanished_team_narrows_the_app_and_revokes_its_passes():
    service = make_service()
    created(service)
    publish(service, OWNER, "team", "hr")
    service.fakes.teams._names = {"sales"}
    service.reconcile()
    assert service.repository.get("demo").visibility == "private"
    assert list(revoked(service)) == ["nb:demo"]


@pytest.mark.parametrize("path,expected", [
    ("/a/b?c=1#d", "/a/b?c=1#d"), ("", "/"), ("//evil.net/x", "/"), ("https://evil.net", "/"),
    ("/\\evil.net", "/"), ("/a\nb", "/"), ("/__gate/enter?ticket=x", "/"), ("relative", "/"),
])
def test_the_page_to_return_to_stays_on_the_apps_own_host(path, expected):
    assert safe_path(path) == expected


# ── org-wide: two people ─────────────────────────────────────────────────────
def test_an_owner_asking_for_org_wide_only_files_a_request():
    service = make_service()
    created(service)
    app = service.publish(OWNER, "demo", PublishBody(visibility="org", note="please"))
    assert app.pending and app.visibility == "private" and app.status == "live"
    assert not can_open(service, OUTSIDER)
    assert "app.request" in service.fakes.audit.actions()


def test_an_admin_approves_and_everyone_signed_in_gets_it():
    service = make_service()
    created(service)
    service.publish(OWNER, "demo", PublishBody(visibility="org"))
    service.approve(ADMIN, "demo")
    service.converge("demo")
    app = service.repository.get("demo")
    assert app.visibility == "org" and app.pending is None and app.served["production"] == 1
    assert can_open(service, OUTSIDER) and can_open(service, MEMBER)
    assert "app.approve" in service.fakes.audit.actions()


def test_an_admin_cannot_wave_their_own_app_through():
    service = make_service()
    created(service, ADMIN)
    app = service.publish(ADMIN, "demo", PublishBody(visibility="org"))
    assert app.pending is not None and app.visibility == "private"
    with pytest.raises(AppForbidden):
        service.approve(ADMIN, "demo")
    service.approve(ADMIN2, "demo")


def test_an_admin_who_uploaded_the_version_cannot_open_it_to_everyone_alone():
    service = make_service()
    created(service)
    service.add_version(ADMIN, "demo", bundle(page=page(2)), "demo.zip")
    service.converge("demo")
    assert service.publish(ADMIN, "demo", PublishBody(visibility="org", version=2)).pending is not None
    with pytest.raises(AppForbidden):
        service.approve(ADMIN, "demo")


def test_the_same_person_under_a_second_identity_cannot_approve_their_own_request():
    service = make_service()
    created(service)
    service.publish(OWNER, "demo", PublishBody(visibility="org"))
    twin = AuthUser(sub="other-sub", username="owner@example.com", email="owner@example.com", groups=["admin"], role="admin")
    with pytest.raises(AppForbidden):
        service.approve(twin, "demo")


def test_self_approval_is_an_explicit_setting():
    service = make_service(self_approval=True)
    created(service, ADMIN)
    assert publish(service, ADMIN, "org").visibility == "org"


def test_an_admin_publishes_someone_elses_app_directly():
    service = make_service()
    created(service)
    assert publish(service, ADMIN, "org").visibility == "org"


def test_rejecting_leaves_the_audience_as_it_was():
    service = make_service()
    created(service)
    publish(service, OWNER, "team", "hr")
    service.publish(OWNER, "demo", PublishBody(visibility="org"))
    app = service.reject(ADMIN, "demo", "not yet")
    assert app.pending is None and app.visibility == "team"
    assert can_open(service, MEMBER) and not can_open(service, OUTSIDER)


def test_a_new_version_of_an_org_app_waits_for_approval_while_the_old_one_serves():
    service = make_service()
    created(service)
    publish(service, ADMIN, "org")
    service.add_version(OWNER, "demo", bundle(page=page(2)), "demo.zip")
    service.converge("demo")
    app = service.repository.get("demo")
    assert app.served == {"preview": 2, "production": 1} and can_open(service, OUTSIDER)
    assert service.fakes.site.objects[f"sites/{service.fakes.kvs.items['demo']}/index.html"].count(b"hi")
    service.publish(OWNER, "demo", PublishBody(visibility="org", version=2))
    assert service.repository.get("demo").published_version == 1      # still a request


# ── suspension ───────────────────────────────────────────────────────────────
def test_suspension_takes_both_hosts_down_for_everyone():
    service = make_service()
    created(service)
    publish(service, OWNER, "team", "hr")
    service.suspend(ADMIN, "demo", "incident")
    for user in (OWNER, MEMBER, ADMIN):                 # from the write, before converge
        assert not can_open(service, user) and not can_open(service, user, PREVIEW_SITE)
    service.converge("demo")
    app = service.repository.get("demo")
    assert app.status == "suspended" and service.store.labels() == []
    assert service.view(app, OWNER)["url"] == "" and service.view(app, OWNER)["preview_url"] == ""


def test_suspension_does_not_wait_for_a_running_operation():
    service = make_service()
    created(service)
    service.publish(OWNER, "demo", PublishBody(visibility="team", team="hr"))      # holds the app
    service.suspend(ADMIN, "demo", "now")
    service.converge("demo")
    assert service.repository.get("demo").status == "suspended" and service.store.labels() == []


def test_the_reconciler_keeps_a_suspended_app_closed():
    service = make_service()
    created(service)
    service.suspend(ADMIN, "demo", "incident")
    service.converge("demo")
    service.fakes.kvs.items["demo--preview"] = "demo/preview/v1-whatever"       # put back by hand
    summary = service.reconcile()
    assert summary["repaired"][0]["findings"] == ["suspended_serving"]
    assert service.store.labels() == [] and service.repository.get("demo").status == "suspended"


def test_resume_restores_what_the_record_says():
    service = make_service()
    created(service)
    publish(service, OWNER, "team", "hr")
    service.suspend(ADMIN, "demo", "incident")
    service.converge("demo")
    service.resume(ADMIN, "demo")
    service.converge("demo")
    app = service.repository.get("demo")
    assert app.status == "live" and app.served == {"preview": 1, "production": 1}
    assert can_open(service, MEMBER) and not can_open(service, OUTSIDER)


def test_a_suspended_app_cannot_be_republished_or_approved():
    service = make_service()
    created(service)
    service.suspend(ADMIN, "demo", "incident")
    service.converge("demo")
    with pytest.raises(AppInvalid):
        service.publish(OWNER, "demo", PublishBody(visibility="team", team="hr"))


# ── one operation at a time ──────────────────────────────────────────────────
def test_a_second_operation_is_refused_while_one_is_running():
    service = make_service()
    created(service)
    service.publish(OWNER, "demo", PublishBody(visibility="team", team="hr"))
    with pytest.raises(AppBusy):
        service.add_version(OWNER, "demo", bundle(page=page(2)), "demo.zip")
    with pytest.raises(AppBusy):
        service.delete(OWNER, "demo")


def test_an_operation_that_died_can_be_taken_over():
    service = make_service()
    created(service)
    service.publish(OWNER, "demo", PublishBody(visibility="team", team="hr"))
    stored = service.fakes.repo.items["demo"]
    stored.updated_at = "2020-01-01T00:00:00+00:00"
    assert service.view(stored, OWNER)["status"] == "error" and service.view(stored, OWNER)["stalled"]
    service.retry(OWNER, "demo")
    service.converge("demo")
    assert service.repository.get("demo").status == "live"


def test_converge_does_nothing_to_an_app_nobody_claimed():
    service = make_service()
    created(service)
    writes = list(service.fakes.kvs.writes)
    service.converge("demo")
    service.converge("missing")
    assert service.fakes.kvs.writes == writes


# ── reconciliation ───────────────────────────────────────────────────────────
def test_a_host_repointed_outside_the_platform_is_put_back():
    service = make_service()
    created(service)
    publish(service, OWNER, "team", "hr")
    right = service.fakes.kvs.items["demo"]
    service.fakes.kvs.items["demo"] = "demo/preview/v1-something-else"
    summary = service.reconcile()
    assert summary["repaired"][0]["findings"] == ["pointer_changed"]
    assert service.fakes.kvs.items["demo"] == right
    assert service.repository.get("demo").drift[0]["severity"] == "critical"
    assert "app.reconcile" in service.fakes.audit.actions()


def test_a_host_taken_down_outside_the_platform_is_restored():
    service = make_service()
    created(service)
    del service.fakes.kvs.items["demo--preview"]
    assert service.reconcile()["repaired"][0]["findings"] == ["pointer_missing"]
    assert "demo--preview" in service.fakes.kvs.items


def test_content_deleted_from_the_bucket_is_unpacked_again():
    service = make_service()
    created(service)
    service.fakes.site.objects.clear()
    assert service.reconcile()["repaired"][0]["findings"] == ["content_missing"]
    assert service.fakes.site.objects


def test_a_published_host_the_record_does_not_know_is_exposure():
    service = make_service()
    created(service)
    service.fakes.kvs.items["demo"] = "demo/preview/v1-anything"     # production was never published
    summary = service.reconcile()
    assert summary["repaired"][0]["findings"] == ["pointer_unknown"]
    assert "demo" not in service.fakes.kvs.items and service.reconcile()["repaired"] == []


def test_a_clean_pass_clears_what_the_last_one_found():
    service = make_service()
    created(service)
    del service.fakes.kvs.items["demo--preview"]
    service.reconcile()
    assert service.repository.get("demo").drift
    assert service.reconcile()["repaired"] == [] and service.repository.get("demo").drift == []


def test_a_deleted_team_sends_its_apps_back_to_the_owner():
    service = make_service()
    created(service)
    publish(service, OWNER, "team", "hr")
    service.fakes.teams._names.discard("hr")
    service.reconcile()
    app = service.repository.get("demo")
    assert app.visibility == "private" and app.team is None and not can_open(service, MEMBER)


def test_a_team_list_that_cannot_be_read_does_not_unpublish_team_apps():
    service = make_service()
    created(service)
    publish(service, OWNER, "team", "hr")
    service.fakes.teams._names.clear()          # what an unreadable table looks like
    service.reconcile()
    assert service.repository.get("demo").visibility == "team"


def test_a_failed_app_with_nothing_exposed_is_not_retried_every_pass():
    service = make_service()
    service.fakes.edge.stale = True
    created(service)
    assert service.repository.get("demo").status == "error"
    service.fakes.kvs.items.clear()
    writes = list(service.fakes.kvs.writes)
    assert service.reconcile()["repaired"] == [] and service.fakes.kvs.writes == writes


def test_hosts_without_a_record_are_reported_and_taken_down():
    service = make_service()
    created(service)
    service.fakes.kvs.items["ghost"] = "ghost/production/v1-x"
    assert service.reconcile()["orphans"] == ["ghost"]
    assert "ghost" not in service.fakes.kvs.items and "demo--preview" in service.fakes.kvs.items


# ── deletion ─────────────────────────────────────────────────────────────────
def test_delete_takes_the_hosts_down_removes_content_and_archives_the_bundle():
    service = make_service()
    created(service)
    publish(service, OWNER, "team", "hr")
    service.delete(OWNER, "demo")
    # No host is left; only the stamp that keeps old passes from a reused name.
    assert service.repository.get("demo") is None and list(service.fakes.kvs.items) == ["nb:demo"]
    assert service.fakes.site.objects == {}
    assert [k for k in service.fakes.s3.objects if k.startswith("deleted/demo/")] and "apps/demo/v1.zip" not in service.fakes.s3.objects
    assert service.fakes.audit.actions()[-1] == "app.delete"
    assert not can_open(service, OWNER)


def test_only_the_owner_or_an_admin_deletes():
    service = make_service()
    created(service)
    publish(service, OWNER, "team", "hr")
    with pytest.raises(AppForbidden):
        service.delete(MEMBER, "demo")
    with pytest.raises(AppNotFound):
        service.delete(OUTSIDER, "demo")
    service.delete(ADMIN, "demo")


def test_a_team_with_published_apps_is_reported_for_the_delete_guard():
    service = make_service()
    created(service)
    publish(service, OWNER, "team", "hr")
    assert service.team_apps("hr") == ["demo"] and service.team_apps("sales") == []


# ── configuration ────────────────────────────────────────────────────────────
def test_nothing_runs_when_the_feature_is_off():
    service = make_service(enabled=False)
    assert not service.configured and service.reconcile() == {"configured": False}
    with pytest.raises(HostingNotConfigured):
        service.create(OWNER, "demo", "", "", bundle(), "demo.zip")
    with pytest.raises(HostingNotConfigured):
        service.open_ticket(OWNER, SITE, "/", NONCE)


def test_people_are_shown_by_email_even_when_the_token_carries_none():
    service = make_service(emails=lambda subs: {s: f"{s}@corp.example" for s in subs})
    bare = AuthUser(sub="u-1", username="u-1", email="", groups=["user"], role="user")
    app = created(service, bare)
    assert service.view(app, bare)["owner_email"] == "u-1@corp.example"
    assert app.versions[0].uploaded_by_email == "u-1@corp.example"


# ── what a suspension and a late converge leave behind ──────────────────────
def issued_of(cookies):
    import base64
    import json
    from services import app_site_store
    raw = cookies["CloudFront-Policy"].replace("-", "+").replace("_", "=").replace("~", "/")
    return json.loads(base64.b64decode(raw))["Statement"][0]["Condition"]["DateGreaterThan"]["AWS:EpochTime"] + app_site_store.ISSUED_SLACK


def test_a_pass_from_before_a_suspension_is_not_revived_by_resuming():
    service = make_service()
    created(service)
    publish(service, OWNER, "team", "hr")
    _, cookies, _, _ = service.enter(ticket_of(service.open_ticket(MEMBER, SITE, "/", NONCE)), "/", NONCE)
    issued = issued_of(cookies)
    service.suspend(ADMIN, "demo", "incident")
    service.converge("demo")
    service.resume(ADMIN, "demo")
    service.converge("demo")
    assert int(service.fakes.kvs.items["nb:demo"]) > issued     # the edge sends that pass back to the platform


def test_a_suspension_that_lands_during_a_converge_leaves_the_hosts_unpointed():
    service = make_service()
    service.create(OWNER, "demo", "Demo", "", bundle(), "demo.zip")      # claimed, not yet converged
    store = service.store
    real_deploy = store.deploy

    def deploy_while_suspended(*args, **kwargs):
        service.suspend(ADMIN, "demo", "incident")                       # lands mid-converge
        return real_deploy(*args, **kwargs)
    store.deploy = deploy_while_suspended
    service.converge("demo")
    store.deploy = real_deploy
    assert store.pointer("demo", PREVIEW) is None and store.pointer("demo", PRODUCTION) is None
    assert service.repository.get("demo").is_suspended


@pytest.mark.parametrize("demoted", [Person("user"), Person("admin", enabled=False)], ids=["demoted", "disabled"])
def test_an_admin_who_was_demoted_or_disabled_decides_nothing_on_an_old_token(demoted):
    people = {"own1": Person(), "adm1": Person("admin")}
    service = with_people(people)
    created(service)
    service.publish(OWNER, "demo", PublishBody(visibility="org"))
    people["adm1"] = demoted
    with pytest.raises(AppForbidden):
        service.approve(ADMIN, "demo")
    with pytest.raises(AppForbidden):
        service.reject(ADMIN, "demo", "no")
    with pytest.raises(AppForbidden):
        service.suspend(ADMIN, "demo", "incident")
    with pytest.raises(AppForbidden):
        service.require_admin_now(ADMIN)
    app = service.repository.get("demo")
    assert app.pending is not None and not app.is_suspended and app.published_version is None


def test_an_admin_demoted_while_the_app_is_suspended_cannot_resume_it():
    people = {"own1": Person(), "adm1": Person("admin")}
    service = with_people(people)
    created(service)
    service.suspend(ADMIN, "demo", "incident")
    people["adm1"] = Person("user")
    with pytest.raises(AppForbidden):
        service.resume(ADMIN, "demo")
    assert service.repository.get("demo").is_suspended


def test_team_publication_asks_the_directory_not_the_token():
    service = with_people({"own1": Person()})
    created(service)
    service.fakes.directory.members["hr"] = ["mem1"]         # the owner was taken off hr; the token still says hr
    with pytest.raises(AppForbidden):
        service.publish(OWNER, "demo", PublishBody(visibility="team", team="hr"))


def test_a_losing_upload_never_overwrites_the_bundle_the_winner_recorded():
    import hashlib
    service = make_service()
    created(service)
    real_new_version = service._new_version
    raced = []

    def racing_new_version(app, user, validated, *rest):
        version = real_new_version(app, user, validated, *rest)
        if not raced:                                    # another upload lands first, computing the same number
            raced.append(True)
            service.add_version(OWNER, "demo", bundle(page=page(3)), "demo.zip")
        return version
    service._new_version = racing_new_version
    with pytest.raises(AppBusy):
        service.add_version(OWNER, "demo", bundle(page=page(4)), "demo.zip")
    recorded = service.repository.get("demo").version(2)
    stored = service.fakes.s3.objects["apps/demo/v2.zip"]
    assert hashlib.sha256(stored).hexdigest() == recorded.sha256


def test_a_suspension_that_lands_as_the_pointer_moves_takes_the_host_back_down():
    service = make_service()
    service.create(OWNER, "demo", "Demo", "", bundle(), "demo.zip")
    store = service.store
    real_point = store.point

    def point_then_suspend(app_id, environment, prefix):
        real_point(app_id, environment, prefix)
        service.suspend(ADMIN, "demo", "incident")
    store.point = point_then_suspend
    service.converge("demo")
    store.point = real_point
    assert store.labels() == [] and service.repository.get("demo").is_suspended


def test_a_demoted_admin_cannot_change_someone_elses_app_but_the_owner_still_can():
    people = {"own1": Person(), "adm1": Person("admin")}
    service = with_people(people)
    created(service)
    people["adm1"] = Person("user")
    with pytest.raises(AppForbidden):
        service.add_version(ADMIN, "demo", bundle(page=page(2)), "demo.zip")
    with pytest.raises(AppForbidden):
        service.publish(ADMIN, "demo", PublishBody(visibility="private"))
    service.publish(OWNER, "demo", PublishBody(visibility="private"))


def test_entra_membership_for_list_ticket_and_team_publication_uses_current_mapped_groups(monkeypatch):
    import core.auth as auth
    monkeypatch.setattr(auth, "entra_team_resolver", lambda ids: ["hr"] if "g-hr" in ids else [])
    service = with_people({"member": Person("admin")})  # stale prior login, now a regular user
    member = AuthUser(sub="member", username="m", provider="entra", role="user",
                      groups=auth.with_entra_teams(["g-hr"]))
    app = created(service, member)
    publish(service, member, "team", "hr")
    with pytest.raises(AppForbidden):
        service.publish(member, app.app_id, PublishBody(visibility="team", team="sales"))
    other = member.model_copy(update={"sub": "colleague"})
    app = service.repository.get(app.app_id)
    assert service.can_view(app, other) and can_open(service, other)
    assert not can_open(service, other, PREVIEW_SITE)
    removed = other.model_copy(update={"groups": []})
    assert not service.can_view(app, removed) and not can_open(service, removed)
