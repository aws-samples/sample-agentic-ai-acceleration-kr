#!/usr/bin/env python3
"""The cookie-signing key for app hosting, kept out of Terraform state.

    ensure --secret ARN --region R --generation N
        Make sure the secret holds a key for generation N. If no version of the
        secret is labelled `gen-N`, generate an RSA key and store it as the
        current version with that label. Otherwise do nothing. Prints nothing
        about the key.

    public --secret ARN --region R
        Print {"public_key": "<PEM>"} for the current version, for Terraform's
        `external` data source. Reads only.

The private key goes from `openssl` to Secrets Manager through pipes: it is
never written to disk and never returned to Terraform.
"""
import argparse
import json
import subprocess
import sys

import boto3


def _openssl(args, stdin=None):
    done = subprocess.run(["openssl", *args], input=stdin, capture_output=True, check=False)
    if done.returncode != 0:
        sys.exit(f"openssl {args[0]} failed: {done.stderr.decode(errors='replace')[:300]}")
    return done.stdout


def ensure(client, secret, generation):
    label = f"gen-{generation}"
    stages = client.describe_secret(SecretId=secret).get("VersionIdsToStages", {})
    if any(label in names for names in stages.values()):
        return
    pem = _openssl(["genrsa", "2048"])
    client.put_secret_value(SecretId=secret, SecretString=pem.decode(), VersionStages=["AWSCURRENT", label])


def public(client, secret):
    pem = client.get_secret_value(SecretId=secret)["SecretString"].encode()
    out = _openssl(["rsa", "-pubout"], stdin=pem).decode()
    if "BEGIN PUBLIC KEY" not in out:
        sys.exit("openssl did not return a public key")
    print(json.dumps({"public_key": out}))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["ensure", "public"])
    parser.add_argument("--secret", required=True)
    parser.add_argument("--region", required=True)
    parser.add_argument("--generation", default="1")
    args = parser.parse_args()
    client = boto3.client("secretsmanager", region_name=args.region)
    if args.action == "ensure":
        ensure(client, args.secret, args.generation)
    else:
        public(client, args.secret)


if __name__ == "__main__":
    main()
