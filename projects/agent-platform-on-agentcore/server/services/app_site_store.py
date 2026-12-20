"""Where hosted apps are served from, and the passes that let a browser in.

One CloudFront distribution answers `*.<domain>`. Each app has two hosts:

    <app id>.<domain>            the published copy
    <app id>--preview.<domain>   the newest upload, for the owner and admins

Three things live here, and nothing else touches them:

- **Content.** A version is unpacked under `sites/<app>/<env>/v<n>-<sha>/` in the
  site bucket. A prefix is written once and never changed.
- **The pointer.** A CloudFront KeyValueStore maps a host's first label to the
  prefix it serves. The edge function reads it on every request, so changing
  the pointer switches versions and removing it takes the host down.
- **Passes.** CloudFront only serves a request that carries cookies signed with
  this deployment's key, scoped to one host and short-lived. Whether a person
  gets them is decided by AppHostingService at that moment, from the record.

Measured 2026-12-06 (docs/app-hosting.md): CloudFront checks the signature before
the edge function runs; cookies for one host are refused on another; a pointer
change reaches the edges in about 30-40 seconds.
"""
import base64
import hashlib
import hmac
import io
import json
import logging
import mimetypes
import re
import secrets
import time
import urllib.error
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Dict, List, Optional, Tuple

import boto3
from botocore.exceptions import ClientError

from services.app_bundle_service import MAX_FILE_BYTES

logger = logging.getLogger(__name__)

PREVIEW = "preview"
PRODUCTION = "production"
ENVIRONMENTS = (PREVIEW, PRODUCTION)
_PREVIEW_SUFFIX = "--preview"      # an app id never contains "--"

TICKET_SECONDS = 30
# A pass says when it was issued by not being valid before then. The edge reads
# that back (site.js ISSUED_SLACK must equal this) to refuse passes older than
# the last change to who may open the app.
ISSUED_SLACK = 60
_REVOKE_PREFIX = "nb:"             # KeyValueStore keys that are not hosts
_REVOKE_ALL = _REVOKE_PREFIX + "*"
NONCE_COOKIE = "__Host-gate"       # set by denied.html; ties a ticket to one browser
_NONCE_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
_LABEL_RE = re.compile(r"^[a-z][a-z0-9-]{1,61}[a-z0-9]$")

_TYPES = {
    ".html": "text/html; charset=utf-8", ".htm": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8", ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8", ".json": "application/json", ".map": "application/json",
    ".txt": "text/plain; charset=utf-8", ".md": "text/markdown; charset=utf-8",
    ".csv": "text/csv; charset=utf-8", ".tsv": "text/tab-separated-values; charset=utf-8",
    ".svg": "image/svg+xml", ".wasm": "application/wasm", ".webmanifest": "application/manifest+json",
    ".woff": "font/woff", ".woff2": "font/woff2", ".ttf": "font/ttf", ".otf": "font/otf",
    ".eot": "application/vnd.ms-fontobject", ".glb": "model/gltf-binary", ".gltf": "model/gltf+json",
    ".avif": "image/avif", ".webp": "image/webp",
}


class HostingNotConfigured(Exception):
    """The deployment has no app hosting (flag off or a required value missing)."""


class DeployError(Exception):
    """Content could not be put in place, or was not what the record expects."""


def content_type(path: str) -> str:
    ext = "." + path.rsplit(".", 1)[-1].lower() if "." in path else ""
    return _TYPES.get(ext) or mimetypes.guess_type(path)[0] or "application/octet-stream"


def _b64(raw: bytes) -> str:
    """CloudFront's cookie alphabet."""
    return base64.b64encode(raw).decode().replace("+", "-").replace("=", "_").replace("/", "~")


def _url64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _un64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _code(exc: ClientError) -> str:
    return exc.response.get("Error", {}).get("Code", "")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # noqa: D401 - urllib hook
        return None


def _http_get(url: str, cookie: str = "") -> Tuple[int, bytes]:
    request = urllib.request.Request(url, headers={"User-Agent": "agent-platform-app-hosting", **({"Cookie": cookie} if cookie else {})})
    try:
        with urllib.request.build_opener(_NoRedirect).open(request, timeout=15) as response:
            # All of it: the caller hashes the page, and a page may be as large
            # as a bundle lets one file be.
            return response.status, response.read(MAX_FILE_BYTES + 1)
    except urllib.error.HTTPError as exc:
        return exc.code, b""


class AppSiteStore:
    def __init__(
        self,
        *,
        bucket: str = "",
        region: str = "",
        domain: str = "",
        kvs_arn: str = "",
        key_pair_id: str = "",
        signing_secret_arn: str = "",
        session_seconds: int = 900,
        verify_seconds: float = 150,
        s3=None,
        kvs=None,
        secrets_client=None,
        fetch: Optional[Callable[[str, str], Tuple[int, bytes]]] = None,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.bucket = bucket
        self.region = region
        self.domain = (domain or "").strip().strip(".").lower()
        self.kvs_arn = kvs_arn
        self.key_pair_id = key_pair_id
        self.signing_secret_arn = signing_secret_arn
        self.session_seconds = max(60, min(int(session_seconds), 3600))
        self.verify_seconds = verify_seconds
        self._s3 = s3
        self._kvs = kvs
        self._secrets = secrets_client
        self._fetch = fetch or _http_get
        self._sleep = sleep
        self._pem: Optional[bytes] = None

    @property
    def configured(self) -> bool:
        return bool(self.bucket and self.domain and self.kvs_arn and self.key_pair_id and self.signing_secret_arn)

    def _require(self) -> None:
        if not self.configured:
            raise HostingNotConfigured("이 배포에서는 앱 호스팅이 켜져 있지 않습니다.")

    @property
    def s3(self):
        if self._s3 is None:
            self._s3 = boto3.client("s3", region_name=self.region)
        return self._s3

    @property
    def kvs(self):
        if self._kvs is None:
            # The KeyValueStore data plane is global and signs with SigV4A
            # (needs botocore[crt]); the region only picks an endpoint.
            self._kvs = boto3.client("cloudfront-keyvaluestore", region_name="us-east-1")
        return self._kvs

    # ── names ────────────────────────────────────────────────────────────────
    @staticmethod
    def label(app_id: str, environment: str) -> str:
        return app_id + (_PREVIEW_SUFFIX if environment == PREVIEW else "")

    def host(self, app_id: str, environment: str) -> str:
        return f"{self.label(app_id, environment)}.{self.domain}"

    def parent_domains(self, host: str) -> List[str]:
        """Domains above `host` a cookie could have been set for: where another
        app could plant cookies that this host's browser would send."""
        labels = host.split(".")
        return [".".join(labels[i:]) for i in range(1, len(labels) - 1)]

    def url(self, app_id: str, environment: str) -> str:
        return f"https://{self.host(app_id, environment)}/"

    def parse_host(self, host: str) -> Optional[Tuple[str, str]]:
        """(app id, environment) for one of this deployment's app hosts."""
        host = (host or "").strip().lower().rstrip(".")
        suffix = "." + self.domain
        if not self.domain or not host.endswith(suffix):
            return None
        label = host[: -len(suffix)]
        environment = PRODUCTION
        if label.endswith(_PREVIEW_SUFFIX):
            label, environment = label[: -len(_PREVIEW_SUFFIX)], PREVIEW
        # Only something that can be an app id: a wildcard here would be signed
        # into a pass for every app.
        if not _LABEL_RE.match(label) or "--" in label:
            return None
        return label, environment

    @staticmethod
    def prefix(app_id: str, environment: str, n: int, sha256: str) -> str:
        return f"{app_id}/{environment}/v{n}-{sha256[:12]}"

    # ── content ──────────────────────────────────────────────────────────────
    def deploy(self, app_id: str, environment: str, n: int, sha256: str, zip_bytes: bytes) -> str:
        """Unpack a validated bundle under its own prefix. Returns the prefix."""
        self._require()
        prefix = self.prefix(app_id, environment, n, sha256)
        archive = zipfile.ZipFile(io.BytesIO(zip_bytes))
        names = [name for name in archive.namelist() if not name.endswith("/")]
        if "index.html" not in names:
            raise DeployError("번들에 index.html 이 없습니다.")

        archive_bytes = {name: archive.read(name) for name in names}

        def put(name: str) -> None:
            self.s3.put_object(
                Bucket=self.bucket, Key=f"sites/{prefix}/{name}", Body=archive_bytes[name],
                ContentType=content_type(name),
                # A PDF can carry script of its own; the browser saves it
                # instead of running it in the app's origin.
                **({"ContentDisposition": "attachment"} if name.lower().endswith(".pdf") else {}),
                # The browser asks again each time: a pass that has run out must
                # not be papered over by a copy the browser kept.
                CacheControl="no-cache",
            )

        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(put, names))
        return prefix

    def content_present(self, prefix: str) -> bool:
        try:
            self.s3.head_object(Bucket=self.bucket, Key=f"sites/{prefix}/index.html")
            return True
        except ClientError as exc:
            if _code(exc) in ("404", "NoSuchKey", "NotFound"):
                return False
            raise

    def _delete_prefix(self, prefix: str) -> None:
        token: Optional[str] = None
        while True:
            page = self.s3.list_objects_v2(
                Bucket=self.bucket, Prefix=prefix, **({"ContinuationToken": token} if token else {})
            )
            keys = [{"Key": item["Key"]} for item in page.get("Contents", [])]
            if keys:
                response = self.s3.delete_objects(Bucket=self.bucket, Delete={"Objects": keys, "Quiet": True})
                if response.get("Errors"):
                    raise DeployError("게시 파일 일부를 삭제하지 못했습니다.")
            token = page.get("NextContinuationToken")
            if not token:
                return

    def prune(self, app_id: str, environment: str, keep: List[str]) -> None:
        """Remove this environment's content other than `keep` (prefixes)."""
        base = f"sites/{app_id}/{environment}/"
        page = self.s3.list_objects_v2(Bucket=self.bucket, Prefix=base, Delimiter="/")
        for entry in page.get("CommonPrefixes", []):
            prefix = entry["Prefix"][len("sites/"):].rstrip("/")
            if prefix not in keep:
                self._delete_prefix(entry["Prefix"])

    # ── pointer ──────────────────────────────────────────────────────────────
    def _write(self, change: Callable[[str], None]) -> None:
        """One KeyValueStore write. The store takes one writer at a time (an
        ETag per change), and two server tasks may be writing."""
        last: Optional[ClientError] = None
        for attempt in range(6):
            etag = self.kvs.describe_key_value_store(KvsARN=self.kvs_arn)["ETag"]
            try:
                change(etag)
                return
            except ClientError as exc:
                if _code(exc) in ("AccessDeniedException", "ResourceNotFoundException"):
                    raise
                last = exc
                self._sleep(0.3 * (attempt + 1))
        raise last  # type: ignore[misc]

    def pointer(self, app_id: str, environment: str) -> Optional[str]:
        try:
            return self.kvs.get_key(KvsARN=self.kvs_arn, Key=self.label(app_id, environment))["Value"]
        except ClientError as exc:
            if _code(exc) == "ResourceNotFoundException":
                return None
            raise

    def point(self, app_id: str, environment: str, prefix: str) -> None:
        self._require()
        key = self.label(app_id, environment)
        self._write(lambda etag: self.kvs.put_key(KvsARN=self.kvs_arn, IfMatch=etag, Key=key, Value=prefix))

    def unpoint(self, app_id: str, environment: str) -> None:
        """Stop serving the host. Missing is fine."""
        key = self.label(app_id, environment)

        def change(etag: str) -> None:
            try:
                self.kvs.delete_key(KvsARN=self.kvs_arn, IfMatch=etag, Key=key)
            except ClientError as exc:
                if _code(exc) != "ResourceNotFoundException":
                    raise
        self._write(change)

    def labels(self) -> List[str]:
        out: List[str] = []
        token: Optional[str] = None
        while True:
            page = self.kvs.list_keys(KvsARN=self.kvs_arn, **({"NextToken": token} if token else {}))
            out += [item["Key"] for item in page.get("Items", []) if not item["Key"].startswith(_REVOKE_PREFIX)]
            token = page.get("NextToken")
            if not token:
                return out

    def delete_app(self, app_id: str) -> None:
        """Take both hosts down, then remove the content."""
        for environment in ENVIRONMENTS:
            self.unpoint(app_id, environment)
        # The name can be taken again at once, by someone else. Passes for the
        # old app must not open the new one, so the stamp is renewed, not removed.
        self.revoke(app_id)
        self._delete_prefix(f"sites/{app_id}/")

    def stamps(self) -> Dict[str, int]:
        """{app id: when its passes were last revoked}, without the everyone-stamp."""
        out: Dict[str, int] = {}
        token: Optional[str] = None
        while True:
            page = self.kvs.list_keys(KvsARN=self.kvs_arn, **({"NextToken": token} if token else {}))
            for item in page.get("Items", []):
                key = item["Key"]
                if key.startswith(_REVOKE_PREFIX) and key != _REVOKE_ALL:
                    try:
                        out[key[len(_REVOKE_PREFIX):]] = int(item["Value"])
                    except ValueError:
                        out[key[len(_REVOKE_PREFIX):]] = 0
            token = page.get("NextToken")
            if not token:
                return out

    def forget_stamp(self, app_id: str) -> None:
        self._drop(_REVOKE_PREFIX + app_id)

    def _drop(self, key: str) -> None:
        def change(etag: str) -> None:
            try:
                self.kvs.delete_key(KvsARN=self.kvs_arn, IfMatch=etag, Key=key)
            except ClientError as exc:
                if _code(exc) != "ResourceNotFoundException":
                    raise
        self._write(change)

    # ── revocation ───────────────────────────────────────────────────────────
    def revoke(self, app_id: Optional[str] = None) -> None:
        """Passes issued before now stop working: for one app, or (no app) for
        every app. The edge sends their holders back through the platform, which
        decides again; people still allowed notice nothing."""
        self._require()
        key = _REVOKE_PREFIX + app_id if app_id else _REVOKE_ALL
        stamp = int(time.time()) + 1

        def write(etag: str) -> None:
            # A delayed retry from another task must never roll back a newer stamp.
            try:
                current = self.kvs.get_key(KvsARN=self.kvs_arn, Key=key)["Value"]
            except ClientError as exc:
                if _code(exc) != "ResourceNotFoundException":
                    raise
            else:
                if int(current) >= stamp:
                    return
            self.kvs.put_key(KvsARN=self.kvs_arn, IfMatch=etag, Key=key, Value=str(stamp))
        self._write(write)
        logger.info("app.revoke app=%s", app_id or "*")

    # ── passes ───────────────────────────────────────────────────────────────
    def _key_pem(self) -> bytes:
        if self._pem is None:
            client = self._secrets or boto3.client("secretsmanager", region_name=self.region)
            self._pem = client.get_secret_value(SecretId=self.signing_secret_arn)["SecretString"].encode()
        return self._pem

    def cookies(self, host: str, seconds: Optional[int] = None, issued_at: Optional[int] = None) -> Dict[str, str]:
        """Signed cookies that open exactly `host`, for `seconds`.

        `issued_at` is when the decision to let the person in was made (the
        ticket's time), not when the cookies are cut: a revocation between the
        two must still catch them."""
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding

        if self.parse_host(host) is None:
            raise ValueError("not an app host")       # never sign for anything else
        now = int(time.time())
        expires = now + (self.session_seconds if seconds is None else seconds)
        policy = json.dumps(
            {"Statement": [{"Resource": f"https://{host}/*", "Condition": {
                "DateLessThan": {"AWS:EpochTime": expires},
                # Signed, so the edge can trust it as the time of issue.
                "DateGreaterThan": {"AWS:EpochTime": (now if issued_at is None else min(int(issued_at), now)) - ISSUED_SLACK},
            }}]},
            separators=(",", ":"),
        ).encode()
        key = serialization.load_pem_private_key(self._key_pem(), password=None)
        # SHA-1 is what CloudFront's signed-cookie scheme specifies.
        signature = key.sign(policy, padding.PKCS1v15(), hashes.SHA1())  # noqa: S303
        return {
            "CloudFront-Policy": _b64(policy),
            "CloudFront-Signature": _b64(signature),
            "CloudFront-Key-Pair-Id": self.key_pair_id,
        }

    def _ticket_key(self) -> bytes:
        return hashlib.sha256(b"app-hosting-ticket\n" + self._key_pem()).digest()

    @staticmethod
    def nonce_ok(nonce: str) -> bool:
        return bool(_NONCE_RE.match(nonce or ""))

    @staticmethod
    def _nonce_mark(nonce: str) -> str:
        return hashlib.sha256(b"app-hosting-nonce\n" + nonce.encode()).hexdigest()[:32]

    def ticket(self, host: str, sub: str, nonce: str) -> str:
        """A short-lived token the platform hands the browser to carry to the
        app's own host, where it is exchanged for cookies. `nonce` is the value
        the app host left in that browser's cookie jar: the ticket only works
        where that cookie is, so it is no use pasted into someone else's
        browser."""
        if not self.nonce_ok(nonce):
            raise ValueError("bad nonce")
        now = int(time.time())
        body = _url64(json.dumps(
            {"h": host, "s": sub, "i": now, "e": now + TICKET_SECONDS,
             "n": secrets.token_urlsafe(12), "b": self._nonce_mark(nonce)},
            separators=(",", ":"),
        ).encode())
        mac = _url64(hmac.new(self._ticket_key(), body.encode(), hashlib.sha256).digest())
        return f"{body}.{mac}"

    def check_ticket(self, token: str, nonce: str) -> Optional[Dict[str, str]]:
        """{"host", "sub", "id", "issued"} for a ticket this deployment issued, that has
        not run out, presented by the browser it was issued to; None otherwise."""
        try:
            body, mac = (token or "").split(".")
            expected = _url64(hmac.new(self._ticket_key(), body.encode(), hashlib.sha256).digest())
            if not hmac.compare_digest(mac, expected):
                return None
            data = json.loads(_un64(body))
            if int(data["e"]) < time.time() or self.parse_host(data["h"]) is None:
                return None
            if not self.nonce_ok(nonce) or not hmac.compare_digest(str(data["b"]), self._nonce_mark(nonce)):
                return None
            return {"host": data["h"], "sub": str(data.get("s", "")), "id": str(data["n"]), "issued": int(data["i"])}
        except Exception:
            return None

    # ── proof ────────────────────────────────────────────────────────────────
    def closed_to_strangers(self, host: str) -> Tuple[bool, str]:
        """An unsigned request must not get content."""
        try:
            status, _ = self._fetch(f"https://{host}/", "")
        except Exception as exc:
            return False, f"확인 요청 실패: {exc}"
        if status == 200:
            return False, "로그인 없이 페이지가 열렸습니다."
        return True, str(status)

    def serves(self, host: str, index_sha256: str, *, agree: int = 3) -> Tuple[bool, str]:
        """Wait until the host answers a signed request with this index.html.

        A pointer change reaches the edges over tens of seconds and they do not
        switch together, so one matching answer is not enough: `agree` in a row.
        """
        cookie = "; ".join(f"{k}={v}" for k, v in self.cookies(host, 300).items())
        deadline = time.time() + self.verify_seconds
        streak, detail = 0, ""
        while True:
            matched = False
            try:
                status, body = self._fetch(f"https://{host}/?_={secrets.token_hex(4)}", cookie)
                matched = status == 200 and hashlib.sha256(body).hexdigest() == index_sha256
                if not matched:
                    detail = f"HTTP {status}" if status != 200 else "이전 내용이 응답했습니다"
            except Exception as exc:
                detail = str(exc)
            streak = streak + 1 if matched else 0
            if streak >= agree:
                return True, ""
            # A run of matching answers is allowed to finish past the deadline.
            if not matched and time.time() >= deadline:
                return False, detail or "시간 초과"
            self._sleep(2)
