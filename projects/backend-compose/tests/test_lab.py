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
