"""ensure_bucket adopts only a bucket this account owns.

HeadBucket answers 200 to any bucket the caller can read, so a bucket another
account created as `<project>-builtin-tools-<account>` with an open policy was
adopted and received every browser screenshot. The S3 client is stubbed with
botocore's Stubber, which also validates each call against the S3 model.
"""
import os
import sys

import boto3
import pytest
from botocore.stub import ANY, Stubber

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import deploy  # noqa: E402

ACCOUNT = "123456789012"
NAMES = deploy.Names("bap", "us-west-2", ACCOUNT)
OWNER = {"Bucket": NAMES.bucket, "ExpectedBucketOwner": ACCOUNT}


def _s3():
    client = boto3.client("s3", region_name="us-west-2",
                          aws_access_key_id="x", aws_secret_access_key="x")
    return client, Stubber(client)


def test_an_owned_bucket_is_adopted_with_the_owner_checked():
    s3, stub = _s3()
    stub.add_response("head_bucket", {}, OWNER)
    with stub:
        assert deploy.ensure_bucket(s3, NAMES) == NAMES.bucket
    stub.assert_no_pending_responses()


def test_another_accounts_bucket_is_refused():
    """403 from the owner check, then CreateBucket says the name is taken."""
    s3, stub = _s3()
    stub.add_client_error("head_bucket", "403", http_status_code=403, expected_params=OWNER)
    stub.add_client_error("create_bucket", "BucketAlreadyExists", http_status_code=409)
    with stub, pytest.raises(SystemExit, match="another AWS account"):
        deploy.ensure_bucket(s3, NAMES)


def test_our_bucket_without_list_permission_is_still_ours():
    s3, stub = _s3()
    stub.add_client_error("head_bucket", "403", http_status_code=403, expected_params=OWNER)
    stub.add_client_error("create_bucket", "BucketAlreadyOwnedByYou", http_status_code=409)
    with stub:
        assert deploy.ensure_bucket(s3, NAMES) == NAMES.bucket


def test_a_missing_bucket_is_created_and_locked_down():
    s3, stub = _s3()
    stub.add_client_error("head_bucket", "404", http_status_code=404, expected_params=OWNER)
    stub.add_response("create_bucket", {}, {
        "Bucket": NAMES.bucket,
        "CreateBucketConfiguration": {"LocationConstraint": "us-west-2"},
    })
    stub.add_response("put_public_access_block", {}, {"Bucket": NAMES.bucket,
                      "PublicAccessBlockConfiguration": ANY})
    stub.add_response("put_bucket_lifecycle_configuration", {}, {"Bucket": NAMES.bucket,
                      "LifecycleConfiguration": ANY})
    with stub:
        assert deploy.ensure_bucket(s3, NAMES) == NAMES.bucket
    stub.assert_no_pending_responses()
