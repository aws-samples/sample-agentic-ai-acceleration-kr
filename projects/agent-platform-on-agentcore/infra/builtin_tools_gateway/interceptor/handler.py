"""
Gateway REQUEST interceptor: stamps the caller's identity onto every tool call.

This exists because a Lambda MCP target cannot tell who is calling it. The gateway
hands a target only `client_context.custom` — gateway id, target id, tool name,
request id — with no caller identity, under both AWS_IAM and CUSTOM_JWT inbound
auth. Custom HTTP headers and MCP `params._meta` are dropped too, so the only
channel that reaches a target is `params.arguments`, which the model writes.

That makes a model-supplied session label useless as a security boundary: an agent
that sends `session: "someone-else"` would land in someone else's sandbox and
browser cookies. A REQUEST interceptor is the one place that sees both the
gateway-verified identity and the request body, so it derives the session label
here and overwrites whatever the model sent. `__session` is therefore trusted by
the target precisely because the model cannot influence it.

Contract (empirically confirmed against a deployed gateway):

    in   {"interceptorInputVersion": "1.0",
          "mcp": {"gatewayRequest": {"path", "httpMethod", "headers", "body",
                                     "context": {"identity": {"awsPrincipalArn"}}},
                  "rawGatewayRequest": {"body": "<json>"}}}
    out  {"interceptorOutputVersion": "1.0",
          "mcp": {"transformedGatewayRequest": {"body": <modified body>}}}

Echoing the input back is rejected with "InterceptorException - Received invalid
response from interceptor", so the response is always built explicitly.
"""
import base64
import hashlib
import json
import logging
import os
import re
import time
from urllib.parse import unquote

logger = logging.getLogger()
logger.setLevel(logging.INFO)

# Header a trusted caller uses to subdivide its own identity — one sandbox per
# conversation rather than one per service account. Never a substitute for
# identity: it is only ever appended *under* the verified principal.
SCOPE_HEADERS = (
    "x-agent-session-scope",
    "x-amzn-bedrock-agentcore-runtime-session-id",
)

# Only the Lambda bridge has sessions to isolate. The web search connector has a
# fixed input schema, so stamping an extra argument onto its calls is at best
# ignored and at worst rejected. Tools arrive as "<target>___<tool>", and this must
# stay in step with BRIDGE_TARGET_NAME in deploy.py.
BRIDGE_TARGET = "builtin-tools"
TOOL_SEPARATOR = "___"

# Session names allow [A-Za-z0-9_-] and 100 chars total; the target prepends a
# prefix of up to 21 (project[:20] + "-"), leaving 79 for the label. Both halves are
# "<readable>-<digest>", so a full label is at most
# IDENTITY_CHARS + 1 + DIGEST_CHARS + 1 + SCOPE_CHARS + 1 + DIGEST_CHARS = 63 — under
# the budget, which matters because a final truncation would chop off the very digest
# that keeps two similar scopes apart.
SCOPE_CHARS = 24
IDENTITY_CHARS = 20
DIGEST_CHARS = 8
MAX_LABEL_CHARS = IDENTITY_CHARS + SCOPE_CHARS + 2 * DIGEST_CHARS + 3

REQUIRE_IDENTITY = os.environ.get("REQUIRE_IDENTITY", "true").lower() != "false"


def _sanitize(value, limit):
    return re.sub(r"[^A-Za-z0-9_-]", "-", value or "").strip("-")[:limit]


def _jwt_claims(headers):
    """Read claims from the inbound bearer token.

    A CUSTOM_JWT gateway leaves `context.identity` empty, so the token is the only
    identity signal. The signature is not checked here on purpose: the gateway
    already rejected every request that failed its own JWT validation, so anything
    reaching this function has an authentic token.
    """
    token = ""
    for key, value in (headers or {}).items():
        if key.lower() == "authorization":
            token = value or ""
            break
    if not token.lower().startswith("bearer "):
        return {}

    parts = token.split(None, 1)[1].split(".")
    if len(parts) != 3:
        return {}
    payload = parts[1] + "=" * (-len(parts[1]) % 4)
    try:
        claims = json.loads(base64.urlsafe_b64decode(payload))
    except Exception:
        return {}
    return claims if isinstance(claims, dict) else {}


def _identity(gateway_request):
    """Return (label_fragment, description) for the verified caller, or (None, why)."""
    identity = (gateway_request.get("context") or {}).get("identity") or {}

    # AWS_IAM gateways populate this; CUSTOM_JWT ones leave identity empty.
    principal = identity.get("awsPrincipalArn")
    if principal:
        # The tail of an ARN ("user/yoo", "assumed-role/x/session") is the readable
        # part; the digest keeps two different ARNs from colliding after truncation.
        tail = _sanitize(principal.rsplit("/", 1)[-1], IDENTITY_CHARS)
        return f"{tail}-{_digest(principal)}", principal

    claims = _jwt_claims(gateway_request.get("headers"))
    subject = claims.get("sub")
    if subject:
        return f"{_sanitize(subject, IDENTITY_CHARS)}-{_digest(subject)}", f"sub:{subject}"

    return None, "no verified caller identity on the request"


def _digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:DIGEST_CHARS]


def _session_scope(headers, gated=False):
    """Resolve the conversation scope supplied by the runtime or harness."""
    if gated:
        # Use the same session the gate checked, including harness baggage.
        import gate_core

        value = gate_core.session_of(headers)
        if value:
            return value
    for name in SCOPE_HEADERS:
        for key, value in (headers or {}).items():
            if key.lower() == name and isinstance(value, str) and value.strip():
                return value.strip()
    # Harnesses send their session in W3C baggage even without the identity gate.
    for key, value in (headers or {}).items():
        if key.lower() == "baggage" and isinstance(value, str):
            for member in value.split(","):
                name, separator, raw = member.partition(";")[0].partition("=")
                if separator and name.strip() == "session.id":
                    return unquote(raw.strip())
    return ""


def _deny(body, message):
    """Short-circuit the call: returning a response means the target is never invoked."""
    return {
        "interceptorOutputVersion": "1.0",
        "mcp": {
            "transformedGatewayResponse": {
                "statusCode": 200,
                "body": {
                    "jsonrpc": "2.0",
                    "id": body.get("id"),
                    "result": {
                        "isError": True,
                        "content": [{"type": "text", "text": message}],
                    },
                },
            }
        },
    }


# --- identity gate ------------------------------------------------------------
#
# A gateway takes one REQUEST interceptor, and this function is it. When the
# platform's identity gate is on, deploy.py packs its two modules (gate.py,
# gate_core.py from infra/modules/identity_gate/lambda) and `gate_config.json`
# next to this file, and every tool call is checked against the pass the
# platform server wrote for the person in the chat before anything else happens.
#
# The settings are a packaged file rather than environment variables on
# purpose: this function has none (see ensure_interceptor in deploy.py).
_GATE_CONFIG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "gate_config.json")
_gate_cache = {}


def _gate_settings():
    """{"mode": "log_only"|"enforce", "pass_table": ...}, or {} when the gate is off."""
    if "settings" not in _gate_cache:
        try:
            with open(_GATE_CONFIG, encoding="utf-8") as handle:
                loaded = json.load(handle)
            if (not isinstance(loaded, dict) or loaded.get("mode") not in ("enforce", "log_only")
                    or not isinstance(loaded.get("pass_table"), str) or not loaded["pass_table"].strip()):
                raise ValueError("invalid identity gate configuration")
            _gate_cache["settings"] = loaded
        except FileNotFoundError:
            # An ungated package contains only handler.py.
            if os.path.isfile(os.path.join(os.path.dirname(_GATE_CONFIG), "gate.py")):
                _gate_cache["settings"] = {"mode": "enforce", "pass_table": ""}
            else:
                _gate_cache["settings"] = {}
        except (OSError, ValueError):
            # The file is there, so the gate was meant to be on, but it cannot
            # be read: refuse rather than run ungated (no table = every call
            # is an error under enforce).
            _gate_cache["settings"] = {"mode": "enforce", "pass_table": ""}
    return _gate_cache["settings"]


def _pass_reader(settings):
    if "reader" not in _gate_cache:
        import gate

        _gate_cache["reader"] = gate.table_reader(settings["pass_table"])
    return _gate_cache["reader"]


def _emit(line):
    print(json.dumps(line, ensure_ascii=False))


def _gate_refusal(event, gateway_request, context):
    """The gate's refusal for this request, or None when it goes on."""
    settings = _gate_settings()
    mode = settings.get("mode")
    if not mode:
        return None
    try:
        import gate

        return gate.check(event, _pass_reader(settings), int(time.time()), mode,
                          frozenset(settings.get("service_roles") or []), _emit,
                          function_arn=context.invoked_function_arn)
    except Exception:
        logger.error("identity gate could not run", exc_info=True)
        if mode == "log_only":
            return None
        import gate_core

        return gate_core.deny_response(gateway_request, "error")


def lambda_handler(event, context):
    gateway_request = (event.get("mcp") or {}).get("gatewayRequest") or {}

    # First: is this call for a person the platform vouched for? A refused call
    # gets no sandbox label and never reaches the target.
    refusal = _gate_refusal(event, gateway_request, context)
    if refusal is not None:
        return refusal

    # Copy before mutating: the input is echoed in logs on failure.
    body = json.loads(json.dumps(gateway_request.get("body") or {}))

    passthrough = {
        "interceptorOutputVersion": "1.0",
        "mcp": {"transformedGatewayRequest": {"body": body}},
    }

    # Interceptors also see initialize, tools/list and notifications; only a tool
    # call carries arguments worth stamping.
    if body.get("method") != "tools/call":
        return passthrough

    params = body.get("params") or {}
    # A stateless tool has no session to bind, so leave its arguments alone.
    tool = params.get("name") or ""
    if tool.split(TOOL_SEPARATOR, 1)[0] != BRIDGE_TARGET:
        return passthrough
    arguments = params.setdefault("arguments", {})
    if not isinstance(arguments, dict):
        return _deny(body, "Tool arguments must be an object.")

    fragment, description = _identity(gateway_request)
    if not fragment:
        if REQUIRE_IDENTITY:
            logger.warning("denying tool call: %s", description)
            return _deny(
                body,
                "This tool requires an identified caller and the gateway supplied none.",
            )
        fragment = "anonymous"
        description = "anonymous (REQUIRE_IDENTITY=false)"

    session = _session_scope(gateway_request.get("headers"), gated=bool(_gate_settings()))
    scope = f"{_sanitize(session, SCOPE_CHARS)}-{_digest(session)}" if session else ""
    label = f"{fragment}-{scope}" if scope else fragment

    # Overwrite, never merge: a model-supplied session label must not survive, and
    # `session` is removed so a stale schema cannot reintroduce it.
    arguments.pop("session", None)
    arguments["__session"] = label[:MAX_LABEL_CHARS]
    if tool == f"{BRIDGE_TARGET}{TOOL_SEPARATOR}browser_screenshot":
        arguments["__capture_scope"] = hashlib.sha256(session.encode()).hexdigest() if session else ""

    logger.info(
        "tool=%s identity=%s scope=%s label=%s",
        tool,
        description,
        scope or "<none>",
        arguments["__session"],
    )
    return passthrough
