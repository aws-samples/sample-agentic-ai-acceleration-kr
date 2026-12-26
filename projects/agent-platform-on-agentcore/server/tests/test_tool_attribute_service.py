import pytest

from services.tool_attribute_service import ToolAttributeService, ToolAttributesUnavailable
from team_table_stub import Table


class Policies:
    policies_enabled = True

    def sync_platform_forbid(self, actions):
        self.actions = actions


def test_no_rows_means_no_write_and_no_team_only():
    svc = ToolAttributeService(Table())
    assert svc.write_tools() == set() and svc.team_only_tools() == set()


def test_put_stores_marks_and_who_set_them():
    table = Table()
    svc = ToolAttributeService(table)
    svc.apply(Policies(), {"t___a": (True, False)}, "root")
    row = table.items[("TOOL", "t___a")]
    assert row["write"] is True and row["team_only"] is False and row["updated_by"] == "root" and row["updated_at"]
    assert svc.write_tools() == {"t___a"} and svc.team_only_tools() == set()


def test_put_both_false_deletes_the_row():
    table = Table()
    svc = ToolAttributeService(table)
    svc.apply(Policies(), {"t___a": (True, False)}, "root")
    svc.apply(Policies(), {"t___a": (False, False)}, "root")
    assert ("TOOL", "t___a") not in table.items
    assert svc.all() == {}


def test_applied_marks_reach_authorization():
    svc = ToolAttributeService(Table())
    assert svc.write_tools() == set()
    svc.apply(Policies(), {"t___a": (True, True)}, "root")
    assert svc.write_tools() == {"t___a"} and svc.team_only_tools() == {"t___a"}


def test_authorization_reads_current_marks_from_other_tasks():
    table = Table()
    svc = ToolAttributeService(table)
    assert svc.write_tools() == set()
    table.put_item("TOOL", "t___a", {"write": True, "team_only": False})
    assert svc.write_tools() == {"t___a"}
    assert table.list_reads == [True, True]


def test_read_failure_after_a_success_denies_authorization():
    table = Table()
    svc = ToolAttributeService(table)
    svc.all()
    table.fail = True
    with pytest.raises(ToolAttributesUnavailable):
        svc.all()


def test_read_failure_with_no_history_raises():
    with pytest.raises(ToolAttributesUnavailable):
        ToolAttributeService(Table(fail=True)).all()


def test_write_failure_propagates():
    table = Table()
    svc = ToolAttributeService(table)
    table.fail = True
    with pytest.raises(RuntimeError):
        svc.apply(Policies(), {"t___a": (True, False)}, "root")
