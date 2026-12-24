#!/usr/bin/env python3
"""Put the grounding guardrail on a safeguard tier the Terraform provider cannot declare.

The aws provider (6.75) has no tier on contextual_grounding_policy_config, so the
guardrail it creates is Classic, which AWS documents for English, French and
Spanish. This rewrites the guardrail with the tier set. The request is signed and
sent by hand: the installed botocore's model may predate the field too, and would
drop it without a word.

Run by Terraform (main.tf, terraform_data.grounding_tier) after every create and
every change of threshold, because the provider's own update leaves the tier out
and so puts the guardrail back on Classic.
"""
import argparse
import json
import sys
import urllib.error
import urllib.request

import botocore.session
from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest


def call(session, region, method, guardrail_id, body=None):
    # The endpoint from botocore, not spelled out: GovCloud and China differ.
    endpoint = session.create_client("bedrock", region_name=region).meta.endpoint_url
    url = f"{endpoint}/guardrails/{guardrail_id}"
    data = json.dumps(body).encode() if body is not None else None
    request = AWSRequest(method=method, url=url, data=data, headers={"Content-Type": "application/json"})
    SigV4Auth(session.get_credentials(), "bedrock", region).add_auth(request)
    try:
        with urllib.request.urlopen(
            urllib.request.Request(url, data=data, method=method, headers=dict(request.headers)), timeout=30
        ) as response:
            return json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as error:
        sys.exit(f"{method} guardrail {guardrail_id}: HTTP {error.code} {error.read().decode(errors='replace')}")


def main():
    parser = argparse.ArgumentParser()
    for name in ("guardrail-id", "region", "tier", "name", "description", "profile"):
        parser.add_argument(f"--{name}", required=True)
    parser.add_argument("--threshold", required=True, type=float)
    args = parser.parse_args()

    session = botocore.session.get_session()
    call(session, args.region, "PUT", args.guardrail_id, {
        "name": args.name,
        "description": args.description,
        # Never shown: the server reads the score and does not replace the answer.
        "blockedInputMessaging": "-",
        "blockedOutputsMessaging": "-",
        "contextualGroundingPolicyConfig": {
            "filtersConfig": [{"type": "GROUNDING", "threshold": args.threshold}],
            "tierConfig": {"tierName": args.tier},
        },
        "crossRegionConfig": {"guardrailProfileIdentifier": args.profile},
    })
    # Said, not assumed: an API that ignored the field would leave it Classic.
    got = call(session, args.region, "GET", args.guardrail_id)
    tier = ((got.get("contextualGroundingPolicy") or {}).get("tier") or {}).get("tierName")
    if tier != args.tier:
        sys.exit(f"guardrail {args.guardrail_id} is on tier {tier!r}, wanted {args.tier!r}")
    print(f"guardrail {args.guardrail_id}: contextual grounding on {tier}")


if __name__ == "__main__":
    main()
