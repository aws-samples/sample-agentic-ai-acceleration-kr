"""The picture on each app's card: taken once a version is served, shown only
to people who could open that version, and never in the way of a deploy."""
import threading
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import routes.apps as apps_routes
from core.auth import current_user
from models.hosted_app import MAX_THUMB_TRIES, THUMB_FAILED, THUMB_OK, PublishBody
from services.app_bundle_service import validate
from services.app_hosting_service import AppNotFound
from services.app_thumbnailer import AppThumbnailer, CaptureError
from app_hosting_fakes import ADMIN, MEMBER, OUTSIDER, OWNER, bundle, created, make_service

JPEG = b"\xff\xd8\xff\xe0fake-jpeg"


class FakeThumbnailer:
    configured = True

    def __init__(self, fail: bool = False):
        self.fail = fail
        self.calls = []

    def capture(self, url, cookies):
        self.calls.append((url, cookies))
        if self.fail:
            raise RuntimeError("browser gone")
        return JPEG


def service_with(thumbnailer):
    return make_service(thumbnailer=thumbnailer)


def reconcile(service):
    """A reconcile pass and the backfill it starts, which runs on its own thread."""
    service.reconcile()
    if service.backfill_thread is not None:
        service.backfill_thread.join(timeout=5)


def test_a_served_version_is_photographed_with_a_signed_pass():
    shooter = FakeThumbnailer()
    service = service_with(shooter)
    app = created(service)
    assert app.version(1).thumbnail == THUMB_OK
    url, cookies = shooter.calls[0]
    assert url == "https://demo--preview.apps.example.com/"
    assert set(cookies) == {"CloudFront-Policy", "CloudFront-Signature", "CloudFront-Key-Pair-Id"}
    assert service.fakes.s3.objects["thumbs/demo/v1.jpg"] == JPEG


def test_a_failed_capture_leaves_the_app_live_and_is_retried_a_few_times():
    shooter = FakeThumbnailer(fail=True)
    service = service_with(shooter)
    app = created(service)
    assert app.status == "live"
    assert app.version(1).thumbnail == THUMB_FAILED
    for _ in range(5):
        reconcile(service)
    assert len(shooter.calls) == MAX_THUMB_TRIES
    assert service.repository.get("demo").version(1).thumbnail_tries == MAX_THUMB_TRIES


def test_a_retry_after_the_browser_recovers_takes_the_picture():
    shooter = FakeThumbnailer(fail=True)
    service = service_with(shooter)
    created(service)
    shooter.fail = False
    reconcile(service)
    assert service.repository.get("demo").version(1).thumbnail == THUMB_OK


def test_the_reconciler_backfills_apps_served_before_thumbnails():
    service = service_with(None)
    created(service)
    shooter = FakeThumbnailer()
    service.thumbnailer = shooter
    reconcile(service)
    assert service.repository.get("demo").version(1).thumbnail == THUMB_OK
    reconcile(service)
    assert len(shooter.calls) == 1


def test_the_same_version_on_both_hosts_is_photographed_once():
    shooter = FakeThumbnailer()
    service = service_with(shooter)
    created(service)
    service.publish(OWNER, "demo", PublishBody(visibility="team", team="hr", version=1))
    service.converge("demo")
    assert len(shooter.calls) == 1


def test_viewers_see_only_the_published_version_and_the_owner_also_the_preview():
    service = service_with(FakeThumbnailer())
    created(service)
    service.publish(OWNER, "demo", PublishBody(visibility="team", team="hr", version=1))
    service.converge("demo")
    service.add_version(OWNER, "demo", bundle(page=b"<html><head></head><body>v2</body></html>"), "v2.zip")
    service.converge("demo")
    app = service.repository.get("demo")
    assert app.version(2).thumbnail == THUMB_OK

    assert service.thumbnail(MEMBER, "demo", 1) == JPEG
    with pytest.raises(AppNotFound):
        service.thumbnail(MEMBER, "demo", 2)          # the preview is not theirs
    assert service.thumbnail(OWNER, "demo", 2) == JPEG
    with pytest.raises(AppNotFound):
        service.thumbnail(OUTSIDER, "demo", 1)        # cannot see the app at all

    assert service.view(app, MEMBER)["thumbnail_version"] == 1
    assert service.view(app, OWNER)["thumbnail_version"] == 1  # the live copy first


def test_an_unpublished_app_shows_its_preview_to_its_owner_only():
    service = service_with(FakeThumbnailer())
    app = created(service)
    assert service.view(app, OWNER)["thumbnail_version"] == 1
    assert service.view(app, ADMIN)["thumbnail_version"] == 1


def test_a_suspended_app_shows_no_picture():
    service = service_with(FakeThumbnailer())
    created(service)
    service.suspend(ADMIN, "demo", "check")
    service.converge("demo")
    app = service.repository.get("demo")
    assert service.view(app, ADMIN)["thumbnail_version"] is None
    with pytest.raises(AppNotFound):
        service.thumbnail(ADMIN, "demo", 1)


def test_deleting_the_app_removes_its_pictures():
    service = service_with(FakeThumbnailer())
    created(service)
    service.delete(OWNER, "demo")
    assert "thumbs/demo/v1.jpg" not in service.fakes.s3.objects


def test_the_route_serves_the_picture_privately():
    service = service_with(FakeThumbnailer())
    created(service)
    app = FastAPI()
    app.include_router(apps_routes.router)
    app.dependency_overrides[current_user] = lambda: OWNER
    apps_routes._service_override = service
    try:
        client = TestClient(app)
        ok = client.get("/api/apps/demo/thumbnail/1")
        assert ok.status_code == 200 and ok.content == JPEG
        assert ok.headers["content-type"] == "image/jpeg"
        assert ok.headers["cache-control"].startswith("private")
        assert client.get("/api/apps/demo/thumbnail/9").status_code == 404
    finally:
        apps_routes._service_override = None


def test_validation_reports_what_the_page_says_about_itself():
    page = "<html><head><title> 분기 실적 대시보드 </title><meta name='description' content='지역별 매출'></head></html>"
    report, _ = validate(bundle(page=page.encode()), "a.zip")
    assert (report.page_title, report.page_description) == ("분기 실적 대시보드", "지역별 매출")


class FakeBrowserClient:
    def __init__(self):
        self.stopped = threading.Event()

    def start_browser_session(self, **kwargs):
        self.started = kwargs
        return {"sessionId": "s1"}

    def stop_browser_session(self, **_):
        self.stopped.set()


def test_a_page_that_never_finishes_is_cut_off_at_the_deadline(monkeypatch):
    client = FakeBrowserClient()
    shooter = AppThumbnailer(region="ap-northeast-1", client=client, deadline_seconds=0.2)

    def stuck(*_):
        # A page busy-looping inside evaluate: only the session going away ends it.
        client.stopped.wait(5)
        raise RuntimeError("Target closed")
    monkeypatch.setattr(shooter, "_shoot", stuck)

    started = time.monotonic()
    with pytest.raises(CaptureError):
        shooter.capture("https://demo.apps.example.com/", {})
    assert time.monotonic() - started < 2
    assert client.stopped.is_set()
    assert client.started["sessionTimeoutSeconds"] <= 90


def test_reconcile_does_not_wait_for_a_capture():
    release = threading.Event()

    class Stuck(FakeThumbnailer):
        def capture(self, url, cookies):
            self.calls.append(url)
            release.wait(5)
            return JPEG

    service = service_with(None)
    created(service)
    service.thumbnailer = Stuck()
    started = time.monotonic()
    service.reconcile()
    service.reconcile()                     # a second pass does not start another backfill
    assert time.monotonic() - started < 2
    release.set()
    service.backfill_thread.join(timeout=5)
    assert len(service.thumbnailer.calls) == 1
    assert service.repository.get("demo").version(1).thumbnail == THUMB_OK
