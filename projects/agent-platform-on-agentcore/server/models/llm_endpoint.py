"""LLM endpoints: model backends outside Bedrock that a harness can call.

An endpoint is a LiteLLM proxy, an LLM gateway, or any OpenAI-compatible API.
The harness reaches it through `liteLlmModelConfig` or `openAiModelConfig`,
which take the endpoint URL (`apiBase`) and the ARN of an API key held in
AgentCore Identity (`apiKeyArn`). The harness fetches the key at invocation
time as its execution role, so neither this server's callers nor the agent ever
see it.

Only an admin registers one. A composer then names the endpoint, never a URL:
the harness sends the key to whatever `apiBase` says, so letting a request
carry its own URL would let anyone ship the stored key to a host of their
choosing (AgentCore harness docs, "Model configuration parameters").
"""
import re
from typing import List, Optional

from pydantic import BaseModel, field_validator

# `liteLlmModelConfig`: any LiteLLM provider-prefixed model id; `apiBase` points
# it at a proxy or gateway. `openAiModelConfig`: an OpenAI-compatible API.
PROVIDER_LITELLM = "litellm"
PROVIDER_OPENAI = "openai"
PROVIDERS = (PROVIDER_LITELLM, PROVIDER_OPENAI)

# `openAiModelConfig.apiFormat`. The harness defaults to `responses`, which many
# gateways do not serve, so the endpoint records which one it speaks.
API_FORMATS = ("chat_completions", "responses")

# Endpoint names become part of the credential provider name, so they keep to
# what that name allows and stay short enough for the platform prefix.
_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,38}[a-z0-9]$")

# The URL is stored as a tag value, which allows only these characters (no `?`,
# `&` or `#`). A gateway base URL is a scheme, a host, an optional port and a path.
# https only: every model call carries the stored API key to this address.
_URL_RE = re.compile(r"^https://[A-Za-z0-9.\-]+(:[0-9]{1,5})?(/[A-Za-z0-9._\-/]*)?$")

# Model ids an endpoint advertises, space-separated in one tag value.
_MODEL_RE = re.compile(r"^[A-Za-z0-9._:/@=+\-]{1,200}$")


class LlmEndpoint(BaseModel):
    name: str
    provider: str
    api_base: str
    api_format: Optional[str] = None
    # Suggested model ids. Empty = the composer types one.
    models: List[str] = []
    credential_provider_arn: str
    created_at: Optional[str] = None


class CreateLlmEndpointRequest(BaseModel):
    name: str
    provider: str = PROVIDER_LITELLM
    api_base: str
    api_key: str
    api_format: Optional[str] = None
    models: List[str] = []

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        v = (v or "").strip().lower()
        if not _NAME_RE.match(v):
            raise ValueError("이름은 영문 소문자·숫자·하이픈 3~40자여야 합니다")
        return v

    @field_validator("provider")
    @classmethod
    def _provider(cls, v: str) -> str:
        if v not in PROVIDERS:
            raise ValueError(f"provider must be one of {', '.join(PROVIDERS)}")
        return v

    @field_validator("api_base")
    @classmethod
    def _api_base(cls, v: str) -> str:
        v = (v or "").strip().rstrip("/")
        if not _URL_RE.match(v):
            raise ValueError("주소는 https://호스트[:포트][/경로] 형식이어야 하며 쿼리 문자열은 쓸 수 없습니다")
        return v

    @field_validator("api_key")
    @classmethod
    def _api_key(cls, v: str) -> str:
        v = (v or "").strip()
        if not v or len(v) > 4096:
            raise ValueError("API 키를 입력하세요")
        return v

    @field_validator("api_format")
    @classmethod
    def _api_format(cls, v: Optional[str]) -> Optional[str]:
        if v in (None, ""):
            return None
        if v not in API_FORMATS:
            raise ValueError(f"api_format must be one of {', '.join(API_FORMATS)}")
        return v

    @field_validator("models")
    @classmethod
    def _models(cls, v: List[str]) -> List[str]:
        out: List[str] = []
        for m in v or []:
            m = (m or "").strip()
            if not m:
                continue
            if not _MODEL_RE.match(m):
                raise ValueError(f"모델 ID에 쓸 수 없는 문자가 있습니다: {m}")
            if m not in out:
                out.append(m)
        if sum(len(m) + 1 for m in out) > 256:
            raise ValueError("모델 목록이 너무 깁니다 (모두 합쳐 256자 이하)")
        return out
