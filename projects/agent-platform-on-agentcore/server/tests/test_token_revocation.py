"""A token issued before its holder lost standing is refused; a later one is not."""
import os
import sys
from botocore.exceptions import ClientError

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from services.token_revocation import TokenRevocations  # noqa: E402


class _Table:
    def __init__(self):
        self.items, self.reads, self.fail = {}, 0, False

    def put_item(self, Item, ConditionExpression=None, ExpressionAttributeValues=None):
        if ConditionExpression and self.items.get(Item["pk"], {}).get("not_before", 0) > ExpressionAttributeValues[":cutoff"]:
            raise ClientError({"Error": {"Code": "ConditionalCheckFailedException"}}, "PutItem")
        self.items[Item["pk"]] = dict(Item)

    def get_item(self, Key, ConsistentRead=False):
        self.reads += 1
        if self.fail:
            raise RuntimeError("table down")
        item = self.items.get(Key["pk"])
        return {"Item": item} if item else {}


def _store(table, now=1000.0, tick=None):
    tick = tick or [0.0]
    return TokenRevocations(table, clock=lambda: tick[0], now=lambda: now), tick


def test_nobody_is_revoked_by_default():
    store, _ = _store(_Table())
    assert not store.revoked("u1", 500)


def test_a_token_issued_before_the_cut_off_is_refused_and_a_later_one_is_not():
    store, _ = _store(_Table(), now=1000.0)
    store.revoke("u1")
    assert store.revoked("u1", 999)
    assert store.revoked("u1", 1000)      # same second: cannot show it is newer
    assert not store.revoked("u1", 1001)
    assert not store.revoked("u2", 999)


def test_a_cut_off_written_by_another_task_is_seen_after_the_cache_window():
    table = _Table()
    store, tick = _store(table)
    assert not store.revoked("u1", 500)
    table.put_item({"pk": "revoked#u1", "not_before": 900})
    assert not store.revoked("u1", 500)   # still inside the window
    tick[0] += 60
    assert store.revoked("u1", 500)


def test_a_token_without_iat_is_refused_once_a_cut_off_exists():
    store, _ = _store(_Table())
    store.revoke("u1")
    assert store.revoked("u1", None)


def test_a_table_outage_keeps_the_last_known_cut_off():
    table = _Table()
    store, tick = _store(table)
    store.revoke("u1")
    table.fail = True
    tick[0] += 60
    assert store.revoked("u1", 999)
    assert not store.revoked("never-seen", 999)


def test_reordered_revocations_keep_the_latest_cutoff():
    table = _Table()
    newer, _ = _store(table, now=1100)
    older, _ = _store(table, now=1000)
    newer.revoke("u1")
    assert older.revoke("u1") == 1100
    assert table.items["revoked#u1"]["not_before"] == 1100


def test_a_read_finishing_after_a_local_revoke_cannot_restore_a_stale_cutoff():
    table = _Table()
    store, _ = _store(table)
    def racing_read(**kwargs):
        store.revoke("u1")
        return {}
    table.get_item = racing_read
    assert store.not_before("u1") == 1000
    assert store.not_before("u1") == 1000


def test_the_row_is_invisible_to_the_directory_scans():
    table = _Table()
    store, _ = _store(table)
    store.revoke("u1")
    row = table.items["revoked#u1"]
    assert "sub" not in row and "provider" not in row


def test_an_unreadable_cut_off_refuses_only_a_privileged_token():
    import pytest as _pytest

    from services.token_revocation import RevocationUnavailable, TokenRevocations

    class Down:
        def get_item(self, **_kw):
            raise RuntimeError("table down")

    revocations = TokenRevocations(Down())
    assert revocations.revoked("s-user", 100) is False
    with _pytest.raises(RevocationUnavailable):
        revocations.revoked("s-admin", 100, fail_closed=True)


def test_an_expired_cached_answer_cannot_refresh_a_privileged_pass_during_an_outage():
    import pytest
    from services.token_revocation import RevocationUnavailable

    table = _Table()
    store, tick = _store(table)
    assert not store.revoked("u1", 500, fail_closed=True)
    tick[0] += 60
    table.fail = True
    with pytest.raises(RevocationUnavailable):
        store.revoked("u1", 500, fail_closed=True)


def test_privileged_request_sees_other_tasks_revocation_immediately():
    table = _Table()
    store, _ = _store(table)
    assert not store.revoked("u1", 500, fail_closed=True)
    table.put_item({"pk": "revoked#u1", "not_before": 900})
    assert store.revoked("u1", 500, fail_closed=True)
