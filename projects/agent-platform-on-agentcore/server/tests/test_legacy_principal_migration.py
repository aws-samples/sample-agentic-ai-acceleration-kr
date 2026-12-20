"""An operator migrates verified accounts offline, or individual attributed threads."""
import json
from unittest.mock import Mock

import pytest
from botocore.exceptions import ClientError

from core.identity import principal_id
from scripts.backfill_thread_owner import claim
from scripts.migrate_legacy_principals import apply_change, mapped_row

ISS = "https://issuer.example"
NEW = principal_id(ISS, "raw")
SUBJECTS = {"raw": NEW}


def test_individual_thread_migration_checks_exact_legacy_owner_and_preserves_revision():
    table = Mock()
    table.get_item.return_value = {"Item": {"thread_id": "thread", "owner_sub": "raw"}}
    assert claim(table, "thread", ISS, "raw", dry_run=True) == "would migrate"
    table.update_item.assert_not_called()
    assert claim(table, "thread", ISS, "raw") == "migrated"
    write = table.update_item.call_args.kwargs
    assert write["Key"] == {"thread_id": "thread"}
    assert write["ExpressionAttributeValues"] == {":old": "raw", ":new": NEW, ":one": 1}
    assert write["ConditionExpression"] == "attribute_exists(thread_id) AND owner_sub = :old"
    assert "ADD #revision :one" in write["UpdateExpression"]
    assert write["ExpressionAttributeNames"]["#revision"] == "revision"
    table.update_item.side_effect = ClientError({"Error": {"Code": "ConditionalCheckFailedException"}}, "UpdateItem")
    assert claim(table, "thread", ISS, "raw") == "changed concurrently"
    table.get_item.return_value = {"Item": {"owner_sub": NEW}}
    assert claim(table, "thread", ISS, "raw") == "already migrated"
    assert claim(table, "thread", "https://other", "raw") == "different owner"


@pytest.mark.parametrize(("kind", "old", "expected"), [
    ("threads", {"thread_id": "t", "owner_sub": "raw"}, {"owner_sub": NEW, "revision": 1}),
    ("knowledge", {"kb_key": "k", "owner_id": "raw", "source_config": {"prefix": "users/raw/k/"}},
     {"owner_id": NEW, "source_config": {"prefix": "users/raw/k/"}}),
    ("teams", {"pk": "BUDGET", "sk": "U#raw", "usd": 2}, {"pk": "BUDGET", "sk": "U#" + NEW, "usd": 2}),
    ("usage", {"pk": "USERS#2026-12", "sk": "D#2026-12-20#U#raw", "model_cost_micros": 2_000_000},
     {"sk": "D#2026-12-20#U#" + NEW, "model_cost_micros": 2_000_000}),
    ("usage", {"pk": "AGENT#test#USERS#2026-12", "sk": "D#2026-12-20#U#raw"}, {"sk": "D#2026-12-20#U#" + NEW}),
    ("usage", {"pk": "GUARDRAIL_USERS#2026-12", "sk": "D#2026-12-20#U#raw"}, {"sk": "D#2026-12-20#U#" + NEW}),
    ("usage", {"pk": "TURNS#2026-12", "sk": "T#t", "owner_sub": "raw"}, {"owner_sub": NEW}),
    ("prefs", {"pk": "PREFS#raw", "sk": "layout", "value": {}}, {"pk": "PREFS#" + NEW}),
    ("users", {"pk": "entra#raw", "sub": "raw", "provider": "entra"},
     {"pk": "principal#" + NEW, "sub": NEW, "idp_sub": "raw", "issuer": ISS}),
])
def test_migrates_verified_account_rows_once(kind, old, expected):
    row = mapped_row(kind, old, SUBJECTS, ISS, "entra")
    assert row == {**old, **expected}
    assert mapped_row(kind, row, SUBJECTS, ISS, "entra") == row
    assert mapped_row(kind, old, {}, ISS, "entra") == old


def test_hosted_app_migrates_upload_and_approval_identities_together():
    app = {"owner_sub": "raw", "rev": 2, "pending": {"requested_by": "raw"},
           "versions": [{"uploaded_by": "raw"}, {"uploaded_by": "other"}]}
    old = {"app_id": "a", "rev": 2, "owner_sub": "raw", "doc": json.dumps(app)}
    row = mapped_row("apps", old, SUBJECTS, ISS, "cognito")
    assert row["rev"] == 3 and row["owner_sub"] == NEW
    assert json.loads(row["doc"]) == {"owner_sub": NEW, "rev": 3, "pending": {"requested_by": NEW},
                                      "versions": [{"uploaded_by": NEW}, {"uploaded_by": "other"}]}


def test_directory_alias_needs_confirmation_and_existing_cutoffs_still_apply():
    with pytest.raises(ValueError):
        mapped_row("users", {"pk": "entra#raw", "sub": "raw", "provider": "entra"}, SUBJECTS, ISS, "other")
    deny = {"pk": "revoked#raw", "not_before": 30}
    assert mapped_row("users", deny, SUBJECTS, ISS, "entra") == deny


def test_grant_moves_only_verified_identities_and_preserves_access_and_expiry():
    old = {"pk": "GRANT", "sk": "a#b#tool#1", "sub": "a#b", "tool": "tool#1",
           "requested_by": "a#b", "decided_by": "admin", "status": "active",
           "expires_at": 100, "purge_at": 200, "reason": "a#b"}
    verified = {"a#b": NEW}
    moved = mapped_row("teams", old, verified, ISS, "entra")
    assert moved == {**old, "sk": NEW + "#tool#1", "sub": NEW, "requested_by": NEW}
    assert mapped_row("teams", moved, verified, ISS, "entra") == moved
    admin = principal_id("https://other.example", "admin")
    assert mapped_row("teams", moved, {"admin": admin}, "https://other.example", "cognito") == {
        **moved, "decided_by": admin}
    with pytest.raises(ValueError, match="grant key"):
        mapped_row("teams", {**old, "sk": "other#tool#1"}, verified, ISS, "entra")


def test_budget_move_is_atomic_and_refuses_to_replace_existing_policy():
    client = Mock()
    old = {"pk": "BUDGET", "sk": "U#raw", "usd": 2}
    row = mapped_row("teams", old, SUBJECTS, ISS, "cognito")
    apply_change(client, "org", ("pk", "sk"), old, row)
    delete, put = client.transact_write_items.call_args.kwargs["TransactItems"]
    assert delete["Delete"]["Key"]["sk"] == {"S": "U#raw"}
    assert delete["Delete"]["ExpressionAttributeValues"] == {":v0": {"S": "BUDGET"}, ":v1": {"S": "U#raw"}, ":v2": {"N": "2"}}
    assert put["Put"]["Item"] == {"pk": {"S": "BUDGET"}, "sk": {"S": "U#" + NEW}, "usd": {"N": "2"}}
    assert "attribute_not_exists" in put["Put"]["ConditionExpression"]
