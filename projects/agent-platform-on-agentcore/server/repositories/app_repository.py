"""Hosted-app repository — one DynamoDB item per app, keyed by `app_id`.

Every write after creation names the revision it read (`rev`). Two server tasks
— or a person and the reconciler — acting on one app at once would otherwise
interleave "narrow the rule" with "deploy", which is the ordering the whole
feature depends on. The loser gets `Conflict` and does nothing.
"""
import json
import uuid
from typing import List, Optional

from botocore.exceptions import ClientError

from models.hosted_app import HostedApp
from models.knowledge import now_iso
from repositories.base import DynamoDBRepository


class Conflict(Exception):
    """The app changed since it was read, or already exists."""


def _to_item(app: HostedApp) -> dict:
    # The document is stored as one JSON string beside the few attributes that
    # are filtered or conditioned on. Nested lists of versions and findings would
    # otherwise need Decimal handling in both directions for no query benefit.
    return {
        "app_id": app.app_id,
        "owner_sub": app.owner_sub,
        "status": app.status,
        **({"deletion_id": app.deletion_id} if app.deletion_id else {}),
        "rev": app.rev,
        "updated_at": app.updated_at,
        "doc": app.model_dump_json(),
    }


def _from_item(item: dict) -> HostedApp:
    app = HostedApp(**json.loads(item["doc"]))
    app.rev = int(item.get("rev", app.rev))
    return app


class AppRepository(DynamoDBRepository):
    def get(self, app_id: str) -> Optional[HostedApp]:
        item = self.table.get_item(Key={"app_id": app_id}, ConsistentRead=True).get("Item")
        return _from_item(item) if item and "doc" in item else None

    def list(self) -> List[HostedApp]:
        apps: List[HostedApp] = []
        kwargs: dict = {}
        while True:
            page = self.table.scan(**kwargs)
            apps.extend(_from_item(item) for item in page.get("Items", []) if "doc" in item)
            last = page.get("LastEvaluatedKey")
            if not last:
                return sorted(apps, key=lambda a: a.created_at)
            kwargs["ExclusiveStartKey"] = last

    def create(self, app: HostedApp) -> HostedApp:
        app.rev = 1
        app.created_at = app.created_at or now_iso()
        app.updated_at = now_iso()
        try:
            self.table.put_item(Item=_to_item(app), ConditionExpression="attribute_not_exists(app_id)")
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                raise Conflict(f"'{app.app_id}' 이름은 이미 사용 중입니다.") from exc
            raise
        return app

    def save(self, app: HostedApp) -> HostedApp:
        """Write `app` if nobody wrote since it was read; bumps `rev`."""
        read_rev = app.rev
        app.rev = read_rev + 1
        app.updated_at = now_iso()
        try:
            self.table.put_item(
                Item=_to_item(app),
                ConditionExpression="#rev = :read",
                ExpressionAttributeNames={"#rev": "rev"},
                ExpressionAttributeValues={":read": read_rev},
            )
        except ClientError as exc:
            app.rev = read_rev
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                raise Conflict("다른 작업이 먼저 이 앱을 바꿨습니다. 새로 고친 뒤 다시 시도하세요.") from exc
            raise
        return app

    def delete(self, app: HostedApp) -> None:
        try:
            self.table.delete_item(
                Key={"app_id": app.app_id},
                ConditionExpression="#rev = :rev AND deletion_id = :id",
                ExpressionAttributeNames={"#rev": "rev"},
                ExpressionAttributeValues={":rev": app.rev, ":id": app.deletion_id},
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                raise Conflict("앱의 삭제 작업이 변경됐습니다.") from exc
            raise

    def queue_global_revocation(self) -> str:
        token = uuid.uuid4().hex
        self.table.put_item(Item={"app_id": "revocation#global", "token": token})
        return token

    def pending_global_revocation(self) -> Optional[str]:
        item = self.table.get_item(Key={"app_id": "revocation#global"}, ConsistentRead=True).get("Item")
        return item["token"] if item else None

    def finish_global_revocation(self, token: str) -> None:
        try:
            self.table.delete_item(Key={"app_id": "revocation#global"},
                                   ConditionExpression="#t = :t", ExpressionAttributeNames={"#t": "token"},
                                   ExpressionAttributeValues={":t": token})
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise

    def use_ticket(self, ticket_id: str, expires_at: int) -> bool:
        """Mark a ticket as used. False if it already was: a ticket is good once.

        Kept in the apps table under a key no app id can have; `expires` is the
        table's TTL attribute, and `list` skips these rows.
        """
        try:
            self.table.put_item(
                Item={"app_id": f"ticket#{ticket_id}", "expires": int(expires_at)},
                ConditionExpression="attribute_not_exists(app_id)",
            )
            return True
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return False
            raise
