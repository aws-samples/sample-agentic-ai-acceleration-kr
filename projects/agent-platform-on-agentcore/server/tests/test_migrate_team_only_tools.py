"""One-time move of the Terraform team-only forbid to the server-written one.

The script must leave the policy covering every requested tool before it
reports success: removing the Terraform forbid afterwards is only safe then.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from scripts.migrate_team_only_tools import migrate  # noqa: E402
from services.tool_attribute_service import ToolAttributes  # noqa: E402


from services.tool_attribute_service import ToolAttributeService
from team_table_stub import Table


class FakeAttrs(ToolAttributeService):
    def __init__(self, rows=None):
        self.puts = []
        super().__init__(Table())
        for tool, attrs in (rows or {}).items():
            self._repo.put_item("TOOL", tool, attrs.model_dump())

    def apply(self, provisioner, changes, by):
        before = self.all()
        try:
            return super().apply(provisioner, changes, by)
        finally:
            for tool, mark in self.all().items():
                if before.get(tool) != mark:
                    self.puts.append((tool, mark.write, mark.team_only, mark.updated_by))


class FakeProv:
    def __init__(self, enabled=True, covers=True):
        self.policies_enabled = enabled
        self.covers = covers
        self.synced = []
        self.live = []

    def sync_platform_forbid(self, actions):
        self.synced.append(list(actions))
        if self.covers:
            self.live = sorted(actions)
        return "pid"

    def platform_forbid_actions(self):
        return list(self.live)


def run(tools, attrs, prov, dry_run=False, known=("a", "b", "c")):
    lines = []
    code = migrate(tools, attrs=attrs, provisioner=prov, known=set(known), dry_run=dry_run, out=lines.append)
    return code, lines


def test_migration_marks_tools_and_syncs_the_policy():
    attrs, prov = FakeAttrs(), FakeProv()
    code, lines = run(["a", "b"], attrs, prov)
    assert code == 0
    assert attrs.puts == [("a", False, True, "migration"), ("b", False, True, "migration")]
    assert prov.synced == [["a", "b"]]
    assert any("a" in line and "b" in line for line in lines)


def test_migration_keeps_an_existing_write_flag():
    attrs = FakeAttrs({"a": ToolAttributes(write=True, team_only=False)})
    code, _ = run(["a"], attrs, FakeProv())
    assert code == 0
    assert attrs.puts == [("a", True, True, "migration")]


def test_already_marked_tools_are_skipped_but_stay_in_the_policy():
    attrs = FakeAttrs({"a": ToolAttributes(write=False, team_only=True)})
    prov = FakeProv()
    code, _ = run(["a", "b"], attrs, prov)
    assert code == 0
    assert [p[0] for p in attrs.puts] == ["b"]
    assert prov.synced == [["a", "b"]]


def test_dry_run_writes_nothing():
    attrs, prov = FakeAttrs(), FakeProv()
    code, lines = run(["a", "b"], attrs, prov, dry_run=True)
    assert code == 0
    assert attrs.puts == [] and prov.synced == []
    assert any("a" in line for line in lines)


def test_migration_fails_when_the_policy_does_not_cover_the_tools():
    attrs, prov = FakeAttrs(), FakeProv(covers=False)
    code, _ = run(["a", "b"], attrs, prov)
    assert code == 1


def test_without_a_policy_engine_nothing_is_written():
    attrs, prov = FakeAttrs(), FakeProv(enabled=False)
    code, lines = run(["a"], attrs, prov)
    assert code == 1 and attrs.puts == [] and prov.synced == []
    assert len(lines) == 1


def test_a_tool_the_gateway_does_not_have_is_refused_before_any_write():
    attrs, prov = FakeAttrs(), FakeProv()
    code, _ = run(["a", "zzz"], attrs, prov)
    assert code == 1 and attrs.puts == [] and prov.synced == []


def test_missing_configuration_is_one_line_and_touches_nothing(monkeypatch, capsys):
    import core.config as config
    import scripts.migrate_team_only_tools as script

    for name in ("PLATFORM_ROLE_NAMES", "POLICY_ENGINE_ID"):
        monkeypatch.setattr(config, name, [] if name == "PLATFORM_ROLE_NAMES" else "")
    monkeypatch.setattr(config, "TEAMS_TABLE", "teams")
    monkeypatch.setattr(config, "MCP_GATEWAY_ARN", "arn:aws:bedrock-agentcore:us-west-2:1:gateway/gw")
    monkeypatch.setattr(config, "TEAM_ROLE_BOUNDARY_ARN", "arn:aws:iam::1:policy/b")
    # Building the AWS clients would be the first write-capable step: it must not happen.
    monkeypatch.setitem(sys.modules, "core.dependencies", None)
    monkeypatch.setattr(sys, "argv", ["migrate", "--tools", "a"])
    assert script.main() == 2
    out = capsys.readouterr()
    lines = (out.out + out.err).strip().splitlines()
    assert len(lines) == 1 and "PLATFORM_ROLE_NAMES" in lines[0] and "POLICY_ENGINE_ID" in lines[0]
    assert "TEAMS_TABLE" not in lines[0]


def test_failed_policy_keeps_the_mark_pending_and_preserves_the_terraform_forbid():
    # Seen on a live engine: the create returned, then validation ended in CREATE_FAILED.
    from services.team_provisioner import STEP_POLICY, ProvisionError

    class Refusing(FakeProv):
        def sync_platform_forbid(self, actions):
            raise ProvisionError(STEP_POLICY, "CREATE_FAILED: Overly Restrictive")

    attrs = FakeAttrs()
    code, lines = run(["a"], attrs, Refusing())
    assert code == 1 and attrs.all()["a"].team_only
    assert "CREATE_FAILED" in lines[-1] and "do not remove the Terraform forbid" in lines[-1]
