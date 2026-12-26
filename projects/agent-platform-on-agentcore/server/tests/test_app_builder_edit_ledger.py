"""Updating the app builder is an edit of its harness: recorded under the
harness id before the change, so the second-approver rule can find it."""
import os
import sys
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import routes.apps as apps  # noqa: E402
from core.auth import AuthUser  # noqa: E402

ADMIN = AuthUser(sub="s-admin", username="s-admin", email="admin@example.com", groups=["admin"])
HARNESS_ID = "app_builder-abc123"


class Builder:
    name = "app_builder"
    image_uri = "repo/app-builder:new"

    def __init__(self, existing=True, update_error=None):
        self.existing = existing
        self.update_error = update_error
        self.events = []

    def find(self):
        return SimpleNamespace(harness_id=HARNESS_ID)

    def ensure(self, admin, before_update=None):
        if not self.existing:
            self.events.append("create")
            return True
        before_update(HARNESS_ID)
        if self.update_error:
            raise self.update_error
        self.events.append("update")
        return False


@pytest.fixture
def wired(monkeypatch):
    def wire(builder, begin=None):
        calls = SimpleNamespace(begun=[], failed=[], audited=[])

        def begin_edit(user, action, record_id):
            calls.begun.append((action, record_id, list(builder.events)))
            if begin is not None:
                raise begin
            return "op1"

        monkeypatch.setattr(apps, "app_builder_service", builder)
        monkeypatch.setattr(apps, "begin_edit", begin_edit)
        monkeypatch.setattr(apps, "fail_edit", lambda user, action, rid, op, exc: calls.failed.append((action, rid, op)))
        monkeypatch.setattr(apps, "audit", lambda user, action, target, **kw: calls.audited.append((action, target)))
        monkeypatch.setattr(apps, "builder_status", lambda user: {"ok": True})
        return calls
    return wire


def test_an_update_is_recorded_under_the_harness_id_before_the_change(wired):
    builder = Builder()
    calls = wired(builder)
    assert apps.ensure_builder(ADMIN) == {"ok": True}
    assert calls.begun == [("agent.update", HARNESS_ID, [])], "written before the harness was touched"
    assert builder.events == ["update"]
    assert calls.audited == [("agent.update", HARNESS_ID)]
    assert calls.failed == []


def test_an_edit_that_cannot_be_recorded_does_not_happen(wired):
    builder = Builder()
    calls = wired(builder, begin=HTTPException(status_code=503, detail="no ledger"))
    with pytest.raises(HTTPException) as refused:
        apps.ensure_builder(ADMIN)
    assert refused.value.status_code == 503
    assert builder.events == [] and calls.audited == [] and calls.failed == []


def test_a_failed_update_still_counts_as_an_edit(wired):
    builder = Builder(update_error=RuntimeError("throttled"))
    calls = wired(builder)
    with pytest.raises(HTTPException) as failed:
        apps.ensure_builder(ADMIN)
    assert failed.value.status_code == 502
    assert calls.failed == [("agent.update", HARNESS_ID, None)], "AWS may have taken it, so the entry is not cleared"
    assert calls.audited == []


def test_creating_it_is_filed_under_the_new_harness_id(wired):
    builder = Builder(existing=False)
    calls = wired(builder)
    apps.ensure_builder(ADMIN)
    assert calls.begun == []
    assert calls.audited == [("agent.compose", HARNESS_ID)]
