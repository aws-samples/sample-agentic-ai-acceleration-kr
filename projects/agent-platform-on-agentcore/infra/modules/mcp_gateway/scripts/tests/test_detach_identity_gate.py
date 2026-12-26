from pathlib import Path
import sys
from unittest.mock import Mock

from botocore.session import get_session
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from detach_identity_gate import detach


def interceptor(name, point):
    arn = f"arn:aws:lambda:us-west-2:111122223333:function:{name}"
    return {"interceptor": {"lambda": {"arn": arn}}, "interceptionPoints": [point]}


GATE = interceptor("project-identity-gate", "REQUEST")
AUDIT = interceptor("audit", "RESPONSE")
GATEWAY = {
    "gatewayArn": "arn:aws:bedrock-agentcore:us-west-2:111122223333:gateway/gw-123",
    "roleArn": "arn:aws:iam::111122223333:role/gw",
    "name": "gw", "protocolType": "MCP", "authorizerType": "AWS_IAM",
    "description": "keep this", "status": "READY",
}


@pytest.mark.parametrize("others", [[], [AUDIT]])
def test_detach_preserves_every_other_gateway_setting(others):
    control = Mock()
    control.meta.service_model = get_session().get_service_model("bedrock-agentcore-control")
    control.get_gateway.side_effect = [
        {**GATEWAY, "interceptorConfigurations": [GATE, *others]},
        {**GATEWAY, "interceptorConfigurations": others},
    ]
    detach(control, "gw-123", "project-identity-gate")
    expected = {k: v for k, v in GATEWAY.items() if k not in ("gatewayArn", "status")}
    if others:
        expected["interceptorConfigurations"] = others
    control.update_gateway.assert_called_once_with(gatewayIdentifier="gw-123", **expected)


def test_off_is_idempotent_for_a_gateway_without_this_stacks_gate():
    control = Mock()
    control.get_gateway.return_value = {**GATEWAY, "interceptorConfigurations": [AUDIT]}
    detach(control, "gw-123", "project-identity-gate")
    control.update_gateway.assert_not_called()
