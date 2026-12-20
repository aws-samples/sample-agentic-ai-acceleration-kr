"""The settings model: load, validate and persist every Terraform variable.

Validation happens here rather than at apply time because apply failures arrive
minutes later, after resources exist. Cognito's password policy in particular is
cheap to check now and expensive to discover then.
"""
from __future__ import annotations

import ipaddress
import json
import re
from dataclasses import dataclass
from pathlib import Path

from installer.core import files, hcl
from installer.core.env import Env
from installer.core.runner import Command

_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

# Output names the .env files are filled from.
DERIVED_OUTPUTS = (
    "alb_url", "cognito_user_pool_id", "cognito_client_id", "agent_registry_id",
    "artifacts_bucket", "artifacts_table", "skills_bucket", "knowledge_bucket",
    "knowledge_table", "kb_service_role_arn", "kb_gateway_role_arn",
    "harness_execution_role_arn", "mcp_gateway_url", "cluster_name",
    "ecr_repository_urls", "usage_table_name", "guardrail_id", "guardrail_version",
    # writes._RUNTIME_KEYS maps this to EXECUTION_ROLE; it was missing here, so
    # derived() never returned it and .env kept the commented-out template line.
    "agent_runtime_role_arn", "identity_gate_server_env",
)


@dataclass(frozen=True)
class Field:
    variable: hcl.TfVariable
    value: str
    tab: str


def _tfvars_path(env: Env) -> Path:
    return env.tfvars_path


def _unquote(literal: str) -> str:
    literal = literal.strip()
    if literal.startswith('"') and literal.endswith('"'):
        return literal[1:-1].replace('\\"', '"').replace("\\\\", "\\")
    if literal.startswith("["):
        return ", ".join(re.findall(r'"([^"]*)"', literal))
    return literal


def load_fields(env: Env) -> tuple[Field, ...]:
    path = _tfvars_path(env)
    current = hcl.read_values(path.read_text()) if path.is_file() else {}
    out = []
    for variable in hcl.read_variables(env.variables_path):
        literal = current.get(variable.name, variable.default_literal or "")
        out.append(
            Field(
                variable=variable,
                value=_unquote(literal),
                tab="required" if variable.required else "advanced",
            )
        )
    return tuple(out)


def validate(variable: hcl.TfVariable, raw: str) -> str | None:
    """Return an error/warning message, or None when the value is fine."""
    raw = raw.strip()

    if not raw:
        if not variable.has_default:
            return "필수 값입니다."
        return None

    if variable.name.endswith("_email"):
        return None if _EMAIL.match(raw) else "이메일 형식이 아닙니다."

    if variable.sensitive and variable.name.endswith("password"):
        return _password_error(raw)

    if variable.type == "number":
        try:
            number(raw)
        except ValueError:
            return "숫자여야 합니다."
        return None

    if variable.type == "bool":
        return None if raw in ("true", "false") else "true 또는 false 여야 합니다."

    if variable.type.startswith("map("):
        if raw.startswith("{") or all("=" in p for p in re.split(r"[\n,]", raw) if p.strip()):
            return None
        return "`{ key = \"value\" }` 형태의 HCL 또는 `key = value, key2 = value2` 로 입력합니다."

    if variable.name.endswith("_cidrs"):
        items = [p.strip() for p in re.split(r"[\n,]", raw) if p.strip()]
        for item in items:
            try:
                if "/" not in item:
                    raise ValueError(item)
                ipaddress.ip_network(item, strict=False)
            except ValueError:
                return f"`{item}` 은 CIDR 형식이 아닙니다 (예: 203.0.113.0/24)."
        return None

    if variable.name == "azs":
        items = [p for p in re.split(r"[\n,]", raw) if p.strip()]
        if len(items) != 2:
            return "ALB 는 두 개의 AZ 를 요구합니다 (쉼표로 구분)."
        return None

    return None


def number(raw: str) -> int | float:
    """A Terraform number: whole when it reads as one (2000 stays 2000, not
    2000.0), a fraction otherwise (a threshold of 0.7)."""
    raw = raw.strip()
    try:
        return int(raw)
    except ValueError:
        value = float(raw)
        if value != value or value in (float("inf"), float("-inf")):
            raise ValueError(raw)
        return value


def cross_errors(edits: dict[str, str]) -> list[str]:
    """Rules that span two fields. Terraform enforces the same ones at plan time
    (envs/standalone/main.tf, terraform_data.transport_security); saying so here
    saves the wait."""
    out = []
    if "certificate_arn" in edits and not edits["certificate_arn"].strip():
        if edits.get("allow_insecure_http", "").strip().lower() != "true":
            out.append(
                "certificate_arn: 인증서가 없으면 평문 HTTP 로 배포됩니다. ACM 인증서 ARN 을 넣거나, "
                "신뢰하는 망의 데모라면 allow_insecure_http 를 true 로 두세요."
            )
    return out


def _password_error(raw: str) -> str | None:
    """The pool's policy (modules/cognito): 8+ chars with upper, lower and digit.

    `require_symbols = false` there, so a symbol is not demanded here either —
    demanding one blocked saving a password Cognito would have accepted.
    """
    if len(raw) < 8:
        return "8자 이상이어야 합니다 (Cognito 정책)."
    checks = (
        (r"[a-z]", "소문자"),
        (r"[A-Z]", "대문자"),
        (r"\d", "숫자"),
    )
    missing = [label for pattern, label in checks if not re.search(pattern, raw)]
    if missing:
        return f"{', '.join(missing)}가 필요합니다 (Cognito 정책)."
    return None


def save(env: Env, edits: dict[str, str]) -> files.WriteResult:
    variables = {v.name: v for v in hcl.read_variables(env.variables_path)}
    updates = {}
    for name, raw in edits.items():
        if name not in variables:
            continue
        var_type = variables[name].type
        # Convert string values to proper Python types for render_value
        if var_type == "bool":
            value = raw.lower() in ("true", "1", "yes")
        elif var_type == "number":
            value = number(raw)
        else:
            value = raw
        updates[name] = hcl.render_value(value, var_type)
    return files.set_keys(_tfvars_path(env), updates, style="hcl")


def reset_after_destroy(env: Env) -> files.WriteResult | None:
    """Clear what a finished destroy left stale in tfvars. None if nothing was.

    - server_image / web_image are removed, not emptied: they name images in ECR
      repositories the destroy deleted. Left in place, the next install's first
      apply used them, and an emptied value fails the apply outright.
    - allow_destroy goes back to false, or the next install would create its
      tables without deletion protection.
    """
    path = _tfvars_path(env)
    if not path.is_file():
        return None
    before = path.read_text()
    text = before
    for name in ("server_image", "web_image"):
        text = hcl.remove_var(text, name)
    if "allow_destroy" in hcl.read_values(text):
        text = hcl.set_var(text, "allow_destroy", hcl.render_value(False, "bool"))
    if text == before:
        return None
    return files.write_secret_file(path, text)


async def derived(env: Env, sh) -> dict[str, str]:
    """Read every Terraform output the .env files are built from."""
    code, out = await sh.capture(
        Command(argv=("terraform", f"-chdir={env.tf_dir}", "output", "-json"))
    )
    if code != 0:
        return {}
    try:
        parsed = json.loads(out)
    except ValueError:
        return {}
    result = {}
    for name in DERIVED_OUTPUTS:
        if name in parsed:
            value = parsed[name].get("value")
            result[name] = value if isinstance(value, str) else json.dumps(value)
    return result
