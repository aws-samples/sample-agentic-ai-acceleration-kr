"""A builder marks tools that must be confirmed in the chat before they run.

The harness then carries one `before_tool_call` hook, and the patterns live in
the table the hook reads (services/tool_approval_service.py). Order matters:
whichever step fails, a marked tool must not run unasked — a hook without its
patterns refuses every call, which is the safe side.
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from models.harness import ComposeHarnessRequest, UpdateHarnessRequest  # noqa: E402
from services import team_provisioner  # noqa: E402
from services.harness_service import HarnessService  # noqa: E402
from services.tool_approval_service import ToolApprovalService  # noqa: E402

HARNESS_ID = "writer-abc123"
HARNESS_ARN = f"arn:aws:bedrock-agentcore:us-east-1:1:harness/{HARNESS_ID}"
HOOK_ARN = "arn:aws:lambda:us-east-1:1:function:bap-tool-approval-hook"
OUR_HOOK = {"beforeToolCall": {"name": "tool_confirmation", "target": {"lambda": {
    "arn": HOOK_ARN, "timeoutSeconds": 900, "failureMode": "deny"}}}}
THEIR_HOOK = {"afterInvocation": {"name": "record", "target": {"sns": {"arn": "arn:aws:sns:us-east-1:1:t"}}}}


class FakeRepo:
    def __init__(self, log):
        self.rows, self.log = {}, log

    def get(self, pk, sk):
        self.log.append("table.get")
        return self.rows.get((pk, sk))

    def put(self, item):
        self.log.append("table.put")
        self.rows[(item["pk"], item["sk"])] = dict(item)

    def delete(self, pk, sk):
        self.log.append("table.delete")
        self.rows.pop((pk, sk), None)


class Control:
    """CreateHarness/UpdateHarness/GetHarness/DeleteHarness, recorded in order."""

    def __init__(self, log, hooks=None):
        self.log, self.hooks = log, hooks
        self.created = self.updated = None

    def _harness(self):
        body = {"harnessId": HARNESS_ID, "arn": HARNESS_ARN, "harnessName": "writer", "status": "READY"}
        if self.hooks is not None:
            body["hooks"] = self.hooks
        return body

    def create_harness(self, **params):
        self.log.append("create")
        self.created = params
        return {"harness": self._harness()}

    def update_harness(self, **params):
        self.log.append("update")
        self.updated = params
        return {"harness": self._harness()}

    def get_harness(self, harnessId):
        self.log.append("get")
        return {"harness": self._harness()}

    def delete_harness(self, harnessId):
        self.log.append("delete")


class Registry:
    def deprecate_records_for_arns(self, *arns):
        return []


def build(hooks=None, configured=True):
    log = []
    repo = FakeRepo(log)
    approvals = ToolApprovalService(repository=repo if configured else None,
                                    lambda_arn=HOOK_ARN if configured else "")
    service = HarnessService(registry=Registry(), region="us-east-1",
                             execution_role_arn="arn:aws:iam::1:role/harness",
                             tool_approval=approvals)
    control = Control(log, hooks)
    service._control = control
    service._resolve_mcp_tools = lambda ids, read_record=None: []
    service._resolve_skills = lambda record_ids, paths, read_record=None: []
    return service, control, repo, log


def patterns_in(repo):
    return (repo.rows.get((f"HARNESS#{HARNESS_ARN}", "CONFIG")) or {}).get("patterns")


def test_a_harness_composed_with_marked_tools_carries_the_hook_and_its_patterns():
    service, control, repo, _ = build()
    service.create_harness(ComposeHarnessRequest(name="writer", confirm_tools=["@builtin"]))
    assert control.created["hooks"] == [OUR_HOOK]
    assert patterns_in(repo) == ["@builtin"]


def test_a_harness_composed_without_marked_tools_has_no_hook():
    service, control, repo, log = build()
    service.create_harness(ComposeHarnessRequest(name="writer"))
    assert "hooks" not in control.created
    assert not repo.rows and not [e for e in log if e.startswith("table.")]

    service.create_harness(ComposeHarnessRequest(name="writer", confirm_tools=[]))
    assert "hooks" not in control.created


def test_marking_tools_where_confirmation_is_not_deployed_is_refused():
    service, control, _, log = build(configured=False)
    with pytest.raises(ValueError, match="실행 전 확인"):
        service.create_harness(ComposeHarnessRequest(name="writer", confirm_tools=["@builtin"]))
    assert "create" not in log
    with pytest.raises(ValueError, match="실행 전 확인"):
        service.update_harness(HARNESS_ID, UpdateHarnessRequest(confirm_tools=["@builtin"]))
    assert "update" not in log


@pytest.mark.parametrize("bad", [[""], ["  "], ["@"], ["@/shell"], ["x" * 300], ["a b"], ["platform-tools/fetch_url"]])
def test_a_malformed_pattern_is_refused(bad):
    service, _, _, log = build()
    with pytest.raises(ValueError):
        service.create_harness(ComposeHarnessRequest(name="writer", confirm_tools=bad))
    assert "create" not in log


def test_patterns_are_trimmed_and_deduplicated():
    service, _, repo, _ = build()
    service.create_harness(ComposeHarnessRequest(name="writer", confirm_tools=[" @builtin ", "@builtin", "shell"]))
    assert patterns_in(repo) == ["@builtin", "shell"]


def test_marking_tools_on_an_existing_harness_writes_patterns_before_the_hook():
    service, control, repo, log = build()
    service.update_harness(HARNESS_ID, UpdateHarnessRequest(confirm_tools=["@*/platform-tools___send_mail"]))
    assert control.updated["hooks"] == [OUR_HOOK]
    assert patterns_in(repo) == ["@*/platform-tools___send_mail"]
    assert log.index("table.put") < log.index("update")


def test_unmarking_every_tool_removes_the_hook_before_the_patterns():
    service, control, repo, log = build(hooks=[OUR_HOOK])
    repo.rows[(f"HARNESS#{HARNESS_ARN}", "CONFIG")] = {"patterns": ["@builtin"]}
    service.update_harness(HARNESS_ID, UpdateHarnessRequest(confirm_tools=[]))
    assert control.updated["hooks"] == []
    assert patterns_in(repo) is None
    assert log.index("update") < log.index("table.delete")


def test_an_edit_that_does_not_mention_confirmation_leaves_it_alone():
    service, control, repo, log = build(hooks=[OUR_HOOK])
    repo.rows[(f"HARNESS#{HARNESS_ARN}", "CONFIG")] = {"patterns": ["@builtin"]}
    service.update_harness(HARNESS_ID, UpdateHarnessRequest(system_prompt="new"))
    assert "hooks" not in control.updated
    assert patterns_in(repo) == ["@builtin"]
    assert not [e for e in log if e.startswith("table.")]


def test_hooks_someone_else_attached_are_kept():
    service, control, _, _ = build(hooks=[THEIR_HOOK])
    service.update_harness(HARNESS_ID, UpdateHarnessRequest(confirm_tools=["@builtin"]))
    assert control.updated["hooks"] == [THEIR_HOOK, OUR_HOOK]

    service, control, _, _ = build(hooks=[THEIR_HOOK, OUR_HOOK])
    service.update_harness(HARNESS_ID, UpdateHarnessRequest(confirm_tools=[]))
    assert control.updated["hooks"] == [THEIR_HOOK]


def test_the_detail_shows_what_is_marked():
    service, _, repo, _ = build(hooks=[OUR_HOOK])
    repo.rows[(f"HARNESS#{HARNESS_ARN}", "CONFIG")] = {"patterns": ["@builtin", "shell"]}
    assert service.get_harness(HARNESS_ID).confirm_tools == ["@builtin", "shell"]


def test_marked_tools_that_cannot_be_read_are_unknown_not_empty():
    # An empty list would fill the edit form with nothing, and saving that form
    # removes the confirmation.
    service, _, repo, _ = build(hooks=[OUR_HOOK])
    repo.get = lambda pk, sk: (_ for _ in ()).throw(RuntimeError("table unreachable"))
    assert service.get_harness(HARNESS_ID).confirm_tools is None


def test_a_harness_without_the_hook_costs_no_table_read():
    service, _, _, log = build()
    assert service.get_harness(HARNESS_ID).confirm_tools == []
    assert not [e for e in log if e.startswith("table.")]


def test_deleting_a_harness_forgets_its_patterns():
    service, _, repo, _ = build(hooks=[OUR_HOOK])
    repo.rows[(f"HARNESS#{HARNESS_ARN}", "CONFIG")] = {"patterns": ["@builtin"]}
    service.delete_harness(HARNESS_ID)
    assert patterns_in(repo) is None


def test_the_catalog_says_whether_confirmation_can_be_offered():
    for configured in (True, False):
        service, _, _, _ = build(configured=configured)
        service._list_bucket_skills = lambda: []
        service._list_llm_endpoints = lambda: []
        assert service.catalog().tool_confirmation is configured


def test_a_team_role_may_call_the_hook_when_one_is_deployed(monkeypatch):
    monkeypatch.setattr(team_provisioner.cfg, "TOOL_APPROVAL_LAMBDA_ARN", HOOK_ARN, raising=False)
    doc = team_provisioner.role_policy_document(["arn:m"], "")
    hook = [s for s in doc["Statement"] if s.get("Sid") == "ToolConfirmationHook"]
    assert hook == [{"Sid": "ToolConfirmationHook", "Effect": "Allow",
                     "Action": ["lambda:InvokeFunction"], "Resource": [HOOK_ARN]}]

    monkeypatch.setattr(team_provisioner.cfg, "TOOL_APPROVAL_LAMBDA_ARN", "", raising=False)
    doc = team_provisioner.role_policy_document(["arn:m"], "")
    assert not [s for s in doc["Statement"] if s.get("Sid") == "ToolConfirmationHook"]


def test_an_edit_that_narrows_keeps_every_marked_tool_asking_until_it_has_gone_through():
    service, control, repo, _ = build(hooks=[OUR_HOOK])
    repo.rows[(f"HARNESS#{HARNESS_ARN}", "CONFIG")] = {"patterns": ["@builtin", "shell"]}
    seen = {}
    original = control.update_harness

    def update(**params):
        seen["during"] = list(patterns_in(repo))
        return original(**params)

    control.update_harness = update
    service.update_harness(HARNESS_ID, UpdateHarnessRequest(confirm_tools=["shell", "write"]))
    assert set(seen["during"]) == {"@builtin", "shell", "write"}
    assert patterns_in(repo) == ["shell", "write"]


def test_an_edit_that_fails_leaves_the_marked_tools_as_they_were():
    service, control, repo, _ = build(hooks=[OUR_HOOK])
    repo.rows[(f"HARNESS#{HARNESS_ARN}", "CONFIG")] = {"patterns": ["@builtin", "shell"]}

    def boom(**params):
        raise RuntimeError("UpdateHarness failed")

    control.update_harness = boom
    with pytest.raises(RuntimeError):
        service.update_harness(HARNESS_ID, UpdateHarnessRequest(confirm_tools=["shell"]))
    assert patterns_in(repo) == ["@builtin", "shell"]


def test_a_first_marking_that_fails_leaves_no_patterns_behind():
    service, control, repo, _ = build()

    def boom(**params):
        raise RuntimeError("UpdateHarness failed")

    control.update_harness = boom
    with pytest.raises(RuntimeError):
        service.update_harness(HARNESS_ID, UpdateHarnessRequest(confirm_tools=["shell"]))
    assert patterns_in(repo) is None
