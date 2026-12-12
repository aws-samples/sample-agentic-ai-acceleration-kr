"""LLM endpoints, stored as AgentCore Identity API key credential providers.

There is no table: the credential provider holds the key (in the Secrets
Manager secret AgentCore creates for it), and its tags hold everything else —
the provider kind, the URL, the API format and the suggested models. Tag values
allow only `[a-zA-Z0-9 ._:/=+@-]`, which is why the URL refuses query strings
and the model list is space-separated.

Every provider this service creates is named `<PLATFORM>-llm-<name>`. The IAM
grants (server: manage; harness and team roles: read) are scoped to that prefix,
so a harness can read the keys an admin registered here and no other key in the
account's token vault.
"""
import logging
import threading
import time
from typing import Any, Dict, List, Optional

import boto3
from botocore.config import Config as BotoConfig
from botocore.exceptions import ClientError

from core.config import AWS_REGION, PLATFORM
from models.llm_endpoint import (
    PROVIDER_OPENAI,
    PROVIDERS,
    CreateLlmEndpointRequest,
    LlmEndpoint,
)

logger = logging.getLogger(__name__)

_PURPOSE = "llm-endpoint"
_CACHE_SECONDS = 60.0
_BOTO_CONFIG = BotoConfig(retries={"max_attempts": 3, "mode": "standard"})


def provider_prefix(platform: str = PLATFORM) -> str:
    return f"{platform}-llm-"


def _iso(value: Any) -> Optional[str]:
    if value is None:
        return None
    return value.isoformat() if hasattr(value, "isoformat") else str(value)


class LlmEndpointNotFound(ValueError):
    pass


class LlmEndpointService:
    def __init__(self, region: Optional[str] = None, platform: str = PLATFORM, control=None):
        self.region = region or AWS_REGION
        self.platform = platform
        self._control = control
        self._lock = threading.Lock()
        self._cache: Optional[tuple] = None  # (read at, [LlmEndpoint])

    @property
    def control(self):
        if self._control is None:
            with self._lock:
                if self._control is None:
                    self._control = boto3.client(
                        "bedrock-agentcore-control", region_name=self.region, config=_BOTO_CONFIG
                    )
        return self._control

    @property
    def prefix(self) -> str:
        return provider_prefix(self.platform)

    def _provider_name(self, name: str) -> str:
        return f"{self.prefix}{name}"

    # ── read ───────────────────────────────────────────────────────────────
    def _from_provider(self, summary: Dict[str, Any]) -> Optional[LlmEndpoint]:
        """An endpoint from a credential provider and its tags, or None when
        the provider is not one of ours (wrong Platform/Purpose, or the tags
        were edited into something this server cannot use)."""
        arn = summary.get("credentialProviderArn") or ""
        try:
            tags = self.control.list_tags_for_resource(resourceArn=arn).get("tags") or {}
        except ClientError as exc:
            logger.warning("Could not read the tags of %s: %s", arn, exc)
            return None
        if tags.get("Platform") != self.platform or tags.get("Purpose") != _PURPOSE:
            return None
        provider = tags.get("Provider")
        api_base = tags.get("ApiBase")
        if provider not in PROVIDERS or not api_base:
            return None
        return LlmEndpoint(
            name=summary["name"][len(self.prefix):],
            provider=provider,
            api_base=api_base,
            api_format=tags.get("ApiFormat") or None,
            models=(tags.get("Models") or "").split(),
            credential_provider_arn=arn,
            created_at=_iso(summary.get("createdTime")),
        )

    def list(self, fresh: bool = False) -> List[LlmEndpoint]:
        hit = self._cache
        if not fresh and hit and time.monotonic() - hit[0] < _CACHE_SECONDS:
            return list(hit[1])
        endpoints: List[LlmEndpoint] = []
        token = None
        while True:
            params: Dict[str, Any] = {"maxResults": 100}
            if token:
                params["nextToken"] = token
            resp = self.control.list_api_key_credential_providers(**params)
            for summary in resp.get("credentialProviders") or []:
                if not str(summary.get("name", "")).startswith(self.prefix):
                    continue
                endpoint = self._from_provider(summary)
                if endpoint:
                    endpoints.append(endpoint)
            token = resp.get("nextToken")
            if not token:
                break
        endpoints.sort(key=lambda e: e.name)
        self._cache = (time.monotonic(), endpoints)
        return list(endpoints)

    def get(self, name: str) -> LlmEndpoint:
        for endpoint in self.list():
            if endpoint.name == name:
                return endpoint
        # A just-created endpoint may be newer than the cache.
        for endpoint in self.list(fresh=True):
            if endpoint.name == name:
                return endpoint
        raise LlmEndpointNotFound(f"LLM endpoint {name} is not registered")

    def by_key_arn(self, arn: Optional[str]) -> Optional[LlmEndpoint]:
        if not arn:
            return None
        for endpoint in self.list():
            if endpoint.credential_provider_arn == arn:
                return endpoint
        return None

    # ── write ──────────────────────────────────────────────────────────────
    def create(self, req: CreateLlmEndpointRequest) -> LlmEndpoint:
        tags = {
            "Platform": self.platform,
            "Purpose": _PURPOSE,
            "Provider": req.provider,
            "ApiBase": req.api_base,
        }
        if req.provider == PROVIDER_OPENAI:
            # The harness default is `responses`; most gateways serve only
            # chat completions, so default to the one that works more often.
            tags["ApiFormat"] = req.api_format or "chat_completions"
        if req.models:
            tags["Models"] = " ".join(req.models)
        try:
            resp = self.control.create_api_key_credential_provider(
                name=self._provider_name(req.name), apiKey=req.api_key, tags=tags
            )
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "")
            if code in ("ConflictException", "ValidationException") and "exist" in str(exc).lower():
                raise ValueError(f"이미 같은 이름의 엔드포인트가 있습니다: {req.name}") from exc
            raise
        self._cache = None
        return LlmEndpoint(
            name=req.name,
            provider=req.provider,
            api_base=req.api_base,
            api_format=tags.get("ApiFormat"),
            models=list(req.models),
            credential_provider_arn=resp.get("credentialProviderArn", ""),
        )

    def delete(self, name: str) -> None:
        self.get(name)  # only ours: refuses names outside the prefix and tags
        self.control.delete_api_key_credential_provider(name=self._provider_name(name))
        self._cache = None
