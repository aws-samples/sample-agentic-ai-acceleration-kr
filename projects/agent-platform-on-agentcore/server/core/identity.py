"""Stable platform principal keys shared by token verification, directory reads and migrations."""
import hashlib
import json


def cognito_issuer(region: str, pool_id: str) -> str:
    return f"https://cognito-idp.{region}.amazonaws.com/{pool_id}"


def principal_id(issuer: str, subject: str) -> str:
    """A bounded, path-safe AgentCore actor ID and DynamoDB owner key.

    The verifier accepts either trailing-slash spelling of the same authority.
    JSON encodes the pair unambiguously even for punctuation or Unicode subjects.
    """
    if not issuer or not subject:
        raise ValueError("Both issuer and subject are required")
    pair = json.dumps([issuer.rstrip("/"), subject], ensure_ascii=False, separators=(",", ":"))
    return "p1-" + hashlib.sha256(pair.encode("utf-8")).hexdigest()
