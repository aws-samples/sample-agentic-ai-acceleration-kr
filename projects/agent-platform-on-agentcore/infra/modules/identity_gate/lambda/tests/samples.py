"""One Gateway request and one pass row the gate tests share."""
from types import SimpleNamespace

import gate_core as g

CONTEXT = SimpleNamespace(invoked_function_arn="arn:aws:lambda:us-west-2:1:function:gate")

HARNESS = {"baggage": "Self=1-a,harness.id=h-1,platform.pass=K,session.id=S1"}


def _req(headers=None, body=None, principal="arn:aws:iam::1:role/bap/teams/bap-harness-dx"):
    return {"headers": {"Host": "gw-abc123.gateway.bedrock-agentcore.ap-northeast-1.amazonaws.com", **(headers or {})},
            "context": {"identity": {"awsPrincipalArn": principal}},
            "body": body if body is not None else {"jsonrpc": "2.0", "id": 7, "method": "tools/call",
                                                   "params": {"name": "t___echo", "arguments": {"text": "hi"}}}}


def _row(**over):
    row = {"sub": "u1", "idp": "cognito", "teams": ["dx"], "admin": False, "key_hash": g.key_hash("K"),
           "principal_role": "bap-harness-dx", "agent": {"kind": "harness", "id": "h-1", "record_id": "r1"},
           "gateways": ["gw-abc123"], "tool_grants": {}, "denied_tools": ["t___secret"], "thread_id": "th", "turn_id": "tu",
           "issued_at": 100, "expires_at": 200}
    row.update(over)
    return row
