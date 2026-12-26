"""In-memory stand-ins for app-hosting tests: a repository that enforces the
revision check, a site store whose S3, KeyValueStore and edge are in memory, and
an S3 that is a dict."""
import copy
import io
import zipfile
import uuid
from typing import Any, Dict, List, Optional

from core.auth import AuthUser
from models.hosted_app import HostedApp
from repositories.app_repository import Conflict
from botocore.exceptions import ClientError

from services.app_hosting_service import AppHostingService
from services.app_site_store import AppSiteStore

PAGE = b"<!doctype html><html><head><title>t</title></head><body>hi</body></html>"

ADMIN = AuthUser(sub="adm1", username="admin@example.com", email="admin@example.com", groups=["admin"], role="admin")
ADMIN2 = AuthUser(sub="adm2", username="admin2@example.com", email="admin2@example.com", groups=["admin"], role="admin")
OWNER = AuthUser(sub="own1", username="owner@example.com", email="owner@example.com", groups=["user", "team:hr"], role="user")
MEMBER = AuthUser(sub="mem1", username="member@example.com", email="member@example.com", groups=["user", "team:hr"], role="user")
OUTSIDER = AuthUser(sub="out1", username="outsider@example.com", email="outsider@example.com", groups=["user", "team:sales"], role="user")


def bundle(extra: Optional[Dict[str, bytes]] = None, page: bytes = PAGE) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("index.html", page)
        for path, body in (extra or {}).items():
            archive.writestr(path, body)
    return buffer.getvalue()


class FakeRepo:
    def __init__(self):
        self.items: Dict[str, HostedApp] = {}

    def get(self, app_id):
        app = self.items.get(app_id)
        return copy.deepcopy(app) if app else None

    def list(self):
        return [copy.deepcopy(a) for a in self.items.values()]

    def create(self, app):
        if app.app_id in self.items:
            raise Conflict("이미 사용 중입니다.")
        app.rev = 1
        app.created_at = app.created_at or "2026-12-06T00:00:00+00:00"
        app.updated_at = _now()
        self.items[app.app_id] = copy.deepcopy(app)
        return app

    def save(self, app):
        stored = self.items.get(app.app_id)
        if stored is None or stored.rev != app.rev:
            raise Conflict("다른 작업이 먼저 바꿨습니다.")
        app.rev += 1
        app.updated_at = _now()
        self.items[app.app_id] = copy.deepcopy(app)
        return app

    def delete(self, app):
        if self.items[app.app_id].rev != app.rev:
            raise Conflict("stale delete")
        self.items.pop(app.app_id)

    def queue_global_revocation(self):
        self.revocation = uuid.uuid4().hex
        return self.revocation

    def pending_global_revocation(self):
        return getattr(self, "revocation", None)

    def finish_global_revocation(self, token):
        if self.pending_global_revocation() == token:
            self.revocation = None

    def use_ticket(self, ticket_id, expires_at):
        used = self.__dict__.setdefault("tickets", set())
        if ticket_id in used:
            return False
        used.add(ticket_id)
        return True


NONCE = "n0nce-0123456789abcdef"      # what the app host's page leaves in a browser


def _now():
    from models.knowledge import now_iso
    return now_iso()


class FakeS3:
    def __init__(self):
        self.objects: Dict[str, bytes] = {}

    def put_object(self, Bucket, Key, Body, **_):
        self.objects[Key] = Body

    def get_object(self, Bucket, Key):
        return {"Body": io.BytesIO(self.objects[Key])}

    def copy_object(self, Bucket, Key, CopySource):
        self.objects[Key] = self.objects[CopySource["Key"]]

    def list_objects_v2(self, Bucket, Prefix, StartAfter=""):
        keys = sorted(k for k in self.objects if k.startswith(Prefix) and k > StartAfter)
        return {"Contents": [{"Key": k} for k in keys[:1000]], "IsTruncated": len(keys) > 1000}

    def delete_object(self, Bucket, Key):
        self.objects.pop(Key, None)


class FakeKvs:
    """The CloudFront KeyValueStore: label -> content prefix, one ETag per write."""

    def __init__(self):
        self.items: Dict[str, str] = {}
        self.etag = 0
        self.writes: List[str] = []

    def describe_key_value_store(self, KvsARN):
        return {"ETag": str(self.etag)}

    def _check(self, IfMatch):
        if IfMatch != str(self.etag):
            raise ClientError({"Error": {"Code": "ConflictException", "Message": "stale"}}, "write")
        self.etag += 1

    def get_key(self, KvsARN, Key):
        if Key not in self.items:
            raise ClientError({"Error": {"Code": "ResourceNotFoundException", "Message": "no key"}}, "GetKey")
        return {"Value": self.items[Key]}

    def put_key(self, KvsARN, IfMatch, Key, Value):
        self._check(IfMatch)
        self.items[Key] = Value
        self.writes.append(f"put:{Key}")

    def delete_key(self, KvsARN, IfMatch, Key):
        self._check(IfMatch)
        if Key not in self.items:
            raise ClientError({"Error": {"Code": "ResourceNotFoundException", "Message": "no key"}}, "DeleteKey")
        del self.items[Key]
        self.writes.append(f"delete:{Key}")

    def list_keys(self, KvsARN, **_):
        return {"Items": [{"Key": key, "Value": value} for key, value in self.items.items()]}


class FakeSiteS3(FakeS3):
    def __init__(self):
        super().__init__()
        self.meta: Dict[str, Dict[str, Any]] = {}

    def put_object(self, Bucket, Key, Body, **kwargs):
        self.objects[Key] = Body
        self.meta[Key] = kwargs

    def head_object(self, Bucket, Key):
        if Key not in self.objects:
            raise ClientError({"Error": {"Code": "404", "Message": "Not Found"}}, "HeadObject")
        return {}

    def list_objects_v2(self, Bucket, Prefix, Delimiter=None, **_):
        keys = sorted(k for k in self.objects if k.startswith(Prefix))
        if Delimiter:
            folders = sorted({Prefix + k[len(Prefix):].split("/")[0] + "/" for k in keys if "/" in k[len(Prefix):]})
            return {"CommonPrefixes": [{"Prefix": f} for f in folders]}
        return {"Contents": [{"Key": k} for k in keys]}

    def delete_objects(self, Bucket, Delete):
        for item in Delete["Objects"]:
            self.objects.pop(item["Key"], None)
        return {}


_KEY_PEM: Optional[str] = None


def key_pem() -> str:
    global _KEY_PEM
    if _KEY_PEM is None:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        _KEY_PEM = key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        ).decode()
    return _KEY_PEM


class FakeSecrets:
    def get_secret_value(self, SecretId):
        return {"SecretString": key_pem()}


class Edge:
    """CloudFront as a browser meets it: no cookie, no content; otherwise the
    file the host's pointer leads to. The switches simulate what can go wrong."""

    def __init__(self, s3: FakeSiteS3, kvs: FakeKvs, domain: str):
        self.s3, self.kvs, self.domain = s3, kvs, domain
        self.open_to_strangers = False   # the gate is broken
        self.stale = False               # edges keep answering with the old content
        self.requests: List[str] = []

    def fetch(self, url: str, cookie: str = ""):
        host = url.split("//", 1)[1].split("/", 1)[0]
        self.requests.append(("signed " if cookie else "anonymous ") + host)
        if not cookie and not self.open_to_strangers:
            return 403, b""
        prefix = self.kvs.items.get(host[: -len(self.domain) - 1])
        if prefix is None:
            return 404, b""
        if self.stale:
            return 200, b"old page"
        body = self.s3.objects.get(f"sites/{prefix}/index.html")
        return (200, body) if body is not None else (404, b"")


def make_store(**overrides):
    site, kvs = FakeSiteS3(), FakeKvs()
    edge = Edge(site, kvs, "apps.example.com")
    kwargs = dict(
        bucket="site-bucket", region="ap-northeast-1", domain="apps.example.com", kvs_arn="arn:kvs",
        key_pair_id="K123", signing_secret_arn="arn:secret", session_seconds=900, verify_seconds=0,
        s3=site, kvs=kvs, secrets_client=FakeSecrets(), fetch=edge.fetch, sleep=lambda _: None,
    )
    kwargs.update(overrides)
    store = AppSiteStore(**kwargs)
    store.edge = edge
    return store


class FakeTeams:
    def __init__(self, names=("hr", "sales")):
        self._names = set(names)
        self.enabled = True

    def names(self):
        return set(self._names)


class FakeAudit:
    def __init__(self):
        self.entries: List[Dict[str, Any]] = []

    def record(self, actor, action, target, **kwargs):
        self.entries.append({"actor": actor.sub, "action": action, "target": target, **kwargs})

    def actions(self):
        return [e["action"] for e in self.entries]


class Directory:
    def __init__(self):
        self.admins: Any = ["adm1", "adm2"]
        self.members: Dict[str, Any] = {"hr": ["own1", "mem1"], "sales": ["out1"]}

    def admin_subs(self):
        if isinstance(self.admins, Exception):
            raise self.admins
        return list(self.admins)

    def team_member_subs(self, team):
        value = self.members.get(team, [])
        if isinstance(value, Exception):
            raise value
        return list(value)


def make_service(**overrides):
    repo, store, s3, teams, audit, directory = FakeRepo(), make_store(), FakeS3(), FakeTeams(), FakeAudit(), Directory()
    kwargs = dict(
        repository=repo, store=store, bucket="apps-bucket", region="ap-northeast-1", enabled=True,
        teams=teams, team_member_subs=directory.team_member_subs, audit=audit, s3=s3,
    )
    kwargs.update(overrides)
    service = AppHostingService(**kwargs)
    store = service.store
    service.fakes = type("Fakes", (), dict(
        repo=repo, store=store, s3=s3, teams=teams, audit=audit, directory=directory,
        kvs=store._kvs, site=store._s3, edge=getattr(store, "edge", None),
    ))
    return service


def created(service, user=OWNER, app_id="demo", body: Optional[bytes] = None):
    """Create an app and run its first converge, as the route does."""
    app = service.create(user, app_id, "Demo", "", body or bundle(), "demo.zip")
    service.converge(app.app_id)
    return service.repository.get(app.app_id)
