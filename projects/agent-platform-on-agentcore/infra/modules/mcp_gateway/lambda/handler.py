"""
Tool implementations exposed to agents through the AgentCore MCP Gateway.

The gateway invokes this function once per tool call. The tool name arrives in
the `bedrockAgentCoreToolName` client context (prefixed with the target name),
and the tool arguments are the event body.
"""
import functools
import hashlib
import http.client
import ipaddress
import json
import logging
import re
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from html.parser import HTMLParser
from zoneinfo import ZoneInfo

logger = logging.getLogger()
logger.setLevel(logging.INFO)

HTTP_TIMEOUT_SECONDS = 20
MAX_PAGE_CHARS = 20000
MAX_BODY_BYTES = 2_000_000
# Redirects are followed by hand so every hop is checked; this bounds the chain.
MAX_REDIRECTS = 3
_REDIRECT_CODES = (301, 302, 303, 307, 308)


def _tls_context():
    """Certificate-verifying context; the default still accepts TLS 1.0 and
    1.1 on older runtimes, so the floor is set here."""
    context = ssl.create_default_context()
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    return context


_TLS = _tls_context()


def _current_time(args):
    tz_name = args.get("timezone") or "UTC"
    try:
        tz = ZoneInfo(tz_name)
    except Exception:
        return {"error": f"Unknown timezone: {tz_name}"}
    now = datetime.now(tz)
    return {
        "timezone": tz_name,
        "iso8601": now.isoformat(),
        "readable": now.strftime("%Y-%m-%d %H:%M:%S %Z"),
    }


def _calculate(args):
    a = args.get("a")
    b = args.get("b")
    operation = (args.get("operation") or "").lower()

    if not isinstance(a, (int, float)) or not isinstance(b, (int, float)):
        return {"error": "Both 'a' and 'b' must be numbers."}

    if operation == "divide" and b == 0:
        return {"error": "Cannot divide by zero."}

    results = {
        "add": lambda: a + b,
        "subtract": lambda: a - b,
        "multiply": lambda: a * b,
        "divide": lambda: a / b,
    }
    if operation not in results:
        return {"error": f"Unsupported operation: {operation}"}

    return {"operation": operation, "a": a, "b": b, "result": results[operation]()}


# --- workshop demo tools -----------------------------------------------------
# Mock business tools so a Cedar policy has something team-specific to allow or
# deny: finance may approve expenses (under a limit the policy sets), HR may
# look up salary bands. Neither touches a real system.

_SALARY_BANDS = ("B1", "B2", "B3", "B4", "B5")


def _approve_expense(args):
    amount = args.get("amount")
    if isinstance(amount, bool) or not isinstance(amount, int):
        return {"error": "'amount' must be an integer number of dollars."}
    memo = str(args.get("memo") or "")
    digest = hashlib.sha256(f"{amount}:{memo}".encode()).hexdigest()[:8].upper()
    return {
        "approved": True,
        "approval_id": f"EXP-{digest}",
        "amount": amount,
        "memo": memo,
        "mock": True,
    }


def _lookup_salary(args):
    employee_id = str(args.get("employee_id") or "").strip()
    if not employee_id:
        return {"error": "'employee_id' is required."}
    index = int(hashlib.sha256(employee_id.encode()).hexdigest(), 16) % len(_SALARY_BANDS)
    return {"employee_id": employee_id, "band": _SALARY_BANDS[index], "mock": True}


def _create_ticket(args):
    """A write-type demo: it opens nothing anywhere. The admin marks it as a
    write tool on the Organization page to show the per-person grant flow."""
    title = str(args.get("title") or "").strip()
    if not title:
        return {"error": "'title' is required."}
    body = str(args.get("body") or "")
    number = int(hashlib.sha256(f"{title}:{body}".encode()).hexdigest(), 16) % 1_000_000
    return {"ticket_id": f"TCK-{number:06d}", "status": "open", "mock": True}


class _TextExtractor(HTMLParser):
    """Collect visible text, dropping script/style content."""

    _SKIP = {"script", "style", "noscript", "template"}

    def __init__(self):
        super().__init__()
        self.parts = []
        self._skipping = 0

    def handle_starttag(self, tag, attrs):
        if tag in self._SKIP:
            self._skipping += 1

    def handle_endtag(self, tag):
        if tag in self._SKIP and self._skipping:
            self._skipping -= 1

    def handle_data(self, data):
        if not self._skipping:
            text = data.strip()
            if text:
                self.parts.append(text)


class _FetchError(Exception):
    """A URL that must not be fetched. The message is returned to the caller."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Stops urllib following redirects itself, so _fetch_url sees each hop."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class _PinnedHTTPConnection(http.client.HTTPConnection):
    """Connects to the address that was checked, not to whatever the name
    resolves to a moment later (DNS rebinding). Host header stays the name."""

    def __init__(self, *args, pinned, **kwargs):
        super().__init__(*args, **kwargs)
        self._pinned = pinned

    def connect(self):
        self.sock = socket.create_connection((self._pinned, self.port), self.timeout)


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """As above; the certificate is still verified against the host name."""

    def __init__(self, *args, pinned, **kwargs):
        super().__init__(*args, **kwargs)
        self._pinned = pinned

    def connect(self):
        sock = socket.create_connection((self._pinned, self.port), self.timeout)
        self.sock = _TLS.wrap_socket(sock, server_hostname=self.host)


class _PinnedHandler(urllib.request.HTTPHandler, urllib.request.HTTPSHandler):
    def __init__(self, pinned):
        urllib.request.HTTPSHandler.__init__(self, context=_TLS)
        self._pinned = pinned

    def http_open(self, req):
        return self.do_open(functools.partial(_PinnedHTTPConnection, pinned=self._pinned), req)

    def https_open(self, req):
        return self.do_open(functools.partial(_PinnedHTTPSConnection, pinned=self._pinned), req)


def _is_blocked_address(ip):
    """True for any address a fetch from inside this Lambda must not reach.

    The explicit list covers the usual SSRF targets (the instance metadata
    service is link-local; VPC addresses are private). `is_global` is the
    catch-all for ranges the list does not name, such as the shared address
    space 100.64.0.0/10.
    """
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return (
        ip.is_loopback
        or ip.is_private
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
        or not ip.is_global
    )


def _ensure_public_url(url):
    """Raise _FetchError unless url is http(s) and every address its host
    resolves to is public. Returns one of those addresses to connect to."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise _FetchError("only http and https URLs can be fetched")
    host = parts.hostname
    if not host:
        raise _FetchError("the URL has no host")
    try:
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError:
        raise _FetchError("the URL has an invalid port")
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror:
        raise _FetchError(f"could not resolve {host}")
    if not infos:
        raise _FetchError(f"could not resolve {host}")
    for info in infos:
        # IPv6 results can carry a zone id ("fe80::1%eth0"); drop it before parsing.
        address = info[4][0].split("%")[0]
        if _is_blocked_address(ipaddress.ip_address(address)):
            raise _FetchError(f"{host} resolves to a non-public address")
    return infos[0][4][0].split("%")[0]


def _get_following_redirects(url):
    """GET url, checking each hop. Returns (final_url, headers, body bytes)."""
    for _hop in range(MAX_REDIRECTS + 1):
        # A fresh opener per hop, bound to the address just checked: urllib
        # would otherwise resolve the name a second time when it connects.
        opener = urllib.request.build_opener(_NoRedirect, _PinnedHandler(_ensure_public_url(url)))
        request = urllib.request.Request(
            url,
            headers={"User-Agent": "bap-tools/1.0"},
        )
        try:
            with opener.open(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
                return url, response.headers, response.read(MAX_BODY_BYTES)
        except urllib.error.HTTPError as exc:
            location = exc.headers.get("Location") if exc.headers else None
            if exc.code in _REDIRECT_CODES and location:
                # Relative Location values resolve against the hop that sent them.
                url = urllib.parse.urljoin(url, location)
                continue
            raise
    raise _FetchError(f"more than {MAX_REDIRECTS} redirects")


def _fetch_url(args):
    url = (args.get("url") or "").strip()
    if not re.match(r"^https?://", url):
        return {"error": "'url' must be an absolute http(s) URL."}

    try:
        final_url, headers, raw = _get_following_redirects(url)
    except _FetchError as exc:
        return {"error": f"Refusing to fetch {url}: {exc}"}
    except urllib.error.HTTPError as exc:
        return {"error": f"Fetch failed ({exc.code}) for {url}"}
    except Exception as exc:
        return {"error": f"Fetch failed: {exc}"}

    url = final_url
    content_type = headers.get("Content-Type", "")
    charset = headers.get_content_charset() or "utf-8"

    decoded = raw.decode(charset, errors="replace")

    if "html" in content_type.lower():
        parser = _TextExtractor()
        parser.feed(decoded)
        text = " ".join(parser.parts)
    else:
        text = decoded

    text = re.sub(r"\s+", " ", text).strip()
    return {
        "url": url,
        "content_type": content_type,
        "truncated": len(text) > MAX_PAGE_CHARS,
        "text": text[:MAX_PAGE_CHARS],
    }


def _create_artifact(args):
    """Acknowledge an artifact tool call; the document never lives here.

    Artifacts render in a side panel that the platform builds from the tool's
    *input*, not its result: the runtime does it for InvokeAgentRuntime and the
    server does it for a harness (InvokeHarness). This tool exists only so the
    gateway advertises it to any agent — including harness-composed ones — that
    attaches this gateway. Returning the body would just re-feed the whole
    document into the model's context, so return a short confirmation instead.
    """
    artifact_id = (args.get("artifact_id") or "").strip()
    title = args.get("title") or "Untitled"
    kind = args.get("kind") or "text"
    if not args.get("content"):
        return {"error": "'content' is required."}
    return {
        "status": "displayed",
        "message": (
            f"Created artifact '{artifact_id}' ({title}, {kind}). It is displayed "
            f"to the user in the artifact panel. To revise it, call update_artifact "
            f"with artifact_id='{artifact_id}'. Do not repeat its content in your "
            f"reply — briefly describe it instead."
        ),
    }


def _update_artifact(args):
    """Acknowledge a new artifact version; see _create_artifact for why it is a no-op."""
    artifact_id = (args.get("artifact_id") or "").strip()
    title = args.get("title") or "Untitled"
    kind = args.get("kind") or "text"
    if not args.get("content"):
        return {"error": "'content' is required."}
    return {
        "status": "displayed",
        "message": (
            f"Saved a new version of artifact '{artifact_id}' ({title}, {kind}). The "
            f"user sees it in the artifact panel. Do not repeat its content in your "
            f"reply — briefly describe what changed instead."
        ),
    }


TOOLS = {
    "current_time": _current_time,
    "calculate": _calculate,
    "fetch_url": _fetch_url,
    "create_artifact": _create_artifact,
    "update_artifact": _update_artifact,
    "approve_expense": _approve_expense,
    "lookup_salary": _lookup_salary,
    "create_ticket": _create_ticket,
}


def lambda_handler(event, context):
    # The gateway passes "<target-name>___<tool-name>"; only the suffix identifies the tool.
    raw_name = ""
    client_context = getattr(context, "client_context", None)
    if client_context and getattr(client_context, "custom", None):
        raw_name = client_context.custom.get("bedrockAgentCoreToolName", "")

    tool_name = raw_name.split("___")[-1] if raw_name else ""
    logger.info("tool=%s event=%s", tool_name, json.dumps(event, default=str)[:500])

    handler = TOOLS.get(tool_name)
    if handler is None:
        return {
            "statusCode": 400,
            "body": json.dumps({"error": f"Unknown tool: {tool_name or '<missing>'}"}),
        }

    try:
        result = handler(event if isinstance(event, dict) else {})
    except Exception as exc:
        logger.exception("tool %s failed", tool_name)
        result = {"error": str(exc)}

    return {"statusCode": 200, "body": json.dumps(result)}
