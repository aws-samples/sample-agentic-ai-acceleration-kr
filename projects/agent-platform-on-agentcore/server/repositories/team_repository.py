"""Teams and the org audit ledger — one table, a few key shapes.

`pk = "TEAM", sk = <name>`: one row per team, platform-made or written from outside.
Listing every team is one Query; there is no Scan here.

`pk = "AUDIT#<yyyy-mm>", sk = "<iso-ts>#<id>"`: what admins did on the
Organization page. Month-sharded so a range read is one Query per month and the
sort key orders by time; the id suffix keeps two writes in the same millisecond
apart.

`pk = "DIRECTORY", sk = "version"`: a counter every write to the people
directory bumps, so each server task can tell its cached copy of the pool is
stale (services/org_directory_service.py).

`pk = "BUDGET"`: the daily cost limits that are not a team's own —
`sk = "default"` (org-wide per-person default) and `sk = "U#<sub>"` (one
person's override). See services/budget_service.py.

`pk = "TOOL"`, `sk = <gateway tool name>`: the marks an admin put on a tool
(`write`, `team_only`, `updated_by`, `updated_at`). A tool with neither mark has
no row. See services/tool_attribute_service.py.

`pk = "GRANT"`, `sk = "<sub>#<tool>"`: one person's time-limited right to one
write / team-only tool (status, reason, expires_at, purge_at TTL). One person's
rows are a `begins_with("<sub>#")` Query. See services/tool_grant_service.py.

Membership is NOT stored here (see services/org_directory_service.py).
"""
import json
from decimal import Decimal
from uuid import uuid4
from typing import Any, Dict, List, Optional

from boto3.dynamodb.conditions import Attr, Key
from botocore.exceptions import ClientError

from repositories.base import DynamoDBRepository

TEAM_PK = "TEAM"


def _to_dynamo(item: Dict[str, Any]) -> Dict[str, Any]:
    """boto3's resource layer rejects Python floats; numbers go in as Decimal."""
    return json.loads(json.dumps(item), parse_float=Decimal)


class TeamRepository(DynamoDBRepository):
    def list_teams(self) -> List[Dict[str, Any]]:
        items: List[Dict[str, Any]] = []
        kwargs: Dict[str, Any] = {"KeyConditionExpression": Key("pk").eq(TEAM_PK), "ConsistentRead": True}
        while True:
            resp = self.table.query(**kwargs)
            items.extend(self._strip(i) for i in resp.get("Items") or [])
            key = resp.get("LastEvaluatedKey")
            if not key:
                return items
            kwargs["ExclusiveStartKey"] = key

    def get_team(self, name: str) -> Optional[Dict[str, Any]]:
        item = self.table.get_item(Key={"pk": TEAM_PK, "sk": name}).get("Item")
        return self._strip(item) if item else None

    def put_team(self, item: Dict[str, Any]) -> None:
        row = {k: v for k, v in item.items() if v is not None}
        row["pk"], row["sk"] = TEAM_PK, item["name"]
        self.table.put_item(Item=_to_dynamo(row))

    def delete_team(self, name: str) -> None:
        self.table.delete_item(Key={"pk": TEAM_PK, "sk": name})

    def directory_version(self) -> int:
        item = self.table.get_item(
            Key={"pk": "DIRECTORY", "sk": "version"}, ConsistentRead=True
        ).get("Item") or {}
        return int(item.get("v") or 0)

    def bump_directory_version(self) -> None:
        self.table.update_item(
            Key={"pk": "DIRECTORY", "sk": "version"},
            UpdateExpression="ADD v :one",
            ExpressionAttributeValues={":one": 1},
        )

    def append_audit(self, entry: Dict[str, Any]) -> None:
        at = str(entry["at"])
        row = {k: v for k, v in entry.items() if v is not None}
        row["pk"] = f"AUDIT#{at[:7]}"
        row["sk"] = f"{at}#{entry['id']}"
        self.table.put_item(Item=_to_dynamo(row))

    def list_audit(self, month: str, start_iso: str, end_iso: str) -> List[Dict[str, Any]]:
        items: List[Dict[str, Any]] = []
        kwargs: Dict[str, Any] = {
            "KeyConditionExpression": Key("pk").eq(f"AUDIT#{month}") & Key("sk").between(start_iso, end_iso + "#~"),
            "ScanIndexForward": False,
        }
        while True:
            resp = self.table.query(**kwargs)
            items.extend(self._strip(i) for i in resp.get("Items") or [])
            key = resp.get("LastEvaluatedKey")
            if not key:
                return items
            kwargs["ExclusiveStartKey"] = key

    # Small settings rows that are neither a team nor an audit entry (today:
    # `pk = "BUDGET"`, the cost limits). Keyed access only; `list_items` is one
    # partition, so it stays a bounded Query.
    def get_item(self, pk: str, sk: str, *, consistent: bool = False) -> Optional[Dict[str, Any]]:
        item = self.table.get_item(Key={"pk": pk, "sk": sk}, ConsistentRead=consistent).get("Item")
        return self._strip(item) if item else None

    def put_item(self, pk: str, sk: str, fields: Dict[str, Any]) -> None:
        row = {k: v for k, v in fields.items() if v is not None}
        row["pk"], row["sk"] = pk, sk
        self.table.put_item(Item=_to_dynamo(row))

    def delete_item(self, pk: str, sk: str) -> None:
        self.table.delete_item(Key={"pk": pk, "sk": sk})

    def compare_item(self, pk: str, sk: str, expected: Optional[dict], fields: Optional[dict]) -> bool:
        """Replace or delete only the observed revision. None expects an absent row/attribute."""
        condition = Attr("pk").exists() if expected is not None else Attr("pk").not_exists()
        for name, value in (expected or {}).items():
            condition &= Attr(name).not_exists() if value is None else Attr(name).eq(value)
        key = {"pk": pk, "sk": sk}
        try:
            if fields is None:
                self.table.delete_item(Key=key, ConditionExpression=condition)
            else:
                item = {k: v for k, v in fields.items() if v is not None}
                self.table.put_item(Item=_to_dynamo({**item, **key}), ConditionExpression=condition)
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise
        return True

    def commit_tool_policy(self, changes, previous_generation):
        """Atomically publish tool marks and the generation their Cedar writer must apply."""
        generation = int(previous_generation or 0) + 1
        state = {"TableName": self.table_name, "Item": {
            "pk": "GOVERNANCE", "sk": "platform-forbid", "generation": generation}}
        if previous_generation is None:
            state["ConditionExpression"] = "attribute_not_exists(pk)"
        else:
            state.update(ConditionExpression="#g = :previous", ExpressionAttributeNames={"#g": "generation"},
                         ExpressionAttributeValues={":previous": previous_generation})
        items = [{"Put": state}]
        for tool, fields in changes:
            key = {"pk": "TOOL", "sk": tool}
            if fields is None:
                items.append({"Delete": {"TableName": self.table_name, "Key": key}})
            else:
                items.append({"Put": {"TableName": self.table_name, "Item": {**key, **fields}}})
        self.dynamodb.meta.client.transact_write_items(TransactItems=items, ClientRequestToken=uuid4().hex)
        return generation

    def list_items(self, pk: str, prefix: str = "", consistent: bool = False) -> Dict[str, Dict[str, Any]]:
        """Every row of one partition (or only those whose sort key starts with
        `prefix`), keyed by sort key. `consistent` sees a write made just before."""
        items: Dict[str, Dict[str, Any]] = {}
        condition = Key("pk").eq(pk)
        if prefix:
            condition = condition & Key("sk").begins_with(prefix)
        kwargs: Dict[str, Any] = {"KeyConditionExpression": condition}
        if consistent:
            kwargs["ConsistentRead"] = True
        while True:
            resp = self.table.query(**kwargs)
            for item in resp.get("Items") or []:
                items[str(item["sk"])] = self._strip(item)
            key = resp.get("LastEvaluatedKey")
            if not key:
                return items
            kwargs["ExclusiveStartKey"] = key

    @staticmethod
    def _strip(item: Dict[str, Any]) -> Dict[str, Any]:
        return {k: v for k, v in item.items() if k not in ("pk", "sk")}
