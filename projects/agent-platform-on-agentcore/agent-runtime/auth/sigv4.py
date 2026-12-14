"""게이트웨이(AWS_IAM)를 SigV4로 호출하기 위한 httpx2 클라이언트 팩토리.

mcp 2.x 전송은 httpx2 위에서 돈다 — 훅과 클라이언트 모두 httpx2 것이어야 한다.

harness(server/mcp_core/app_session.py)와 같은 패턴이다. runtime은 실행 역할의
자격증명으로 게이트웨이 MCP 엔드포인트에 서명한다 — bearer 토큰을 대체한다.
"""
from __future__ import annotations
import re
from typing import Callable, Optional
from urllib.parse import urlsplit

AGENTCORE_SERVICE = "bedrock-agentcore"
_GATEWAY_HOST = re.compile(r"[a-z0-9-]+\.gateway\.bedrock-agentcore\.([a-z0-9-]+)\.amazonaws\.com(?:\.cn)?")


def gateway_region(url: str) -> Optional[str]:
    try:
        parsed = urlsplit(url)
        if (parsed.scheme != "https" or parsed.username is not None or parsed.password is not None
                or parsed.port not in (None, 443)):
            return None
        host = _GATEWAY_HOST.fullmatch(parsed.hostname or "")
        return host.group(1) if host else None
    except ValueError:
        return None


def sigv4_httpx_client_factory(url: str) -> Optional[Callable]:
    region = gateway_region(url)
    if not region:
        return None

    import boto3
    import httpx2
    from botocore.auth import SigV4Auth
    from botocore.awsrequest import AWSRequest

    credentials = boto3.Session().get_credentials()
    if credentials is None:
        raise RuntimeError(
            "AWS_IAM 게이트웨이는 SigV4가 필요하지만 AWS 자격증명을 찾을 수 없습니다."
        )

    class _SigV4(httpx2.Auth):
        requires_request_body = True

        def auth_flow(self, request):
            aws_request = AWSRequest(
                method=request.method,
                url=str(request.url),
                data=request.content or b"",
                headers={
                    k: v
                    for k, v in request.headers.items()
                    if k.lower() not in ("authorization", "connection", "host")
                },
            )
            SigV4Auth(
                credentials.get_frozen_credentials(), AGENTCORE_SERVICE, region
            ).add_auth(aws_request)
            for key, value in aws_request.headers.items():
                request.headers[key] = value
            yield request

    def factory(headers=None, timeout=None, auth=None):
        return httpx2.AsyncClient(
            headers=headers,
            auth=_SigV4(),
            timeout=timeout or httpx2.Timeout(120.0),
            follow_redirects=False,
        )

    return factory
