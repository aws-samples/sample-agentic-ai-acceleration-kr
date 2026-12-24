"""Remove this stack's interceptor when AWSCC omits the optional attribute."""
import os
import time

import boto3


def detach(control, gateway_id, function_name):
    gateway = control.get_gateway(gatewayIdentifier=gateway_id)
    arn, partition, _, region, account, _ = gateway["gatewayArn"].split(":", 5)
    expected = f"{arn}:{partition}:lambda:{region}:{account}:function:{function_name}"
    existing = gateway.get("interceptorConfigurations") or []
    keep = [c for c in existing if c.get("interceptor", {}).get("lambda", {}).get("arn") != expected]
    if len(keep) == len(existing):
        return

    # UpdateGateway replaces its configuration. Preserve the other inputs and
    # omit the interceptor list entirely when the last interceptor is removed.
    fields = control.meta.service_model.operation_model("UpdateGateway").input_shape.members
    update = {k: gateway[k] for k in fields if k in gateway and k != "interceptorConfigurations"}
    if keep:
        update["interceptorConfigurations"] = keep
    control.update_gateway(gatewayIdentifier=gateway_id, **update)

    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        current = control.get_gateway(gatewayIdentifier=gateway_id)
        status = current["status"]
        if status == "READY" and (current.get("interceptorConfigurations") or []) == keep:
            return
        if status.endswith("FAILED"):
            raise RuntimeError(f"Gateway {gateway_id} entered {status}")
        time.sleep(5)
    raise TimeoutError(f"Gateway {gateway_id} did not finish detaching its identity gate")


if __name__ == "__main__":
    client = boto3.client("bedrock-agentcore-control", region_name=os.environ["AWS_REGION"])
    detach(client, os.environ["GATEWAY_ID"], os.environ["GATE_NAME"])
