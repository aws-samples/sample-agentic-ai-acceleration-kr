"""Turn passes and pass keys (services/turn_pass_service.py).

One table shared with the gate Lambda (infra/modules/identity_gate), keyed
`pk`/`sk`:

    PASS#<sessionId> / PASS   who is in the chat while a turn runs (the gate reads it)
    KEY#<sessionId>  / KEY    the session's pass key (only the server reads it)

Reads are strongly consistent: the gate reads a pass a moment after the server
wrote it.
"""
from typing import Any, Dict

import boto3
from botocore.exceptions import ClientError

from core.config import AWS_REGION
from repositories.approval_repository import _BOTO_CONFIG
from repositories.base import DynamoDBRepository


def _unmet(exc: ClientError) -> bool:
    return exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException"


class PassRepository(DynamoDBRepository):
    def __init__(self, table_name: str, region_name: str = AWS_REGION):
        super().__init__(table_name, region_name=region_name)
        # Short timeouts, as for tool confirmations: a turn waits on these calls.
        self.dynamodb = boto3.resource("dynamodb", region_name=region_name, config=_BOTO_CONFIG)
        self.table = self.dynamodb.Table(table_name)

    def session_key(self, session_id: str, candidate: str, expires_at: int) -> str:
        row = self.table.update_item(
            Key={"pk": f"KEY#{session_id}", "sk": "KEY"},
            UpdateExpression="SET #k = if_not_exists(#k, :k), expires_at = :e",
            ExpressionAttributeNames={"#k": "key"},
            ExpressionAttributeValues={":k": candidate, ":e": expires_at},
            ReturnValues="ALL_NEW",
        )
        return row["Attributes"]["key"]

    def issue_if_idle(self, item: Dict[str, Any]) -> bool:
        try:
            self.table.put_item(
                Item=item, ConditionExpression="attribute_not_exists(pk) OR expires_at <= :now",
                ExpressionAttributeValues={":now": item["issued_at"]},
            )
            return True
        except ClientError as exc:
            if _unmet(exc):
                return False
            raise

    def delete_if(self, pk: str, sk: str, attr: str, value: Any) -> bool:
        """Delete the row only while `attr` still holds `value`: a turn that
        ends late must not remove the pass of the turn that followed it."""
        try:
            self.table.delete_item(
                Key={"pk": pk, "sk": sk},
                ConditionExpression="#a = :v",
                ExpressionAttributeNames={"#a": attr},
                ExpressionAttributeValues={":v": value},
            )
            return True
        except ClientError as exc:
            if _unmet(exc):
                return False
            raise

    def renew_if(self, session_id: str, turn_id: str, expires_at: int,
                 gateways: list, denied_tools: list, tool_grants: dict) -> bool:
        """A renewal can update only its existing pass, even after cancellation."""
        try:
            self.table.update_item(
                Key={"pk": f"PASS#{session_id}", "sk": "PASS"},
                UpdateExpression="SET expires_at = :e, gateways = :g, denied_tools = :d, tool_grants = :a",
                ConditionExpression="turn_id = :t",
                ExpressionAttributeValues={":t": turn_id, ":e": expires_at,
                                           ":g": gateways, ":d": denied_tools, ":a": tool_grants},
            )
            return True
        except ClientError as exc:
            if _unmet(exc):
                return False
            raise
