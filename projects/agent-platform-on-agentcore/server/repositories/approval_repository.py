"""Tool confirmation rows (services/tool_approval_service.py).

One table shared with the hook Lambda (infra/modules/tool_approval), keyed
`pk`/`sk`:

    HARNESS#<harnessArn> / CONFIG            patterns a builder marked
    SESSION#<sessionId>  / LISTENING         a chat turn is running there
    SESSION#<sessionId>  / CALL#<toolUseId>  one question and its answer
    SESSION#<sessionId>  / GRANT#<toolName>  "allow for this conversation"

Reads are strongly consistent: the Lambda reads a row a moment after the server
wrote it, and the server reads a question a moment after the Lambda asked it.
"""
from typing import Any, Dict, List, Optional

import boto3
from boto3.dynamodb.conditions import Attr, Key
from botocore.config import Config as BotoConfig
from botocore.exceptions import ClientError

from core.config import AWS_REGION
from services.run_leases import current_fence
from repositories.base import DynamoDBRepository


# A running turn reads this table every second and must not wait on it: with
# botocore's defaults (60 s reads, ten tries for DynamoDB) one unreachable
# table would hold a poll for minutes. The hook refuses on its own when it gets
# no answer, so giving up early costs a late card, never an unasked tool.
_BOTO_CONFIG = BotoConfig(
    max_pool_connections=64,
    connect_timeout=2,
    read_timeout=2,
    retries={"total_max_attempts": 2, "mode": "standard"},
)


class ApprovalRepository(DynamoDBRepository):
    def __init__(self, table_name: str, region_name: str = AWS_REGION):
        super().__init__(table_name, region_name=region_name)
        self.dynamodb = boto3.resource("dynamodb", region_name=region_name, config=_BOTO_CONFIG)
        self.table = self.dynamodb.Table(table_name)

    def get(self, pk: str, sk: str) -> Optional[Dict[str, Any]]:
        return self.table.get_item(Key={"pk": pk, "sk": sk}, ConsistentRead=True).get("Item")

    def put(self, item: Dict[str, Any]) -> None:
        self.table.put_item(Item=item)

    def put_listener(self, item):
        fence = current_fence.get()
        if fence is None:
            self.put(item)
        else:
            self.dynamodb.meta.client.transact_write_items(TransactItems=[
                {"ConditionCheck": fence.condition(fence.thread_id)},
                {"Put": {"TableName": self.table_name, "Item": item}},
            ])

    def delete(self, pk: str, sk: str, *, run_id: Optional[str] = None) -> None:
        condition = {} if run_id is None else {
            "ConditionExpression": "run_id = :run", "ExpressionAttributeValues": {":run": run_id}}
        try:
            self.table.delete_item(Key={"pk": pk, "sk": sk}, **condition)
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise

    def query(self, pk: str, sk_prefix: str, status: Optional[str] = None) -> List[Dict[str, Any]]:
        """Rows under `pk` whose sort key starts with `sk_prefix`; with `status`,
        only those in that status. The filter runs in the table, so a turn that
        looks for open questions every second is not sent every answered one
        (each carries its input, up to 32 KB)."""
        items: List[Dict[str, Any]] = []
        kwargs: Dict[str, Any] = {
            "KeyConditionExpression": Key("pk").eq(pk) & Key("sk").begins_with(sk_prefix),
            "ConsistentRead": True,
        }
        if status is not None:
            kwargs["FilterExpression"] = Attr("status").eq(status)
        while True:
            page = self.table.query(**kwargs)
            items.extend(page.get("Items", []))
            if "LastEvaluatedKey" not in page:
                return items
            kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]

    def set_status_if(self, pk: str, sk: str, expected: str, new: str,
                      extra: Optional[Dict[str, Any]] = None, *, run_id: Optional[str] = None,
                      legacy: bool = False) -> bool:
        """Move a row from `expected` to `new`; False when it was not there.
        The condition is what makes two clicks, or a click against the hook's
        own expiry, leave exactly one answer."""
        names = {"#s": "status"}
        values: Dict[str, Any] = {":new": new, ":expected": expected}
        condition = "#s = :expected"
        if run_id is not None:
            values[":run"] = run_id
            condition += (" AND (attribute_not_exists(run_id) OR run_id = :run)" if legacy
                          else " AND run_id = :run")
        sets = ["#s = :new"]
        for i, (key, value) in enumerate((extra or {}).items()):
            names[f"#e{i}"] = key
            values[f":e{i}"] = value
            sets.append(f"#e{i} = :e{i}")
        try:
            self.table.update_item(
                Key={"pk": pk, "sk": sk},
                UpdateExpression="SET " + ", ".join(sets),
                ConditionExpression=condition,
                ExpressionAttributeNames=names,
                ExpressionAttributeValues=values,
            )
            return True
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return False
            raise
