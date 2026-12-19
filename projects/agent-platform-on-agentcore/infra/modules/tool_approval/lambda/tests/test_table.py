"""The hook's real table operations, with DynamoDB stubbed: the conditions are
what make one answer win, so they are checked on the request itself."""
import boto3
import pytest
from botocore.exceptions import ClientError
from botocore.stub import Stubber

from handler import _Table


@pytest.fixture
def table(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test")
    resource = boto3.resource("dynamodb", region_name="us-east-1").Table("approvals")
    sent = []
    # The parameters as the code passed them (the stubber answers before any
    # request is built, so there is no wire body to read).
    resource.meta.client.meta.events.register(
        "provide-client-params.dynamodb", lambda params, **_: sent.append(dict(params)))
    stubber = Stubber(resource.meta.client)
    stubber.activate()
    return _Table(resource), stubber, sent


def test_a_question_is_written_only_if_none_exists(table):
    t, stubber, sent = table
    stubber.add_response("put_item", {})
    assert t.put_if_absent({"pk": "SESSION#s", "sk": "CALL#c", "status": "PENDING"}) is True
    assert sent[0]["ConditionExpression"] == "attribute_not_exists(sk)"


def test_an_existing_question_is_reported_not_overwritten(table):
    t, stubber, _ = table
    stubber.add_client_error("put_item", "ConditionalCheckFailedException")
    assert t.put_if_absent({"pk": "SESSION#s", "sk": "CALL#c", "status": "PENDING"}) is False


def test_expiry_is_written_only_over_a_pending_question(table):
    t, stubber, sent = table
    stubber.add_response("update_item", {})
    assert t.set_status_if("SESSION#s", "CALL#c", "PENDING", "EXPIRED") is True
    assert sent[0]["ConditionExpression"] == "#s = :expected"
    assert sent[0]["ExpressionAttributeValues"] == {":new": "EXPIRED", ":expected": "PENDING"}


def test_an_answer_that_landed_first_makes_the_expiry_lose(table):
    t, stubber, _ = table
    stubber.add_client_error("update_item", "ConditionalCheckFailedException")
    assert t.set_status_if("SESSION#s", "CALL#c", "PENDING", "EXPIRED") is False


def test_other_table_failures_are_raised_so_the_hook_refuses(table):
    t, stubber, _ = table
    stubber.add_client_error("update_item", "InternalServerError")
    with pytest.raises(ClientError):
        t.set_status_if("SESSION#s", "CALL#c", "PENDING", "EXPIRED")
    stubber.add_client_error("put_item", "InternalServerError")
    with pytest.raises(ClientError):
        t.put_if_absent({"pk": "SESSION#s", "sk": "CALL#c"})


def test_reads_are_strongly_consistent(table):
    t, stubber, sent = table
    stubber.add_response("get_item", {"Item": {"pk": {"S": "SESSION#s"}, "sk": {"S": "CALL#c"}, "status": {"S": "ALLOWED"}}})
    assert t.get("SESSION#s", "CALL#c")["status"] == "ALLOWED"
    assert sent[0]["ConsistentRead"] is True
