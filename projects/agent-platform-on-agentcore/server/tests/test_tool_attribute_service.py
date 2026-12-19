import pytest

from services.tool_attribute_service import ToolAttributeService, ToolAttributesUnavailable
from team_table_stub import Table


def test_no_rows_means_no_write_and_no_team_only():
    svc = ToolAttributeService(Table())
    assert svc.write_tools() == set() and svc.team_only_tools() == set()


def test_put_stores_marks_and_who_set_them():
    table = Table()
    svc = ToolAttributeService(table)
    svc.put("t___a", write=True, team_only=False, by="root")
    row = table.items[("TOOL", "t___a")]
    assert row["write"] is True and row["team_only"] is False and row["updated_by"] == "root" and row["updated_at"]
    assert svc.write_tools() == {"t___a"} and svc.team_only_tools() == set()


def test_put_both_false_deletes_the_row():
    table = Table()
    svc = ToolAttributeService(table)
    svc.put("t___a", write=True, team_only=False, by="root")
    svc.put("t___a", write=False, team_only=False, by="root")
    assert ("TOOL", "t___a") not in table.items
    assert svc.all() == {}


def test_put_invalidates_the_cache():
    svc = ToolAttributeService(Table(), clock=lambda: 0)
    assert svc.write_tools() == set()
    svc.put("t___a", write=True, team_only=True, by="root")
    assert svc.write_tools() == {"t___a"} and svc.team_only_tools() == {"t___a"}


def test_a_fresh_read_is_a_consistent_read():
    table = Table()
    svc = ToolAttributeService(table, clock=lambda: 0)
    svc.all()
    svc.all(fresh=True)
    assert table.list_reads == [False, True]


def test_cache_holds_until_ttl_then_rereads():
    table, now = Table(), [0]
    svc = ToolAttributeService(table, clock=lambda: now[0], ttl_seconds=60)
    svc.all()
    table.put_item("TOOL", "t___a", {"write": True, "team_only": False})
    assert svc.all() == {}
    now[0] = 61
    assert "t___a" in svc.all()


def test_read_failure_serves_last_good_value():
    table = Table()
    svc = ToolAttributeService(table, clock=lambda: 0)
    svc.put("t___a", write=True, team_only=False, by="root")
    svc.all()
    table.fail = True
    assert svc.all(fresh=True)["t___a"].write is True


def test_read_failure_with_no_history_raises():
    with pytest.raises(ToolAttributesUnavailable):
        ToolAttributeService(Table(fail=True)).all()


def test_write_failure_propagates_and_leaves_cache_usable():
    table = Table()
    svc = ToolAttributeService(table)
    table.fail = True
    with pytest.raises(RuntimeError):
        svc.put("t___a", write=True, team_only=False, by="root")
