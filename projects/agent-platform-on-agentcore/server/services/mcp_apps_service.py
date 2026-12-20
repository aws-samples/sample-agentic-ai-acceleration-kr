"""레지스트리 레코드를 MCP 엔드포인트로 해석하고 릴레이한다.

엔드포인트 해석을 harness_service와 같은 방식(descriptor의 server.remotes[].url)으로
맞춘다 — 두 곳이 다른 규칙을 쓰면 에이전트가 붙는 서버와 앱이 붙는 서버가 갈라진다.
"""
import hashlib
import json
import logging
import threading
import time
from contextlib import contextmanager
from typing import Any, Dict, Iterator, List, Optional

from botocore.exceptions import ClientError

from mcp_core.app_session import (
    UiResourcePayload,
    _host_and_path,
    _is_agentcore_gateway_url,
    _signing_region,
    parse_resource_result,
)
from mcp_core.ui_meta import resource_uri_of
from models.registry import DESCRIPTOR_MCP
from services.harness_service import HarnessService, _mcp_url, _tool_name
from services.registry_service import RegistryService, gateway_arn_of
from services.team_access import can_see, team_of, visibility_known

logger = logging.getLogger(__name__)

# AgentCore 게이트웨이가 타깃 이름을 툴 이름에 붙일 때 쓰는 구분자.
_GATEWAY_TOOL_SEPARATOR = "___"

# Discovery runs during the live SSE turn; bound the complete MCP handshake and listing.
_LIST_TOOLS_TIMEOUT_SECONDS = 10.0


def _prefix_free(called: str, tool_names, server: Optional[str] = None) -> Optional[str]:
    """The server's own name for a tool the agent called, or None.

    Whatever sits between the agent and the server renames its tools: an AgentCore
    gateway calls them `<target>___<tool>`, and a harness that attaches the server
    directly (`remote_mcp`) calls them `<server>_<tool>` (measured 2026-12-06 with
    the public Excalidraw and draw.io servers: `excalidraw_create_view`). The
    server knows neither form.

    An exact name wins, then the gateway form. The harness form has no separator
    of its own, so only one prefix is taken off: `server`, the name the harness
    gives this record's tool (`harness_service._tool_name` of the record name).
    Any other `<something>_<tool>` is not this server's tool — matching on the
    suffix alone would let one name stand for another server's tool.
    """
    names = [n for n in tool_names if n]
    if called in names:
        return called
    if _GATEWAY_TOOL_SEPARATOR in called:
        bare = called.split(_GATEWAY_TOOL_SEPARATOR, 1)[1]
        if bare in names:
            return bare
    if server and called.startswith(server + "_"):
        bare = called[len(server) + 1 :]
        if bare in names:
            return bare
    return None


def gateway_mcp_url(gateway_arn: str) -> Optional[str]:
    """게이트웨이 ARN에서 MCP 엔드포인트를 조합한다.

    형식이 결정적이다:
      arn:aws:bedrock-agentcore:{region}:{acct}:gateway/{id}
      -> https://{id}.gateway.bedrock-agentcore.{region}.amazonaws.com/mcp

    게이트웨이에서 자동 등록된 레코드는 remotes[].url 을 갖지만, 손으로 등록한 것은
    gatewayArn 만 있을 수 있다. 그런 레코드도 검사할 수 있어야 한다 — UI 가 이미
    "ARN으로 조합됩니다" 라고 말하고 있었고, 실제로 조합하는 곳이 여기다.

    형식이 어긋나면 None. GetGateway 로 확인하지 않는 이유는 이 값을 쓰는 경로가
    곧 세션을 열기 때문이다 — 조합이 틀렸다면 연결이 실패하면서 드러난다.
    """
    parts = gateway_arn.split(":")
    if len(parts) < 6 or not parts[5].startswith("gateway/"):
        return None
    region = parts[3]
    gateway_id = parts[5].split("/", 1)[1]
    if not region or not gateway_id:
        return None
    return f"https://{gateway_id}.gateway.bedrock-agentcore.{region}.amazonaws.com/mcp"


# AgentCore 게이트웨이 MCP 엔드포인트의 호스트 표식. 이 호스트는 항상 `/mcp` 로 끝난다.
_GATEWAY_HOST_MARKER = ".gateway.bedrock-agentcore."


def _normalize_gateway_endpoint(url: str) -> str:
    """게이트웨이 URL 의 `/mcp` 경로를 보장한다.

    자동 등록은 AWS 가 보고한 gatewayUrl 을 그대로 저장하는데, 어떤 게이트웨이는 그
    값에 `/mcp` 경로가 없다 (실측: bap-gateway). bare 호스트는 JSON-RPC 가 아닌 AWS
    에러 envelope 를 돌려주고, MCP SDK 는 그걸 파싱하지 못하면 예외가 아니라 hang 한다.
    게이트웨이 엔드포인트 형식은 결정적(`gateway_mcp_url`)이므로 canonical 경로를
    붙인다. 게이트웨이가 아닌 URL 은 손대지 않는다 — 일반 MCP 서버는 `/sse` 등 다른
    경로를 쓸 수 있어 `/mcp` 를 강제하면 안 된다.
    """
    if _GATEWAY_HOST_MARKER in url and not url.rstrip("/").endswith("/mcp"):
        return url.rstrip("/") + "/mcp"
    return url


def app_record_revision(detail: Any) -> str:
    """Bind a mount to the registry revision and the exact descriptor it authorized."""
    data = json.dumps([detail.version, detail.name, detail.descriptor_content, getattr(detail, "source_arn", None)],
                      ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


class McpAppsRelay:
    def __init__(self, registry: Optional[RegistryService] = None):
        self._registry = registry or RegistryService()
        # Each entry belongs to one record revision and expires even if the server
        # changed its tools without editing its registry record.
        self._catalogs: Dict[str, tuple] = {}
        self._gateways: Dict[str, HarnessService] = {}
        self._lock = threading.Lock()

    def _chattable(self, record_id: str, *, fresh: bool = False) -> Any:
        """The revision chat binds to: the approved one, not an unreviewed edit.

        An app only exists because an agent called this record's tool, and chat
        runs the approved revision — so the relay must reach that revision's
        endpoint too, never a DRAFT's URL nobody has reviewed.
        """
        read = getattr(self._registry, "current_chattable_record", None) if fresh else None
        read = read or getattr(self._registry, "chattable_record", None) or self._registry.get_record
        try:
            return read(record_id)
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "")
            if code in ("ValidationException", "ResourceNotFoundException"):
                raise ValueError(f"MCP record '{record_id}' 를 찾을 수 없습니다.")
            raise

    def authorize(self, record_id: str, caller: Any, *, teams_enabled: bool) -> Any:
        """Refuse a caller who could not have been served this record by chat.

        The relay calls the endpoint with this server's own credentials, so the
        record id in the request was the only thing standing between any
        signed-in user and another team's — or an unapproved — MCP server.
        `PermissionError` → 403, `ValueError` (no such record) → 400.
        """
        detail = self._chattable(record_id, fresh=True)
        if caller is None or getattr(caller, "is_admin", False):
            return detail
        if (getattr(detail, "status", None) or "").upper() != "APPROVED":
            raise PermissionError("승인되지 않은 MCP 서버입니다.")
        if not can_see(
            team_of(detail), caller, teams_enabled=teams_enabled, known=visibility_known(detail)
        ):
            raise PermissionError("이 MCP 서버를 쓸 수 없습니다.")
        return detail

    def resolve_endpoint(self, record_id: str, detail: Any = None) -> str:
        """레지스트리 레코드에서 MCP 엔드포인트 URL을 얻는다.

        브라우저가 보낸 값을 쓰지 않는 것이 이 메서드의 존재 이유다.

        `record_id`는 브라우저가 보낸 값이므로 잘못된 형식이나 없는 레코드는
        클라이언트 오류(ValueError → 400)로 바꾼다. 그냥 두면 AWS의
        ValidationException/ResourceNotFound가 502로 나가고, AWS 내부 메시지가
        응답 본문에 그대로 노출된다 — 배포 환경에서 실제로 그랬다.
        """
        if detail is None:
            detail = self._chattable(record_id)

        url = _mcp_url(detail.descriptor_content)
        if url:
            # A gateway record's stored URL can omit the canonical `/mcp` path;
            # normalize it so a bare host does not hang the MCP client. Keeps the
            # "stored URL wins" rule (see the test) — only the path is repaired.
            return _normalize_gateway_endpoint(url)

        # remotes[].url 이 없어도 게이트웨이 ARN 만 있으면 엔드포인트가 결정된다.
        # 손으로 등록한 게이트웨이 레코드가 그 모양이다 (자동 등록은 URL 을 넣는다).
        gateway_arn = gateway_arn_of(detail.descriptor_content) or getattr(detail, "source_arn", None)
        if gateway_arn and ":gateway/" in gateway_arn:
            composed = gateway_mcp_url(gateway_arn)
            if composed:
                return composed

        raise ValueError(
            f"MCP record '{record_id}' has no endpoint URL and cannot serve apps."
        )

    def _catalog(self, detail, url, revision):
        key = detail.record_id
        with self._lock:
            cached = self._catalogs.get(key)
        if cached and cached[0] == revision and time.monotonic() < cached[1]:
            return cached[2]
        try:
            catalog = {tool.name: resource_uri_of(self._tool_info(tool)["meta"])
                       for tool in self._session_list_tools(url)}
            ttl = 60
        except Exception:
            logger.warning("Could not discover apps on MCP record %s", key, exc_info=True)
            catalog, ttl = {}, 10
        with self._lock:
            self._catalogs[key] = (revision, time.monotonic() + ttl, catalog)
        return catalog

    def app_for_source(
        self, endpoint: str, tool_name: str, *, server_name: str = "", resource_uri: Optional[str] = None,
        pinned_peers: Optional[List[str]] = None,
    ) -> Optional[Dict[str, str]]:
        """Resolve only the endpoint attached to the tool that produced this call.

        Names and UI URIs can be reused by unrelated servers. A gateway's target
        name identifies its upstream server; an aggregate gateway cannot identify
        the origin of an unqualified resource URI.
        """
        if not endpoint or not tool_name:
            return None
        if pinned_peers is not None and any(_is_agentcore_gateway_url(url) for url in [endpoint, *pinned_peers]):
            return None
        execution_endpoint = endpoint
        target = None
        records = self._registry.list_records(descriptor_type=DESCRIPTOR_MCP)
        if _is_agentcore_gateway_url(endpoint):
            target, separator, bare = tool_name.partition(_GATEWAY_TOOL_SEPARATOR)
            if not separator or not bare or not target:
                return None
            execution_endpoint = _normalize_gateway_endpoint(endpoint)
            endpoint = self.gateway_target_endpoint(execution_endpoint, target)
            if not endpoint or _is_agentcore_gateway_url(endpoint):
                return None
            tool_name = bare
            server_name = ""
            # Auto-detected gateways have AWS recordType GATEWAY. Manually
            # registered gateways use MCP, so both listings are needed.
            records = [*records, *self._registry.list_records(record_type="GATEWAY")]

        matches = {url: [] for url in (endpoint, execution_endpoint, *(pinned_peers or []))}
        for record_id in {item.record_id for item in records}:
            detail = self._chattable(record_id)
            if detail.status != "APPROVED" or detail.descriptor_type != DESCRIPTOR_MCP:
                continue
            try:
                url = self.resolve_endpoint(record_id, detail)
            except ValueError:
                continue
            if url in matches:
                matches[url].append(detail)
        if any(len(found) != 1 for found in matches.values()):
            return None
        detail, execution = matches[endpoint][0], matches[execution_endpoint][0]
        url = endpoint
        revision = app_record_revision(detail)
        catalog = self._catalog(detail, url, revision)
        if pinned_peers is not None:
            # A generic tool_use supplies no explicit server identity. Require its
            # exact qualified name and rule out a bare-name collision on any peer.
            prefix = server_name + "_"
            if not server_name or not tool_name.startswith(prefix) or tool_name in catalog:
                return None
            if tool_name[len(prefix):] not in catalog:
                return None
            for peer_url in pinned_peers:
                peer = matches[peer_url][0]
                peer_catalog = self._catalog(peer, peer_url, app_record_revision(peer))
                if not peer_catalog or tool_name in peer_catalog:
                    return None
        # Some harnesses report the agent-facing name, others the server's
        # tool name. If both exist on this endpoint the event is ambiguous.
        names = {tool_name}
        if server_name and tool_name.startswith(server_name + "_"):
            names.add(tool_name[len(server_name) + 1:])
        candidates = names.intersection(catalog)
        if len(candidates) != 1:
            return None
        name = candidates.pop()
        uri = catalog[name]
        if not uri or (resource_uri is not None and uri != resource_uri):
            return None
        return {
            "recordId": detail.record_id,
            "recordRevision": revision,
            "executionRecordId": execution.record_id,
            "executionRevision": app_record_revision(execution),
            **({"gatewayTarget": target} if target else {}),
            "serverToolName": name,
            "resourceUri": uri,
        }

    def gateway_target_endpoint(self, gateway_url: str, target: str) -> Optional[str]:
        if not _is_agentcore_gateway_url(gateway_url):
            return None
        gateway_id = _host_and_path(gateway_url)[0].split(".", 1)[0]
        region = _signing_region(gateway_url)
        with self._lock:
            if region not in self._gateways:
                self._gateways[region] = HarnessService(region=region)
            gateways = self._gateways[region]
        return gateways.gateway_target_endpoints(gateway_id, only_target=target).get(target)

    def _harness_prefix(self, record_id: str) -> Optional[str]:
        """The name a harness gives this record's tools, or None if it cannot be read.

        None only turns the harness form off; exact and gateway names still resolve.
        """
        try:
            name = getattr(self._registry.get_record(record_id), "name", None)
        except Exception:
            return None
        return _tool_name(name) if isinstance(name, str) and name else None

    def list_tools(self, record_id: str) -> tuple:
        """(endpoint, 툴 정보 리스트). 레코드 하나를 검사하기 위한 목록이다.

        앱이 달린 툴만 고르지 않고 전부 준다 — 호출자는
        인스펙터이고, 앱이 없는 툴도 검사 대상이다.

        Returns:
            (url, [{"name", "description", "input_schema", "meta"}, ...])
        """
        url = self.resolve_endpoint(record_id)
        return url, [self._tool_info(tool) for tool in self._session_list_tools(url)]

    @staticmethod
    def _tool_info(tool: Any) -> Dict[str, Any]:
        """MCP SDK Tool을 라우트가 그대로 반환할 수 있는 dict로 만든다.

        `inputSchema`(규격)와 `input_schema`(일부 서버) 둘 다 본다. `meta`는 MCP Apps의
        `_meta.ui`가 흐르는 곳이라 유지한다 — 이 필드가 없어서 앱이 조용히 유실된 적이 있다.
        """
        schema = getattr(tool, "inputSchema", None)
        if not isinstance(schema, dict):
            schema = getattr(tool, "input_schema", None)
        meta = getattr(tool, "meta", None)
        if not isinstance(meta, dict):
            meta = getattr(tool, "_meta", None)
        return {
            "name": getattr(tool, "name", "") or "",
            "description": getattr(tool, "description", None),
            "input_schema": schema if isinstance(schema, dict) else None,
            "meta": meta if isinstance(meta, dict) else None,
        }

    def read_ui_resource(self, record_id: str, uri: str, *, detail: Any = None) -> UiResourcePayload:
        url = self.resolve_endpoint(record_id, detail)
        result = self._session_read(url, uri)
        return parse_resource_result(result, uri)

    def tool_meta_for(self, record_id: str, tool_name: str) -> Optional[Dict[str, Any]]:
        url = self.resolve_endpoint(record_id)
        for tool in self._session_list_tools(url):
            if getattr(tool, "name", None) == tool_name:
                meta = getattr(tool, "meta", None)
                return meta if isinstance(meta, dict) else None
        raise ValueError(f"'{tool_name}' 툴을 찾을 수 없습니다.")

    def describe_tool(self, record_id: str, tool_name: str, *, detail: Any = None) -> Dict[str, Any]:
        """앱을 띄운 툴의 정의(MCP `Tool`)를 돌려준다 — `hostContext.toolInfo` 용.

        규격의 `toolInfo.tool` 은 name·inputSchema 를 포함한 툴 정의다. 게이트웨이 경유
        이름(`<target>___<tool>`, `<server>_<tool>`)은 원본 서버에 없으므로 접두사를 벗긴 이름으로도 찾되,
        돌려주는 `name` 은 호스트가 부른 이름 그대로 둔다 — 앱이 그 이름으로 다시
        `tools/call` 을 하면 릴레이가 같은 규칙으로 찾는다.

        Raises:
            ValueError: 그런 툴이 없다 (라우트가 400 으로 옮긴다).
        """
        url = self.resolve_endpoint(record_id, detail)
        by_name = {
            getattr(tool, "name", None): tool for tool in self._session_list_tools(url)
        }
        tool = by_name.get(
            _prefix_free(tool_name, by_name, _tool_name(detail.name) if detail is not None else self._harness_prefix(record_id))
        )
        if tool is None:
            raise ValueError(f"'{tool_name}' 툴을 찾을 수 없습니다.")

        if hasattr(tool, "model_dump"):
            described = tool.model_dump(by_alias=True, exclude_none=True)
        else:
            info = self._tool_info(tool)
            described = {
                "name": info["name"],
                "description": info["description"],
                "inputSchema": info["input_schema"],
                "_meta": info["meta"],
            }
            described = {k: v for k, v in described.items() if v is not None}
        described["name"] = tool_name
        described.setdefault("inputSchema", {"type": "object"})
        return described

    @contextmanager
    def _pass_headers(self, url: str, user: Any) -> Iterator[Optional[Dict[str, str]]]:
        """Headers for a call this server signs to a gateway: a one-call pass
        naming `user`, so the gate there records and judges the person, not
        the server. None for any other endpoint, without a person, or with
        the gate off — the call is then exactly what it was."""
        service = getattr(self, "turn_pass_service", None)
        if service is None or not _is_agentcore_gateway_url(url):
            yield None
            return
        if user is None:
            if service.enforcing:
                from services.turn_pass_service import PassUnavailable
                raise PassUnavailable("A gateway call requires an authenticated caller")
            yield None
            return
        gateway_id = _host_and_path(url)[0].split(".", 1)[0]
        with service.server_call(user, gateway_id) as headers:
            yield headers or None

    def call_tool(
        self, record_id: str, tool_name: str, arguments: Dict[str, Any], user: Any = None
    ) -> Any:
        url = self.resolve_endpoint(record_id)
        with self._pass_headers(url, user) as headers:
            if headers:
                return self._session_call_tool(url, tool_name, arguments, headers=headers)
            return self._session_call_tool(url, tool_name, arguments)

    def call_app_tool_checked(
        self, record_id: str, tool_name: str, arguments: Dict[str, Any], user: Any = None, *, detail: Any = None,
        require_pass: bool = False,
    ) -> Any:
        """visibility를 확인하고 같은 세션에서 툴을 호출한다.

        tool_meta_for + call_tool을 따로 부르면 MCP 세션이 두 번 열린다 (각각 TCP
        연결과 initialize 왕복). 앱 버튼 클릭마다 그 비용이 들고, 두 세션 사이에
        서버가 visibility를 바꾸면 검사한 것과 호출한 것이 달라진다. 그래서 한
        세션 안에서 목록을 읽고 검사한 뒤 호출한다.

        `PermissionError`는 "앱에서 호출할 수 없는 툴"을 뜻한다 (라우트가 403으로 옮긴다).
        `ValueError`는 "그런 툴이 없다"는 뜻이다 (400).

        판정 결과를 세션 밖에서 예외로 바꾸는 이유: 세션 안에서 raise하면 anyio
        task group이 그것을 ExceptionGroup으로 감싸버려서 라우트의
        `except PermissionError`가 걸리지 않고 403이 502가 된다. 실제 MCP 서버로
        검증하다 발견했다 — 스텁 테스트에서는 드러나지 않는다.
        """
        url = self.resolve_endpoint(record_id, detail)
        with self._pass_headers(url, user) as headers:
            if require_pass and not (headers and headers.get("X-Platform-Pass") and headers.get("X-Agent-Session-Scope")):
                from services.turn_pass_service import PassUnavailable
                raise PassUnavailable("A gateway app call requires a pass for the authenticated caller")
            verdict, result = self._session_list_and_call(
                url, tool_name, arguments, _tool_name(detail.name) if detail is not None else self._harness_prefix(record_id),
                **({"headers": headers} if headers else {}),
            )

        if verdict == "not_found":
            raise ValueError(f"'{tool_name}' 툴을 찾을 수 없습니다.")
        if verdict == "forbidden":
            raise PermissionError(f"'{tool_name}' 툴은 앱에서 호출할 수 없습니다.")
        return result

    # 아래 네 메서드는 실제 MCP 세션을 연다. 테스트는 McpAppsRelay 전체를 스텁으로
    # 대체하므로, 여기서 네트워크를 타는 것은 통합 테스트에서만 확인한다.
    def _session_read(self, url: str, uri: str) -> Any:
        from mcp_core.app_session import open_session

        with open_session(url) as session:
            return session.read_resource(uri)

    def _session_list_tools(self, url: str) -> List[Any]:
        # Bound the full session, including an unresponsive initialize handshake.
        from mcp_core.app_session import list_tools

        return list_tools(url, timeout=_LIST_TOOLS_TIMEOUT_SECONDS)

    def _session_list_and_call(
        self,
        url: str,
        tool_name: str,
        arguments: Dict[str, Any],
        server: Optional[str] = None,
        headers: Optional[Dict[str, str]] = None,
    ) -> Any:
        """한 세션에서 visibility를 검사하고 호출한다.

        Returns:
            ("ok", result) | ("not_found", None) | ("forbidden", None)

        판정을 예외가 아니라 값으로 돌려준다. 세션 안에서 raise하면 anyio task
        group이 ExceptionGroup으로 감싸서 호출자의 except가 타입을 놓친다.
        """
        from mcp_core.app_session import open_session
        from mcp_core.ui_meta import declares_app_visibility, is_app_callable

        with open_session(url, **({"headers": headers} if headers else {})) as session:
            # `list_tools` is every page already (a list), not one ListToolsResult:
            # reading `.tools` off it failed every app-originated call with 502
            # since tools/list followed `nextCursor` (bst T1 smoke, 2026-10-18).
            by_name = {getattr(tool, "name", None): tool for tool in session.list_tools()}

            # 에이전트는 접두사가 붙은 이름으로 부른다 (`_prefix_free`). 원본 서버는 그
            # 이름을 모르므로 벗긴 이름으로 찾는다 — 이 세션 안에서 해야 목록을 두 번
            # 읽지 않는다.
            resolved = tool_name if _is_agentcore_gateway_url(url) else _prefix_free(tool_name, by_name, server)
            tool = by_name.get(resolved)
            if tool is None:
                return "not_found", None

            candidate = getattr(tool, "meta", None)
            meta = candidate if isinstance(candidate, dict) else None

            # 규격 MUST: visibility에 "app"이 없으면 앱 발신 호출을 거부한다.
            if not is_app_callable(meta):
                return "forbidden", None
            # A gateway fronts every target the platform has, and this call is
            # signed as the server — a platform role in Cedar. The spec default
            # ("app" unless said otherwise) would hand a browser every one of
            # those tools, so there a tool must declare itself app-callable.
            if _is_agentcore_gateway_url(url) and not declares_app_visibility(meta):
                return "forbidden", None

            result = session.call_tool(resolved, arguments)
            return "ok", (
                result.model_dump(by_alias=True, exclude_none=True)
                if hasattr(result, "model_dump")
                else result
            )

    def _session_call_tool(
        self, url: str, tool_name: str, arguments: Dict[str, Any],
        headers: Optional[Dict[str, str]] = None,
    ) -> Any:
        from mcp_core.app_session import open_session

        with open_session(url, **({"headers": headers} if headers else {})) as session:
            result = session.call_tool(tool_name, arguments)
            return (
                result.model_dump(by_alias=True, exclude_none=True)
                if hasattr(result, "model_dump")
                else result
            )


# Share the bounded tool catalogs and registry client with streams and relay routes.
_shared = McpAppsRelay()


def shared_relay() -> McpAppsRelay:
    return _shared
