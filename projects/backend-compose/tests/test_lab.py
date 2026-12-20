"""Unit tests for lab.py helpers that need no AWS access."""
import importlib.util
import pathlib

spec = importlib.util.spec_from_file_location("lab", pathlib.Path(__file__).resolve().parents[1] / "lab.py")
lab = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lab)


def test_arch_of():
    assert lab.arch_of("m8g.xlarge") == "LINUX_ARM64"
    assert lab.arch_of("c7gd.2xlarge") == "LINUX_ARM64"
    assert lab.arch_of("r8gn.large") == "LINUX_ARM64"
    assert lab.arch_of("m8i.2xlarge") == "LINUX_X86_64"
    assert lab.arch_of("g6e.xlarge") == "LINUX_X86_64"  # GPU family, not Graviton
    assert lab.arch_of("m7a.large") == "LINUX_X86_64"


def test_names_fit_agentcore_limits():
    st = {"name": "bkcompose"}
    assert len(lab.cp_name(st, "m8i_2xlarge_t1000")) <= 48
    assert lab.cp_name(st, "main") == "bkcompose_main"
    assert len(lab.new_session("scale12")) <= 60


def test_steps_keeps_tail_only_on_failure():
    job = {"steps": [{"step": "pull", "rc": 0, "sec": 1.0, "tail": "x" * 2000}, {"step": "up_wait", "rc": 1, "sec": 2.0, "tail": "y" * 2000}]}
    out = lab.steps(job)
    assert "tail" not in out[0] and len(out[1]["tail"]) == 800


def test_runtimes_pin_the_image_repository():
    st = {"exec_role_arn": "arn:aws:iam::1:role/x", "repo": "123456789012.dkr.ecr.ap-northeast-2.amazonaws.com/bkcompose",
          "capacity_providers": {"main": {"arn": "arn:cp"}}}
    args = lab.runtime_args(st, "img", "main", "PRIVILEGED")
    assert args["environmentVariables"] == {"LAB_IMAGE_REPO": st["repo"]}
    assert args["capacityProviderConfiguration"]["operatingSystemConfiguration"] == {"linux": {"privilegeMode": "PRIVILEGED"}}


# ---------------------------------------------------------------- failure paths, with fake AWS clients

import json  # noqa: E402

import botocore.exceptions  # noqa: E402
import pytest  # noqa: E402


def err(code):
    return botocore.exceptions.ClientError({"Error": {"Code": code, "Message": "fake"}}, "Fake")


class Fake:
    """A client whose methods record their calls. `plan[name]` is a list of outcomes, one per call (an exception is
    raised, anything else returned); the last outcome repeats. Methods without a plan return {}."""

    def __init__(self, calls, plan=None):
        self.calls, self.plan = calls, plan or {}

    def __getattr__(self, name):
        def method(**kw):
            self.calls.append((name, kw))
            outs = self.plan.get(name)
            if not outs:
                return {}
            out = outs.pop(0) if len(outs) > 1 else outs[0]
            if isinstance(out, Exception):
                raise out
            return out() if callable(out) else out
        return method


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setattr(lab, "LAB", tmp_path)
    monkeypatch.setattr(lab, "STATE", tmp_path / "state.json")
    monkeypatch.setattr(lab.time, "sleep", lambda s: None)
    return tmp_path / "state.json"


def full_state():
    return {"region": "ap-northeast-2", "name": "bk", "repo": "1.dkr.ecr.x.amazonaws.com/bk",
            "runtimes": {"compose": {"id": "rt1"}}, "capacity_providers": {"main": {"id": "cp1"}},
            "network": {"owned": True, "vpc": "vpc-1", "igw": "igw-1", "public_subnet": "subnet-p", "subnets": ["subnet-a", "subnet-b"],
                        "route_tables": ["rtb-1", "rtb-2"], "eip": "eipalloc-1", "nat": "nat-1", "sg": "sg-1"},
            "instance_profile": "prof", "roles": ["r-op", "r-exec"]}


class Session:
    def __init__(self, clients):
        self.clients = clients

    def client(self, name, **kw):
        return self.clients[name]


def cleanup_clients(calls, ec2_plan=None):
    gone = err("ResourceNotFoundException")
    ec2 = Fake(calls, ec2_plan)
    ec2.get_waiter = lambda name: type("W", (), {"wait": lambda self, **kw: calls.append(("wait", name))})()
    return {"ec2": ec2, "iam": Fake(calls, {"list_attached_role_policies": [{"AttachedPolicies": []}], "list_role_policies": [{"PolicyNames": []}]}),
            "bedrock-agentcore-control": Fake(calls, {"get_agent_runtime": [gone], "get_capacity_provider": [gone]}),
            "ecr": Fake(calls), "logs": Fake(calls), "sts": Fake(calls)}


def test_cleanup_that_stops_halfway_can_be_run_again(state, monkeypatch):
    """Reviewer's case: a second cleanup used to fail on the EIP or IGW it had already removed and never reach the
    subnets, VPC and roles."""
    state.write_text(json.dumps(full_state()))
    calls = []
    clients = cleanup_clients(calls, {"delete_subnet": [{}, err("UnauthorizedOperation")]})
    monkeypatch.setattr(lab, "session_for", lambda st: Session(clients))
    with pytest.raises(SystemExit, match="subnet subnet-a"):
        lab.cleanup(None)
    left = json.loads(state.read_text())
    assert left["runtimes"] == {} and left["capacity_providers"] == {} and "repo" not in left
    assert {k for k in left["network"] if left["network"][k]} == {"owned", "vpc", "subnets", "route_tables", "sg"}
    assert left["network"]["subnets"] == ["subnet-a", "subnet-b"] and left["roles"] == ["r-op", "r-exec"]

    # Second run: whatever is left now deletes; a retried VPC delete waits for ENIs to go.
    calls.clear()
    clients = cleanup_clients(calls, {"delete_vpc": [err("DependencyViolation"), {}]})
    monkeypatch.setattr(lab, "session_for", lambda st: Session(clients))
    lab.cleanup(None)
    names = [c[0] for c in calls]
    assert "release_address" not in names and "delete_nat_gateway" not in names  # not attempted twice
    assert names.count("delete_vpc") == 2 and names.count("delete_role") == 2
    assert not state.exists() and list(state.parent.glob("state.deleted-*.json"))


def test_cleanup_treats_already_deleted_resources_as_done(state, monkeypatch):
    """A state file written before the deletes were recorded: every delete reports the resource gone."""
    state.write_text(json.dumps(full_state()))
    calls = []
    clients = cleanup_clients(calls, {n: [err(c)] for n, c in (
        ("release_address", "InvalidAllocationID.NotFound"), ("detach_internet_gateway", "Gateway.NotAttached"),
        ("delete_internet_gateway", "InvalidInternetGatewayID.NotFound"), ("delete_subnet", "InvalidSubnetID.NotFound"),
        ("delete_route_table", "InvalidRouteTableID.NotFound"), ("delete_security_group", "InvalidGroup.NotFound"),
        ("delete_vpc", "InvalidVpcID.NotFound"), ("delete_nat_gateway", "NatGatewayNotFound"))})
    clients["iam"].plan["delete_role"] = [err("NoSuchEntity")]
    clients["iam"].plan["list_attached_role_policies"] = [err("NoSuchEntity")]
    clients["ecr"].plan["delete_repository"] = [err("RepositoryNotFoundException")]
    monkeypatch.setattr(lab, "session_for", lambda st: Session(clients))
    lab.cleanup(None)
    assert not state.exists()


def test_cleanup_stops_with_the_reason_when_a_delete_fails(state, monkeypatch):
    state.write_text(json.dumps(full_state()))
    calls = []
    clients = cleanup_clients(calls)
    clients["bedrock-agentcore-control"].plan["get_capacity_provider"] = [{"status": "DELETE_FAILED", "statusReason": "sessions still running"}]
    monkeypatch.setattr(lab, "session_for", lambda st: Session(clients))
    with pytest.raises(SystemExit, match="DELETE_FAILED: sessions still running"):
        lab.cleanup(None)
    assert json.loads(state.read_text())["capacity_providers"] == {"main": {"id": "cp1"}}


def test_cleanup_wait_has_a_time_limit(monkeypatch):
    clock = iter(range(0, 10**6, 100))
    monkeypatch.setattr(lab.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(lab.time, "sleep", lambda s: None)
    with pytest.raises(SystemExit, match="still DELETING"):
        lab.wait_gone("runtime x", lambda: {"status": "DELETING"}, lambda r: "", limit=1000)


def test_setup_refuses_any_existing_state(state, monkeypatch):
    """Reviewer's case: a setup that failed in the network or IAM step left a state without capacity providers, and a
    second setup overwrote it, so cleanup lost the VPC, NAT gateway and EIP."""
    state.write_text(json.dumps({"region": "x", "network": {"owned": True, "nat": "nat-1"}}))
    monkeypatch.setattr(lab, "require_boto3", lambda: None)
    monkeypatch.setattr(lab, "session_for", lambda st: pytest.fail("no AWS call expected"))
    a = type("A", (), {"subnets": None, "security_group": None, "region": "x", "name": "bk", "instance_type": "m8i.xlarge"})()
    with pytest.raises(SystemExit, match="run cleanup first"):
        lab.setup(a)
    assert json.loads(state.read_text())["network"]["nat"] == "nat-1"


def test_pull_role_trusts_the_callers_real_role_arn_with_its_path(state, monkeypatch):
    """Reviewer's case: an SSO role's assumed-role ARN has no path, so the trust policy named a role that does not exist."""
    calls = []
    sso = "arn:aws:iam::111122223333:role/aws-reserved/sso.amazonaws.com/ap-northeast-2/AWSReservedSSO_Admin_abc"
    iam = Fake(calls, {"create_instance_profile": [{"InstanceProfile": {"Arn": "arn:prof"}}],
                       "get_role": [{"Role": {"Arn": sso}}]})
    sts = Fake(calls, {"get_caller_identity": [{"Arn": "arn:aws:sts::111122223333:assumed-role/AWSReservedSSO_Admin_abc/me@example.com"}]})
    monkeypatch.setattr(lab, "session_for", lambda st: Session({"sts": sts}))
    st = {"account": "111122223333", "region": "ap-northeast-2", "name": "bk", "suffix": "s1"}
    lab.create_roles(st, iam)
    assert ("get_role", {"RoleName": "AWSReservedSSO_Admin_abc"}) in calls
    pull = next(kw for n, kw in calls if n == "create_role" and kw["RoleName"] == "bk-pull-s1")
    assert json.loads(pull["AssumeRolePolicyDocument"])["Statement"][0]["Principal"] == {"AWS": sso}


def runtime_state():
    return {"exec_role_arn": "arn:role", "repo": "r", "runtimes": {"compose": {"id": "rt1"}},
            "capacity_providers": {"main": {"arn": "arn:cp", "instance_type": "m8i.xlarge"}}}


def test_put_runtime_waits_for_the_version_the_update_produced(state):
    """Right after an update the runtime may still report the previous READY."""
    calls = []
    ctl = Fake(calls, {"update_agent_runtime": [{"agentRuntimeVersion": "3"}],
                       "get_agent_runtime": [{"status": "READY", "agentRuntimeVersion": "2"}, {"status": "UPDATING", "agentRuntimeVersion": "3"},
                                             {"status": "READY", "agentRuntimeVersion": "3"}]})
    lab.put_runtime(runtime_state(), ctl, "compose", "img", "main", "PRIVILEGED")
    assert [c[0] for c in calls].count("get_agent_runtime") == 3


@pytest.mark.parametrize("status", ["CREATE_FAILED", "UPDATE_FAILED"])
def test_put_runtime_fails_on_a_failed_runtime(state, status):
    ctl = Fake([], {"update_agent_runtime": [{"agentRuntimeVersion": "3"}],
                    "get_agent_runtime": [{"status": status, "agentRuntimeVersion": "3", "failureReason": "bad image"}]})
    with pytest.raises(SystemExit, match=f"{status} bad image"):
        lab.put_runtime(runtime_state(), ctl, "compose", "img", "main", "PRIVILEGED")


def test_end_session_skips_a_deleted_capacity_provider_and_forgets_the_session(state, monkeypatch):
    monkeypatch.setattr(lab, "client", lambda *a, **k: pytest.fail("no call expected"))
    st = {"region": "x", "sessions": {"s1": "gone"}, "capacity_providers": {}}
    lab.end_session(st, "s1")
    assert st["sessions"] == {} and json.loads(state.read_text())["sessions"] == {}


def test_put_runtime_ignores_a_failure_of_the_previous_version(state):
    """Independent review: after an update, the first read can still show the previous version's UPDATE_FAILED."""
    calls = []
    ctl = Fake(calls, {"update_agent_runtime": [{"agentRuntimeVersion": "4"}],
                       "get_agent_runtime": [{"status": "UPDATE_FAILED", "agentRuntimeVersion": "3"}, {"status": "READY", "agentRuntimeVersion": "4"}]})
    lab.put_runtime(runtime_state(), ctl, "compose", "img", "main", "PRIVILEGED")
    assert [c[0] for c in calls].count("get_agent_runtime") == 2


@pytest.mark.parametrize("status", ["CREATE_FAILED", "UPDATE_FAILED"])
def test_cleanup_waits_out_a_runtime_left_failed_by_setup(monkeypatch, status):
    gets = [{"status": status}, {"status": "DELETING"}, err("ResourceNotFoundException")]
    monkeypatch.setattr(lab.time, "sleep", lambda s: None)

    def get():
        g = gets.pop(0)
        if isinstance(g, Exception):
            raise g
        return g
    lab.wait_gone("runtime x", get, lambda r: "")
    assert gets == []


def test_end_session_retries_a_conflict_and_reports_other_errors(state, monkeypatch):
    calls = []
    dp = Fake(calls, {"delete_capacity_provider_session": [err("ConflictException"), {}]})
    monkeypatch.setattr(lab, "client", lambda *a, **k: dp)
    st = {"region": "x", "sessions": {"s1": "main"}, "capacity_providers": {"main": {"id": "cp1"}}}
    lab.end_session(st, "s1")
    assert [c[0] for c in calls].count("delete_capacity_provider_session") == 2 and st["sessions"] == {}
    dp.plan["delete_capacity_provider_session"] = [err("AccessDeniedException")]
    st["sessions"]["s2"] = "main"
    with pytest.raises(SystemExit, match="AccessDeniedException"):
        lab.end_session(st, "s2")


def test_state_is_saved_whole(state):
    """Re-review: a crash in the middle of a save must not leave invalid JSON that cleanup cannot load."""
    lab.save({"a": 1})
    lab.save({"a": 2, "b": "x" * 10000})
    assert json.loads(state.read_text())["a"] == 2 and not list(state.parent.glob("*.tmp"))


def test_cleanup_retries_ec2_throttling(state, monkeypatch):
    calls = []
    fn = Fake(calls, {"delete_vpc": [err("RequestLimitExceeded"), {}]}).delete_vpc
    lab.delete("VPC", fn, VpcId="vpc-1")
    assert len(calls) == 2
