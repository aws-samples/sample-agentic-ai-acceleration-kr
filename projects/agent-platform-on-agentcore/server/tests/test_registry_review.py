"""Approving a registry record means having looked at three things.

Approval used to be a status change: the second-approver rule said who may
decide, and nothing said what they had checked. The approver now confirms the
record's source, the permissions it asks for and the network it reaches, and
the ledger keeps which items were confirmed.
"""
import os
import re
import sys
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import core.auth as auth  # noqa: E402
import routes.registry as registry_routes  # noqa: E402
from models.registry import RegistryRecordSummary  # noqa: E402
from services import registry_review  # noqa: E402

ADMIN = auth.AuthUser(sub="u-admin", username="alice", groups=["admin"], role="admin")
ALL = ["source", "permissions", "network"]


def test_the_checklist_is_source_permissions_and_network():
    assert list(registry_review.REVIEW_ITEMS) == ALL


@pytest.mark.parametrize("review", [None, [], ["source"], ["source", "permissions"], "source"])
def test_an_incomplete_review_names_what_is_left(review):
    assert registry_review.missing(review)


def test_a_complete_review_leaves_nothing_and_ignores_unknown_items():
    assert registry_review.missing(ALL) == []
    assert registry_review.missing(ALL + ["vibes"]) == []
    assert registry_review.confirmed(ALL + ["vibes", "source"]) == ALL


@pytest.fixture
def client(monkeypatch):
    calls, audits = [], []

    def update_status(record_id, action, reason=None):
        calls.append((record_id, action))
        return RegistryRecordSummary(record_id=record_id, name="r", status="APPROVED")

    monkeypatch.setattr(registry_routes, "_registry", lambda: SimpleNamespace(update_status=update_status))
    monkeypatch.setattr(registry_routes.cfg, "REGISTRY_ALLOW_SELF_APPROVAL", True)
    monkeypatch.setattr(registry_routes, "audit", lambda *a, **k: audits.append((a, k)))
    app = FastAPI()
    app.include_router(registry_routes.router)
    app.dependency_overrides[auth.require_admin] = lambda: ADMIN
    return TestClient(app), calls, audits


def test_approval_without_the_review_is_refused_before_anything_changes(client):
    http, calls, audits = client
    res = http.post("/api/registry/records/r1/status", json={"action": "approve", "review": ["source"]})
    assert res.status_code == 400
    assert "권한 범위" in res.json()["detail"] and "네트워크 접근" in res.json()["detail"]
    assert calls == []


def test_approval_with_the_review_goes_through_and_the_ledger_keeps_it(client):
    http, calls, audits = client
    res = http.post("/api/registry/records/r1/status", json={"action": "approve", "review": ALL})
    assert res.status_code == 200
    assert calls == [("r1", "approve")]
    (args, kwargs), = audits
    assert args[1] == "record.approve"
    assert kwargs["after"]["review"] == ALL


@pytest.mark.parametrize("action", ["submit", "reject", "deprecate"])
def test_only_approval_asks_for_a_review(client, action):
    http, calls, audits = client
    assert http.post("/api/registry/records/r1/status", json={"action": action}).status_code == 200
    assert "review" not in audits[0][1]["after"]


def test_the_web_checklist_offers_the_same_items():
    """The dialog's checkboxes are written in the web tree; a key that drifts
    from the server's would make every approval fail with nothing to tick."""
    path = os.path.join(os.path.dirname(__file__), "..", "..", "web", "src", "app", "registry", "reviewChecklist.mjs")
    keys = re.findall(r'key:\s*"([a-z_]+)"', open(path, encoding="utf-8").read())
    assert keys == ALL
