"""The invocation-log sidecar bucket is used only when this account owns it.

Stubber validates every call's parameters against the S3 model, so a call that loses
ExpectedBucketOwner fails here as an unexpected-params error.
"""

import importlib.util
import pathlib

import boto3
import pytest
from botocore.stub import ANY, Stubber

SCRIPT = pathlib.Path(__file__).resolve().parents[1] / "provision_bedrock_invocation_logging.py"
spec = importlib.util.spec_from_file_location("invlog", SCRIPT)
invlog = importlib.util.module_from_spec(spec)
spec.loader.exec_module(invlog)

ACCT = "111122223333"
REGION = "ap-northeast-2"
BUCKET = invlog.bucket_name(ACCT, REGION)
OWNER = {"Bucket": BUCKET, "ExpectedBucketOwner": ACCT}


@pytest.fixture
def s3(monkeypatch):
    client = boto3.client(
        "s3", region_name=REGION, aws_access_key_id="x", aws_secret_access_key="x"
    )
    monkeypatch.setattr(invlog.boto3, "client", lambda *a, **k: client)
    with Stubber(client) as stub:
        yield stub
        stub.assert_no_pending_responses()


def _configure(stub):
    for op in (
        "put_bucket_ownership_controls",
        "put_public_access_block",
        "put_bucket_versioning",
        "put_bucket_encryption",
        "put_bucket_lifecycle_configuration",
        "put_bucket_policy",
    ):
        stub.add_response(op, {}, {**OWNER, **{k: ANY for k in _extra(op)}})


def _extra(op):
    return {
        "put_bucket_ownership_controls": ["OwnershipControls"],
        "put_public_access_block": ["PublicAccessBlockConfiguration"],
        "put_bucket_versioning": ["VersioningConfiguration"],
        "put_bucket_encryption": ["ServerSideEncryptionConfiguration"],
        "put_bucket_lifecycle_configuration": ["LifecycleConfiguration"],
        "put_bucket_policy": ["Policy"],
    }[op]


def _create_params():
    return {
        "Bucket": BUCKET,
        "ObjectOwnership": "BucketOwnerEnforced",
        "CreateBucketConfiguration": {"LocationConstraint": REGION},
    }


def test_owned_bucket_is_reused_and_every_write_names_the_owner(s3):
    s3.add_response("head_bucket", {}, OWNER)
    _configure(s3)
    assert invlog.ensure_bucket(ACCT, REGION, None, 30, dry=False) == BUCKET


def test_foreign_bucket_is_refused_and_nothing_is_written(s3):
    s3.add_client_error("head_bucket", "403", http_status_code=403, expected_params=OWNER)
    s3.add_client_error(
        "create_bucket", "BucketAlreadyExists", http_status_code=409,
        expected_params=_create_params(),
    )
    with pytest.raises(SystemExit):
        invlog.ensure_bucket(ACCT, REGION, None, 30, dry=False)


def test_own_bucket_without_list_permission_is_used(s3):
    s3.add_client_error("head_bucket", "403", http_status_code=403, expected_params=OWNER)
    s3.add_client_error(
        "create_bucket", "BucketAlreadyOwnedByYou", http_status_code=409,
        expected_params=_create_params(),
    )
    _configure(s3)
    assert invlog.ensure_bucket(ACCT, REGION, None, 30, dry=False) == BUCKET


def test_missing_bucket_is_created(s3):
    s3.add_client_error("head_bucket", "404", http_status_code=404, expected_params=OWNER)
    s3.add_response("create_bucket", {}, _create_params())
    _configure(s3)
    assert invlog.ensure_bucket(ACCT, REGION, None, 30, dry=False) == BUCKET


def test_name_taken_between_check_and_create_is_refused(s3):
    s3.add_client_error("head_bucket", "404", http_status_code=404, expected_params=OWNER)
    s3.add_client_error(
        "create_bucket", "BucketAlreadyExists", http_status_code=409,
        expected_params=_create_params(),
    )
    with pytest.raises(SystemExit):
        invlog.ensure_bucket(ACCT, REGION, None, 30, dry=False)


def test_delete_does_not_touch_a_foreign_bucket(s3):
    s3.add_client_error("head_bucket", "403", http_status_code=403, expected_params=OWNER)
    invlog._delete_bucket(REGION, BUCKET, ACCT)  # no list/delete call is stubbed


def test_delete_names_the_owner_on_every_call(s3):
    s3.add_response("head_bucket", {}, OWNER)
    s3.add_response(
        "list_object_versions",
        {"Versions": [{"Key": "k", "VersionId": "v"}]},
        OWNER,
    )
    s3.add_response("delete_objects", {}, {**OWNER, "Delete": ANY})
    s3.add_response("delete_bucket", {}, OWNER)
    invlog._delete_bucket(REGION, BUCKET, ACCT)
