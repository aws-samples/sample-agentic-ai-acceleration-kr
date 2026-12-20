from decimal import Decimal

import pytest

from services import governance_lock as guard
from team_table_stub import Table


def test_old_live_ecs_holder_is_never_displaced_by_time(monkeypatch):
    table = Table()
    key = (guard.STATE_PK, "lock#accounts")
    row = {"started": Decimal("1"), "owner": "running", "task": "old-ecs-task", "cluster": "cluster"}
    table.put_item(*key, row)
    monkeypatch.setattr(guard, "_stopped", lambda _: False)
    with pytest.raises(guard.GovernanceBusy), guard.exclusive(table, "accounts"):
        pytest.fail("a live writer was displaced")
    assert table.get_item(*key) == row
    monkeypatch.setattr(guard, "_stopped", lambda _: True)
    with guard.exclusive(table, "accounts"):
        assert table.get_item(*key)["owner"] != "running"
    assert table.get_item(*key) is None


def test_committed_acquire_retry_and_failed_release_recover_on_same_task(monkeypatch):
    table = Table()
    compare = table.compare_item

    def ambiguous(pk, sk, expected, fields):
        if fields is None:
            raise RuntimeError("release unavailable")
        compare(pk, sk, expected, fields)
        return False

    monkeypatch.setattr(table, "compare_item", ambiguous)
    ran = []
    with pytest.raises(RuntimeError, match="release unavailable"), guard.exclusive(table, "accounts"):
        ran.append(True)
    assert ran and table.get_item(guard.STATE_PK, "lock#accounts")
    monkeypatch.setattr(table, "compare_item", compare)
    with guard.exclusive(table, "accounts"):
        pass
    assert table.get_item(guard.STATE_PK, "lock#accounts") is None
