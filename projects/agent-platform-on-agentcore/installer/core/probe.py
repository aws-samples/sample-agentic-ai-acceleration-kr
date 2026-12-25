"""Read-only checks that answer "is this step already done?".

No progress file is kept. Each probe re-derives its answer so that work done
outside the installer is visible, and so a half-finished environment resumes at
the right step.
"""
from __future__ import annotations

import enum
import json
import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Awaitable, Callable, Protocol

from installer.core import env as envmod
from installer.core import hcl
from installer.core.env import Env
from installer.core.runner import Command

# Memory for the default Runtime agent (session-summary strategy).
MEMORY_NAME = "bap_conversations_default"


# Substrings that mean "the answer is unavailable", as opposed to "absent".
# Treating these as PENDING would re-run finished work; treating them as DONE
# would skip work that never happened. Neither is acceptable, hence UNKNOWN.
_UNDECIDABLE = (
    "AccessDenied",
    "AccessDeniedException",
    "UnauthorizedOperation",
    "ExpiredToken",
    "ExpiredTokenException",
    "InvalidClientTokenId",
    "Unable to locate credentials",
    "no valid credential sources",
    "Could not connect to the endpoint URL",
    "EndpointConnectionError",
    "RequestTimeout",
)

# Errors that genuinely mean "the resource is not there", i.e. the step still
# needs doing. Anything else that fails is treated as undecidable.
#
# The direction matters: an allow-list of undecidable errors leaks. Throttling,
# 5xx, connect timeouts and TLS failures are all real AWS responses that no
# reasonable list enumerates, and every one of them was landing in PENDING —
# telling the user to re-run work that may already be done. Recognising absence
# and defaulting everything else to UNKNOWN fails safe instead.
# Strings below were taken from real AWS responses on this account, not guessed:
#   s3api head-bucket        -> "An error occurred (404) ... : Not Found"
#   dynamodb describe-table  -> "(ResourceNotFoundException) ... not found"
#   ecr describe-images      -> "(RepositoryNotFoundException) ... does not exist"
#   ecs describe-services    -> "(ClusterNotFoundException) ... Cluster not found."
_NOT_FOUND = (
    "NotFound",                # the *NotFoundException family, no space
    "Not Found",               # head-bucket's 404 body
    "(404)",
    "does not exist",
    "not found",               # lower-case tail of several messages
    "NoSuchBucket",
    "NoSuchEntity",
    "NoSuchKey",
)


def _absent(output: str) -> bool:
    """True when the output says the resource does not exist."""
    return any(needle in output for needle in _NOT_FOUND)


def _classify_failure(output: str, absent_detail: str) -> ProbeOutcome:
    """Turn a failed read-only call into PENDING (absent) or UNKNOWN (unclear)."""
    blocker = _undecidable(output)
    if blocker:
        return ProbeOutcome(State.UNKNOWN, f"판정 불가 ({blocker})")
    if _absent(output):
        return ProbeOutcome(State.PENDING, absent_detail)
    first = output.strip().splitlines()[0] if output.strip() else "출력 없음"
    return ProbeOutcome(State.UNKNOWN, f"판정 불가: {first[:160]}")


class State(enum.Enum):
    DONE = "done"
    PENDING = "pending"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class ProbeOutcome:
    state: State
    detail: str = ""


class Shell(Protocol):
    async def capture(self, cmd: Command) -> tuple[int, str]:
        """Run a read-only command and return (exit code, combined output)."""


Probe = Callable[[Env, Shell], Awaitable[ProbeOutcome]]


def _undecidable(output: str) -> str | None:
    for needle in _UNDECIDABLE:
        if needle in output:
            return needle
    return None


# Indirected for tests: monkeypatched to point at temp files.
def _tfvars_path(env: Env) -> Path:
    return env.tfvars_path


def _backend_hcl_path(env: Env) -> Path:
    return env.tf_dir / "backend.hcl"


def resolve_project(env: Env) -> tuple[str, str]:
    """Delegate to env.resolve_project through this module's tfvars indirection.

    The implementation lives in env.py because steps.py needs it too and cannot
    import this module (probe imports steps' Command, so the reverse would
    cycle). This stays a delegate rather than a copy so the two cannot drift,
    while `_tfvars_path` keeps working for tests that monkeypatch it.
    """
    return envmod.resolve_project(env, _tfvars_path(env))


def resolve_region(env: Env | None) -> str:
    """The region to address, through this module's tfvars indirection.

    A delegate for the same reason resolve_project is one. Drops the detail half
    because probes report on state, not on configuration divergence.
    """
    path = _tfvars_path(env) if env is not None else None
    return envmod.resolve_region(env, path)[0]


def _aws(env: Env, *args: str) -> Command:
    return Command(argv=("aws", *args, "--region", resolve_region(env)))


def _tf(env: Env, *args: str) -> Command:
    return Command(argv=("terraform", f"-chdir={env.tf_dir}", *args))


# infra/bootstrap and infra/envs/standalone require it: 1.5's S3 backend cannot
# read sso_session profiles, and init fails there after bootstrap has passed.
MIN_TERRAFORM = (1, 6)


async def terraform_version(sh: Shell) -> tuple[int, ...] | None:
    """(major, minor, patch) of the terraform on PATH; None when unreadable.

    CHECKPOINT_DISABLE: `version` otherwise asks checkpoint-api.hashicorp.com
    whether it is outdated, which stalls this probe on a host without internet.
    """
    code, out = await sh.capture(Command(argv=("terraform", "version", "-json"),
                                         env={"CHECKPOINT_DISABLE": "1"}))
    if code != 0:
        return None
    try:
        raw = json.loads(out)["terraform_version"]
        return tuple(int(part) for part in raw.split("-")[0].split("."))
    except (ValueError, KeyError, TypeError, AttributeError):
        return None


async def _provisioner_sdk_error(env: Env, sh: Shell) -> str | None:
    """Check the interpreter Terraform will use for Registry and Gateway helpers."""
    path = _tfvars_path(env)
    configured = hcl.read_values(path.read_text()) if path.is_file() else {}
    python = os.environ.get("TF_VAR_registry_python_bin", "python3")
    if "registry_python_bin" in configured:
        try:
            python = json.loads(configured["registry_python_bin"])
        except ValueError:
            python = None
    if not isinstance(python, str) or not python:
        return "registry_python_bin 에 Python 실행 경로를 입력하십시오."
    code, out = await sh.capture(Command(
        argv=(python, "-c", "import boto3, botocore; print(botocore.__version__)"),
        cwd=env.tf_dir,
    ))
    sdk = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", out.strip())
    if code or not sdk or tuple(map(int, sdk.groups())) < (1, 43, 78):
        return (
            f"{python}: boto3 및 botocore >= 1.43.78 이 필요합니다. "
            "install.sh 로 실행하거나 registry_python_bin 에 지정한 환경에 "
            "'boto3>=1.43.78' 을 설치하십시오."
        )
    return None


async def tools_present(env: Env, sh: Shell) -> ProbeOutcome:
    # `command -v` is a shell builtin, so exec'ing it raises FileNotFoundError.
    # Resolve tool presence in-process instead of spawning anything.
    try:
        cli = envmod.container_cli()
    except ValueError as exc:
        return ProbeOutcome(State.PENDING, str(exc))
    missing = [t for t in ("terraform", "aws") if shutil.which(t) is None]
    if not shutil.which(cli):
        missing.append(cli if os.environ.get("CONTAINER_CLI") else "docker / finch / podman")
    if missing:
        return ProbeOutcome(State.PENDING, f"설치되지 않음: {', '.join(missing)}")
    version = await terraform_version(sh)
    if version is not None and version < MIN_TERRAFORM:
        return ProbeOutcome(
            State.PENDING,
            f"Terraform {'.'.join(map(str, version))} 입니다. 1.6 이상이 필요합니다 "
            "(macOS: brew install hashicorp/tap/terraform).",
        )
    sdk_error = await _provisioner_sdk_error(env, sh)
    if sdk_error:
        return ProbeOutcome(State.PENDING, sdk_error)
    code, out = await sh.capture(_aws(env, "sts", "get-caller-identity"))
    if code != 0:
        return ProbeOutcome(State.PENDING, f"AWS 자격증명 없음: {out.strip()[:200]}")
    return ProbeOutcome(State.DONE)


async def account_id(sh: Shell, env: Env | None = None) -> tuple[str | None, str]:
    """Return (account id, raw output). None means it could not be read.

    `env` is optional because the answer is the same in every region — it only
    picks the endpoint. Callers that have one pass it so a caller-supplied
    region is not contradicted here.
    """
    code, out = await sh.capture(
        Command(argv=("aws", "sts", "get-caller-identity",
                      "--query", "Account", "--output", "text",
                      "--region", resolve_region(env)))
    )
    if code != 0 or not out.strip():
        return None, out
    return out.strip().split()[0], out


async def state_backend(env: Env, sh: Shell) -> ProbeOutcome:
    # The bucket name embeds the account id. S3 rejects a wildcard at parameter
    # validation, so the id has to be resolved before the name can be built.
    project, _ = resolve_project(env)
    account, raw = await account_id(sh, env)
    if account is None:
        return ProbeOutcome(State.UNKNOWN, f"계정 ID 를 읽을 수 없습니다: {raw.strip()[:200]}")

    bucket = f"{project}-tfstate-{account}"
    # --expected-bucket-owner: HeadBucket answers 200 to any bucket the caller may
    # read, including one another account created under this predictable name and
    # opened with its bucket policy. Without the owner check that bucket read 완료,
    # backend.hcl pointed at it, and every state write (tfvars secrets included)
    # went to the other account. S3 answers 403 when the owner differs.
    bucket_code, bucket_out = await sh.capture(
        _aws(env, "s3api", "head-bucket", "--bucket", bucket,
             "--expected-bucket-owner", account)
    )
    if bucket_code != 0 and ("(403)" in bucket_out or "Forbidden" in bucket_out):
        return ProbeOutcome(
            State.UNKNOWN,
            f"{bucket} 이 이 계정({account}) 소유가 아니거나 읽을 권한이 없습니다. "
            "다른 계정의 버킷이면 이 이름으로는 배포할 수 없으니 설정 화면(s) Advanced 탭에서 "
            "`project` 접두사를 바꾸십시오.",
        )
    if bucket_code != 0:
        # head-bucket answers a bare "Not Found" with no error code, so absence
        # is recognised by _NOT_FOUND matching that string.
        return _classify_failure(bucket_out, "state 버킷이 없습니다")

    table_code, table_out = await sh.capture(
        _aws(env, "dynamodb", "describe-table", "--table-name", f"{project}-tflock")
    )
    if table_code != 0:
        return _classify_failure(table_out, "잠금 테이블이 없습니다")
    return ProbeOutcome(State.DONE)


async def backend_configured(env: Env, sh: Shell) -> ProbeOutcome:
    path = _backend_hcl_path(env)
    if not path.is_file():
        return ProbeOutcome(State.PENDING, "backend.hcl 이 없습니다")
    if not re.search(r"\d{12}", path.read_text()):
        return ProbeOutcome(State.PENDING, "backend.hcl 에 계정 ID 가 없습니다")
    return ProbeOutcome(State.DONE)


async def tfvars_complete(env: Env, sh: Shell) -> ProbeOutcome:
    path = _tfvars_path(env)
    if not path.is_file():
        return ProbeOutcome(State.PENDING, "terraform.tfvars 가 없습니다")
    present = hcl.read_values(path.read_text())
    needed = [
        v.name
        for v in hcl.read_variables(env.variables_path)
        if not v.has_default
    ]
    missing = [n for n in needed if not present.get(n, "").strip('"')]
    if missing:
        return ProbeOutcome(State.PENDING, f"비어 있음: {', '.join(missing)}")
    # Terraform refuses a plan with no certificate unless plain HTTP was accepted
    # (envs/standalone/main.tf, terraform_data.transport_security).
    if not present.get("certificate_arn", "").strip('"') and present.get("allow_insecure_http", "").strip() != "true":
        return ProbeOutcome(State.PENDING, "certificate_arn 이 비어 있음 (HTTP 데모는 allow_insecure_http = true)")
    return ProbeOutcome(State.DONE)


async def tf_initialised(env: Env, sh: Shell) -> ProbeOutcome:
    _, detail = resolve_project(env)
    # init installs modules before configuring the backend, so a run that failed
    # at the backend (Terraform 1.5 S3 backend + sso_session profile) left
    # .terraform/modules behind and this row read 완료. The backend state file
    # and providers only exist once init got past both.
    tf = env.tf_dir / ".terraform"
    if not ((tf / "terraform.tfstate").is_file() and (tf / "providers").is_dir()):
        return ProbeOutcome(State.PENDING, "terraform init 이 필요합니다")
    return ProbeOutcome(State.DONE, detail)


def first_apply_vars(env: Env) -> tuple[str, ...]:
    """`-var` flags of the first apply: 0 tasks, placeholder images.

    The placeholders are the variables.tf defaults, so the images step writing
    real URIs into tfvars does not make this probe report the first apply undone.

    The first_apply step applies with these same flags (steps.py). It used to
    pass only desired_count=0 and take the images from tfvars, so a tfvars still
    holding the previous deployment's URIs (destroy does not clear them) applied
    real images while this probe planned placeholders: the plan always showed the
    task definitions changing, the step read 대기 after every successful apply,
    and the images step behind it stayed blocked.
    """
    # build_plan calls this too, at startup: a missing variables.tf must not
    # take the app down, so it degrades to desired_count alone.
    variables = (
        hcl.read_variables(env.variables_path) if env.variables_path.is_file() else ()
    )
    defaults = {
        v.name: (v.default_literal or "").strip('"')
        for v in variables
        if v.name in ("server_image", "web_image")
    }
    out = ["-var", "desired_count=0"]
    for name in ("server_image", "web_image"):
        if defaults.get(name):
            out += ["-var", f"{name}={defaults[name]}"]
    return tuple(out)


async def first_apply_done(env: Env, sh: Shell) -> ProbeOutcome:
    project, detail = resolve_project(env)
    code, out = await sh.capture(_tf(env, "output", "-json", "ecr_repository_urls"))
    blocker = _undecidable(out)
    if blocker:
        return ProbeOutcome(State.UNKNOWN, f"판정 불가 ({blocker})")
    if code != 0 or not out.strip() or out.strip() in ("{}", "null"):
        return ProbeOutcome(State.PENDING, "ECR 리포지토리 output 이 비어 있습니다")
    # Parse rather than trust the text: a malformed body is "cannot tell", and an
    # empty map means the apply did not create the repositories.
    try:
        urls = json.loads(out)
    except ValueError:
        return ProbeOutcome(State.UNKNOWN, "terraform output 을 읽을 수 없습니다")
    if not urls:
        return ProbeOutcome(State.PENDING, "ECR 리포지토리 output 이 비어 있습니다")

    # Once the services run with tasks, the second apply has converged the
    # stack and the first one necessarily finished; the plan below would only
    # report desired_count 1 -> 0 and flip this row back to 대기.
    svc_code, svc_out = await sh.capture(
        _aws(env, "ecs", "describe-services",
             "--cluster", f"{project}-cluster", "--services", "server", "web",
             "--query", "services[].desiredCount", "--output", "text")
    )
    if svc_code == 0 and svc_out.split() and all(
        n.isdigit() and int(n) >= 1 for n in svc_out.split()
    ):
        return ProbeOutcome(State.DONE, detail)

    # ECR existing is not proof the apply finished. A real run failed on the NAT
    # gateway (EIP quota) AFTER creating the repositories, and this probe reported
    # 완료 for an apply that errored — 96 resources in, ~40 still missing. Terraform
    # itself knows: a converged state produces an empty plan.
    #
    # Planned with the same variables the first apply used (0 tasks, placeholder
    # images). Without them the plan always wants desired_count 0 -> 1 and, after
    # the images step, a new task definition — so a finished first apply read
    # 대기 forever on a real run.
    #
    # -lock=false: this plan is only read, never applied, and with the lock it
    # held the state for tens of seconds — a destroy started meanwhile failed
    # with "Error acquiring the state lock".
    plan_code, plan_out = await sh.capture(
        _tf(env, "plan", "-detailed-exitcode", "-input=false", "-lock=false",
            "-no-color", *first_apply_vars(env))
    )
    # -detailed-exitcode: 0 = no changes, 2 = changes pending, 1 = plan error.
    if plan_code == 2:
        summary = next((l.strip() for l in plan_out.splitlines() if l.strip().startswith("Plan:")), "")
        return ProbeOutcome(
            State.PENDING, f"apply 가 끝나지 않았습니다 (남은 변경: {summary or '있음'})"
        )
    if plan_code not in (0, 2):
        blocker = _undecidable(plan_out)
        note = f" ({blocker})" if blocker else ""
        return ProbeOutcome(State.UNKNOWN, f"plan 을 확인할 수 없습니다{note}")
    return ProbeOutcome(State.DONE, detail)


async def images_pushed(env: Env, sh: Shell) -> ProbeOutcome:
    project, _ = resolve_project(env)
    for repo in ("server", "web"):
        code, out = await sh.capture(
            _aws(env, "ecr", "describe-images", "--repository-name", f"{project}/{repo}")
        )
        if code != 0:
            return _classify_failure(out, f"{repo} 리포지토리가 없습니다")
        # A repository that exists but holds nothing returns exit 0 with
        # {"imageDetails": []} — verified against real ECR. Trusting the exit
        # code alone reports DONE when nothing was ever pushed.
        try:
            details = json.loads(out).get("imageDetails", [])
        except ValueError:
            return ProbeOutcome(State.UNKNOWN, f"{repo}: describe-images 응답을 읽을 수 없습니다")
        if not details:
            return ProbeOutcome(State.PENDING, f"{repo} 이미지가 없습니다")
    return ProbeOutcome(State.DONE)


async def services_running(env: Env, sh: Shell) -> ProbeOutcome:
    project, _ = resolve_project(env)
    code, out = await sh.capture(
        _aws(env, "ecs", "describe-services",
             "--cluster", f"{project}-cluster", "--services", "server", "web")
    )
    if code != 0:
        return _classify_failure(out, "ECS 서비스를 찾을 수 없습니다")
    try:
        services = json.loads(out)["services"]
    except (ValueError, KeyError):
        return ProbeOutcome(State.UNKNOWN, "describe-services 응답을 읽을 수 없습니다")
    if not services:
        return ProbeOutcome(State.PENDING, "ECS 서비스가 없습니다")
    for svc in services:
        if svc.get("desiredCount", 0) < 1:
            return ProbeOutcome(State.PENDING, "서비스가 park 상태입니다 (desired_count=0)")
        if svc.get("runningCount", 0) < 1:
            return ProbeOutcome(State.PENDING, "태스크가 아직 뜨지 않았습니다")
    return ProbeOutcome(State.DONE)


async def memory_created(env: Env, sh: Shell) -> ProbeOutcome:
    code, out = await sh.capture(
        _aws(env, "bedrock-agentcore-control", "list-memories",
             "--query", f"memories[?starts_with(id, '{MEMORY_NAME}-')].id", "--output", "text")
    )
    blocker = _undecidable(out)
    if blocker:
        return ProbeOutcome(State.UNKNOWN, f"판정 불가 ({blocker})")
    if code != 0:
        return ProbeOutcome(State.UNKNOWN, out.strip()[:200])
    if not out.strip():
        return ProbeOutcome(State.PENDING, "AgentCore Memory 가 없습니다")
    return ProbeOutcome(State.DONE, out.strip())



async def local_env_filled(env: Env, sh: Shell) -> ProbeOutcome:
    from installer.core.env import REPO_ROOT

    checks = {
        REPO_ROOT / "server" / ".env": ("AGENT_REGISTRY_ID", "COGNITO_USER_POOL_ID"),
        REPO_ROOT / "agent-runtime" / ".env": ("MEMORY_ID",),
    }
    for path, keys in checks.items():
        if not path.is_file():
            return ProbeOutcome(State.PENDING, f"{path.name} 이 없습니다")
        text = path.read_text()
        for key in keys:
            if not re.search(rf"^{key}=.+$", text, re.M):
                return ProbeOutcome(State.PENDING, f"{path.name}: {key} 가 비어 있습니다")
    return ProbeOutcome(State.DONE)


async def transaction_search_enabled(env: Env, sh: Shell) -> ProbeOutcome:
    # Spans are exported once the trace destination is CloudWatch Logs and that
    # change is ACTIVE. The previous check read `IndexingRuleUpdates` /
    # `RuleStatus` from get-indexing-rules, neither of which the API returns, so
    # this row could never reach 완료 on a real account.
    code, out = await sh.capture(_aws(env, "xray", "get-trace-segment-destination"))
    if code != 0:
        return _classify_failure(out, "Transaction Search 상태를 확인할 수 없습니다")
    try:
        body = json.loads(out)
    except ValueError:
        return ProbeOutcome(State.UNKNOWN, "get-trace-segment-destination 응답을 읽을 수 없습니다")

    destination, status = body.get("Destination"), body.get("Status")
    if destination == "CloudWatchLogs" and status == "ACTIVE":
        return ProbeOutcome(State.DONE)
    if destination == "CloudWatchLogs":
        return ProbeOutcome(State.PENDING, f"활성화 중입니다 (Status: {status}). 잠시 후 r 로 재점검하세요.")

    return ProbeOutcome(
        State.PENDING,
        "Transaction Search 를 켜야 trace 패널이 작동합니다. Enter 로 실행하면 로그 리소스 정책을 두고\n"
        "스팬 목적지를 CloudWatch Logs 로 바꿉니다 (샘플링 10%, 수집 스팬 수만큼 과금).\n"
        f"터미널에서 직접: sh installer/scripts/enable_transaction_search.sh {resolve_region(env)}"
    )


# Service Quotas codes for the limits a first apply runs into on a shared
# account. Defaults are AWS's, used when the quota cannot be read.
_VPC_QUOTA = ("vpc", "L-F678F1CE", 5)
_NAT_PER_AZ_QUOTA = ("vpc", "L-FE5A380F", 5)


def _azs(env: Env) -> list[str]:
    """`azs` from tfvars, else the default variables.tf declares."""
    path = _tfvars_path(env)
    raw = ""
    if path.is_file():
        raw = hcl.read_values(path.read_text()).get("azs", "")
    if not raw:
        for var in hcl.read_variables(env.variables_path):
            if var.name == "azs":
                raw = var.default_literal or ""
    return re.findall(r'"([^"]+)"', raw)


async def _quota(env: Env, sh: Shell, quota: tuple[str, str, int]) -> int:
    service, code_, default = quota
    code, out = await sh.capture(_aws(
        env, "service-quotas", "get-service-quota", "--service-code", service,
        "--quota-code", code_, "--query", "Quota.Value", "--output", "text",
    ))
    try:
        return int(float(out.strip())) if code == 0 else default
    except ValueError:
        return default


async def _json(env: Env, sh: Shell, *args: str) -> dict | None:
    code, out = await sh.capture(_aws(env, *args, "--output", "json"))
    if code != 0:
        return None
    try:
        return json.loads(out)
    except ValueError:
        return None


async def network_capacity(env: Env, sh: Shell) -> ProbeOutcome:
    """Room for the stack's VPC, its NAT gateway and that gateway's EIP.

    A first apply on a shared account (2026-10-18, us-west-2) failed three
    times in a row, each after minutes: AddressLimitExceeded (EIPs were 6 of 5),
    then NatGatewayLimitExceeded (all five NATs of the region sat in the first
    AZ, where the module puts its NAT), and changing `azs` afterwards stuck for
    twenty minutes on the ALB's network interfaces in the old subnets. All three
    are knowable before anything is created.
    """
    project, _ = resolve_project(env)
    vpcs = await _json(env, sh, "ec2", "describe-vpcs")
    if vpcs is None:
        return ProbeOutcome(State.UNKNOWN, "VPC 목록을 읽을 수 없습니다")
    ours = [v for v in vpcs.get("Vpcs", [])
            if any(t.get("Key") == "Name" and t.get("Value") == f"{project}-vpc" for t in v.get("Tags") or [])]
    if ours:
        # The network exists; its limits were met when it was made.
        return ProbeOutcome(State.DONE)

    problems: list[str] = []
    vpc_quota = await _quota(env, sh, _VPC_QUOTA)
    if len(vpcs.get("Vpcs", [])) >= vpc_quota:
        problems.append(f"VPC 가 한도에 찼습니다 ({len(vpcs['Vpcs'])}/{vpc_quota}). 쓰지 않는 VPC 를 지우거나 한도(L-F678F1CE) 증설을 요청하세요.")

    attrs = await _json(env, sh, "ec2", "describe-account-attributes", "--attribute-names", "vpc-max-elastic-ips")
    addresses = await _json(env, sh, "ec2", "describe-addresses")
    if attrs is not None and addresses is not None:
        try:
            eip_max = int(attrs["AccountAttributes"][0]["AttributeValues"][0]["AttributeValue"])
        except (KeyError, IndexError, ValueError):
            eip_max = 5
        used = len(addresses.get("Addresses", []))
        # Read from EC2, not Service Quotas: an approved increase shows in
        # Service Quotas while EC2 still enforces the old value.
        if used >= eip_max:
            problems.append(f"Elastic IP 가 한도에 찼습니다 ({used}/{eip_max}). NAT 게이트웨이에 1개가 필요합니다.")

    azs = _azs(env)
    nats = await _json(env, sh, "ec2", "describe-nat-gateways", "--filter", "Name=state,Values=pending,available")
    subnets = await _json(env, sh, "ec2", "describe-subnets")
    if azs and nats is not None and subnets is not None:
        az_of = {s["SubnetId"]: s["AvailabilityZone"] for s in subnets.get("Subnets", [])}
        per_az: dict[str, int] = {}
        for nat in nats.get("NatGateways", []):
            az = az_of.get(nat.get("SubnetId", ""), "")
            per_az[az] = per_az.get(az, 0) + 1
        nat_quota = await _quota(env, sh, _NAT_PER_AZ_QUOTA)
        if per_az.get(azs[0], 0) >= nat_quota:
            # Reordering is enough when the other listed AZ has room; else a
            # region AZ that does, kept beside the one already listed.
            others = sorted({s["AvailabilityZone"] for s in subnets.get("Subnets", [])} - set(azs))
            roomy = [az for az in azs[1:] + others if per_az.get(az, 0) < nat_quota]
            hint = ""
            if roomy:
                pair = azs[1] if roomy[0] != azs[1] and len(azs) > 1 else azs[0]
                hint = f' 예: azs = ["{roomy[0]}", "{pair}"]'
            problems.append(
                f"NAT 게이트웨이는 azs 의 첫 AZ({azs[0]})에 만들어지는데, 그 AZ 가 한도에 찼습니다 "
                f"({per_az.get(azs[0], 0)}/{nat_quota}). 첫 apply 전에 azs 의 순서나 AZ 를 바꾸세요.{hint}"
            )

    if problems:
        return ProbeOutcome(State.PENDING, "\n".join(problems))
    return ProbeOutcome(State.DONE)
