"""Hosted apps: the record, the operations on it, and keeping what is served equal to it.

Shape of every change:

    1. `_claim` — read the app, apply the change to the *record* and mark it
       `provisioning`, in one conditional write. A second operation on the same
       app is refused until this one settles.
    2. `converge` — make the site store match the record. One code path, used by
       every operation and by the reconciler:

           unpack the version under its own prefix → point the host at it
               → wait until the host really answers with it, and prove an
                 unsigned request is turned away → only then record it as served

Who may open an app is not provisioned anywhere. It is decided from the record
each time a browser asks for a pass (`open_ticket`), so narrowing an audience,
removing someone from a team or suspending an app needs nothing to be pushed
out: it holds from the next pass, and passes are short-lived.

Closed is the default at every branch: an unreadable directory, a bundle whose
digest changed in storage, a host that answers a stranger — each stops the
operation rather than proceeding with less.
"""
import asyncio
import hashlib
import io
import logging
import re
import threading
import time
import uuid
import zipfile
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

import boto3
from botocore.exceptions import ClientError

from core.auth import AuthUser
from models.hosted_app import (
    MAX_VERSIONS_KEPT,
    STATUS_DELETING,
    STATUS_ERROR,
    STATUS_LIVE,
    STATUS_PROVISIONING,
    STATUS_SUSPENDED,
    THUMB_FAILED,
    THUMB_OK,
    VIS_ORG,
    VIS_PRIVATE,
    VIS_TEAM,
    VISIBILITIES,
    AppVersion,
    BundleReport,
    HostedApp,
    PublishBody,
    PublishRequest,
    VersionSource,
    app_id_problem,
    upload_name,
)
from models.knowledge import now_iso
from repositories.app_repository import Conflict
from services import app_bundle_service
from services.app_site_store import (
    ENVIRONMENTS,
    PREVIEW,
    PRODUCTION,
    DeployError,
    HostingNotConfigured,
)

logger = logging.getLogger(__name__)

# An operation that has not written for this long is taken to have died with its
# task (a redeploy mid-converge); the next caller may take the app over.
STALE_SECONDS = 30 * 60


class AppNotFound(LookupError):
    pass


class AppForbidden(PermissionError):
    pass


class AppBusy(RuntimeError):
    pass


class AppInvalid(ValueError):
    pass


class RevocationPending(RuntimeError):
    """The narrower policy is stored and its edge update will be retried."""


class _GateBreach(Exception):
    """Content is being served and the gate is not turning anonymous requests away."""


def _age_seconds(iso: str) -> float:
    try:
        then = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return float("inf")
    if then.tzinfo is None:
        then = then.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - then).total_seconds()


class AppHostingService:
    def __init__(
        self,
        *,
        repository=None,
        store=None,
        bucket: str = "",
        region: str = "",
        enabled: bool = False,
        teams=None,
        team_member_subs: Optional[Callable[[str], List[str]]] = None,
        person: Optional[Callable[[str], Any]] = None,
        people_known: Optional[Callable[[], bool]] = None,
        audit=None,
        emails: Optional[Callable[[List[str]], Dict[str, str]]] = None,
        max_apps: int = 20,
        max_apps_per_user: int = 3,
        self_approval: bool = False,
        s3=None,
        thumbnailer=None,
    ):
        self.repository = repository
        # Where content is served from and who signs the passes (AppSiteStore).
        self.store = store
        # The bucket of validated bundles (zips), the store of record.
        self.bucket = bucket
        self.region = region
        self.enabled = enabled
        self.teams = teams
        self._team_member_subs = team_member_subs
        self._person = person
        self._people_known = people_known
        self.audit = audit
        self._emails = emails
        self.max_apps = max_apps
        self.max_apps_per_user = max_apps_per_user
        self.self_approval = self_approval
        self._s3 = s3
        # Takes the picture on each card (AppThumbnailer). None: no pictures.
        self.thumbnailer = thumbnailer
        self._backfilling = threading.Lock()
        self.backfill_thread: Optional[threading.Thread] = None
        self.last_reconcile: Dict[str, Any] = {}
        self._team_view: Dict[str, frozenset] = {}

    def _email_of(self, sub: str, fallback: str = "") -> str:
        """The person's email from the directory. The access token the server
        is called with carries no email claim, so `AuthUser.email` is empty for
        Cognito sign-ins."""
        if "@" in (fallback or ""):
            return fallback
        if self._emails is not None and sub:
            try:
                return self._emails([sub]).get(sub) or fallback
            except Exception:
                logger.warning("Directory lookup failed for %s", sub, exc_info=True)
        return fallback

    def _label(self, user: AuthUser) -> str:
        return self._email_of(user.sub, user.email or user.username)

    # ── configuration ────────────────────────────────────────────────────────
    @property
    def configured(self) -> bool:
        return bool(
            self.enabled and self.repository is not None and self.bucket
            and self.store is not None and self.store.configured
        )

    def _require(self) -> None:
        if not self.configured:
            raise HostingNotConfigured("이 배포에서는 앱 호스팅이 켜져 있지 않습니다.")

    @property
    def s3(self):
        if self._s3 is None:
            self._s3 = boto3.client("s3", region_name=self.region)
        return self._s3

    def _teams_enabled(self) -> bool:
        return bool(self.teams is not None and getattr(self.teams, "enabled", False))

    def _team_names(self) -> set:
        return set(self.teams.names()) if self._teams_enabled() else set()

    # ── who may do what ──────────────────────────────────────────────────────
    @staticmethod
    def can_manage(app: HostedApp, user: AuthUser) -> bool:
        return user.is_admin or (bool(user.sub) and user.sub == app.owner_sub)

    def can_view(self, app: HostedApp, user: AuthUser, *, memberships: Optional[Dict[str, bool]] = None) -> bool:
        """Listed for `user` exactly when the gate would let them in."""
        if self.can_manage(app, user):
            return True
        if app.is_suspended or app.status == STATUS_DELETING or app.published_version is None:
            return False
        # Not until production actually serves the published version.
        if app.served.get(PRODUCTION) != app.published_version:
            return False
        if app.visibility == VIS_ORG:
            return True
        if app.visibility == VIS_TEAM and app.team:
            if memberships is None:
                return self._in_team(user, app.team)
            if app.team not in memberships:
                memberships[app.team] = self._in_team(user, app.team)
            return memberships[app.team]
        return False

    def view(self, app: HostedApp, user: AuthUser) -> Dict[str, Any]:
        manage = self.can_manage(app, user)
        status = app.status
        if status == STATUS_PROVISIONING and _age_seconds(app.updated_at) > STALE_SECONDS:
            status = STATUS_ERROR
        out: Dict[str, Any] = {
            "app_id": app.app_id,
            "title": app.title or app.app_id,
            "description": app.description,
            "owner_email": self._email_of(app.owner_sub, app.owner_email),
            "visibility": app.visibility,
            "team": app.team,
            "status": status,
            "url": self.store.url(app.app_id, PRODUCTION) if self._up(app, PRODUCTION) else "",
            "published_version": app.published_version,
            "updated_at": app.updated_at,
            "created_at": app.created_at,
            "can_manage": manage,
            "is_owner": bool(user.sub) and user.sub == app.owner_sub,
            "thumbnail_version": self.thumbnail_version(app, user),
        }
        if manage:
            out.update({
                "step": app.step,
                "error": app.error if status == STATUS_ERROR else None,
                "stalled": status != app.status,
                "preview_url": self.store.url(app.app_id, PREVIEW) if self._up(app, PREVIEW) else "",
                "preview_version": app.preview_version,
                "served": app.served,
                "versions": [v.model_dump() for v in sorted(app.versions, key=lambda v: -v.n)],
                "pending": app.pending.model_dump() if app.pending else None,
                "suspended_at": app.suspended_at,
                "suspended_reason": app.suspended_reason,
                "drift": app.drift,
                "reconciled_at": app.reconciled_at,
            })
        return out

    @staticmethod
    def _up(app: HostedApp, environment: str) -> bool:
        return app.served.get(environment) is not None and not app.is_suspended

    # ── thumbnails ───────────────────────────────────────────────────────────
    @staticmethod
    def _thumb_key(app_id: str, n: int) -> str:
        return f"thumbs/{app_id}/v{n}.jpg"

    def _thumb_candidates(self, app: HostedApp, user: AuthUser) -> List[int]:
        """Versions whose picture `user` may see, best first: exactly the ones
        they could open. Everyone who sees the card sees the published copy;
        the preview is the owner's and admins', as its host is."""
        if app.is_suspended:
            return []
        out: List[int] = []
        if app.published_version is not None and app.served.get(PRODUCTION) == app.published_version:
            out.append(app.published_version)
        if self.can_manage(app, user) and app.preview_version is not None \
                and app.served.get(PREVIEW) == app.preview_version and app.preview_version not in out:
            out.append(app.preview_version)
        return out

    def thumbnail_version(self, app: HostedApp, user: AuthUser) -> Optional[int]:
        for n in self._thumb_candidates(app, user):
            version = app.version(n)
            if version is not None and version.thumbnail == THUMB_OK:
                return n
        return None

    def thumbnail(self, user: AuthUser, app_id: str, n: int) -> bytes:
        """The picture of version `n`, to a caller who may see that version.
        Anything else answers as missing, like an app the caller cannot see."""
        app = self.get_for(app_id, user)
        version = app.version(n)
        if n not in self._thumb_candidates(app, user) or version is None or version.thumbnail != THUMB_OK:
            raise AppNotFound("썸네일이 없습니다.")
        try:
            return self.s3.get_object(Bucket=self.bucket, Key=self._thumb_key(app_id, n))["Body"].read()
        except ClientError as exc:
            raise AppNotFound("썸네일이 없습니다.") from exc

    def capture_thumbnails(self, app_id: str) -> None:
        """Photograph each served version that has no picture yet. Best effort
        and after the fact: the app is already live, and a failure here only
        leaves its card with the drawn placeholder."""
        if self.thumbnailer is None or not getattr(self.thumbnailer, "configured", False):
            return
        try:
            app = self.repository.get(app_id)
        except Exception:
            logger.warning("Could not read app %s for its thumbnail", app_id, exc_info=True)
            return
        if app is None or app.status != STATUS_LIVE or app.is_suspended:
            return
        for environment in ENVIRONMENTS:
            n = app.served.get(environment)
            version = app.version(n)
            if version is None or not version.wants_thumbnail:
                continue
            tries = version.thumbnail_tries
            host = self.store.host(app_id, environment)
            try:
                image = self.thumbnailer.capture(self.store.url(app_id, environment), self.store.cookies(host, 300))
                self.s3.put_object(Bucket=self.bucket, Key=self._thumb_key(app_id, n), Body=image,
                                   ContentType="image/jpeg")
                result = THUMB_OK
                logger.info("app.thumbnail app=%s v%s env=%s bytes=%s", app_id, n, environment, len(image))
            except Exception as exc:
                result = THUMB_FAILED
                logger.warning("Thumbnail of %s v%s (%s) failed: %s", app_id, n, environment, exc)
            # Re-read: the record may have moved on while the browser worked.
            # Lost to a concurrent write, the try is not counted and the next
            # pass takes it again.
            current = self.repository.get(app_id)
            target = current.version(n) if current is not None else None
            if target is None or target.thumbnail == THUMB_OK or target.thumbnail_tries != tries:
                continue
            target.thumbnail = result
            if result == THUMB_FAILED:
                target.thumbnail_tries += 1
            self._save_quietly(current)
            app = self.repository.get(app_id) or app

    # ── opening an app ───────────────────────────────────────────────────────
    def may_open(self, app: HostedApp, user: AuthUser, environment: str) -> bool:
        """Whether `user` gets a pass for this host right now.

        The preview is the owner's and admins'. The published copy follows the
        record's audience, and only once it serves the published version: an
        audience is granted to a version, not to whatever was there before.
        """
        if app.revocation_pending or app.is_suspended or app.status in (STATUS_SUSPENDED, STATUS_DELETING):
            return False
        want = app.preview_version if environment == PREVIEW else app.published_version
        if want is None or app.served.get(environment) != want:
            return False
        standing = self._standing(user)
        if standing is None:
            return False
        if standing or (bool(user.sub) and user.sub == app.owner_sub):
            return True
        if environment == PREVIEW:
            return False
        if app.visibility == VIS_ORG:
            return True
        if app.visibility == VIS_TEAM and app.team:
            return self._in_team(user, app.team)
        return False

    def _standing(self, user: AuthUser) -> Optional[bool]:
        """Who the directory says this person is now: True for an admin, False
        for anyone else, None for someone who may not open anything (disabled,
        deleted, or unknowable). The token is up to an hour old; a role taken
        away or an account disabled since then must not get a new pass."""
        # Only Cognito has a live directory here. An OIDC directory row is a
        # previous login and can name an admin role the verified token no longer has.
        if not user.uses_cognito_directory:
            return user.is_admin
        if self._person is None or (self._people_known is not None and not self._people_known()):
            return user.is_admin                    # no directory in this deployment
        try:
            person = self._person(user.sub) if user.sub else None
        except Exception:
            logger.warning("Directory unreadable for %s; refusing the pass", user.sub, exc_info=True)
            return None
        if person is None:
            return None
        if not getattr(person, "enabled", True):
            return None
        return getattr(person, "role", "") == "admin"

    def _in_team(self, user: AuthUser, team: str) -> bool:
        """Use live Cognito membership or the verified OIDC token mapped on this request."""
        if not user.uses_cognito_directory or self._team_member_subs is None:
            # The verifier mapped this token's group IDs to the current team definitions.
            return team in user.teams
        try:
            return bool(user.sub) and user.sub in set(self._team_member_subs(team))
        except Exception:
            logger.warning("Members of team %s unreadable; refusing the pass", team, exc_info=True)
            return False

    def require_admin_now(self, user: AuthUser) -> None:
        """Admin decisions are made on the directory's answer, not the token's:
        an admin demoted or disabled within the hour must not decide anything."""
        if self._standing(user) is not True:
            raise AppForbidden("관리자 권한이 필요합니다.")

    def open_ticket(self, user: AuthUser, host: str, path: str = "/", nonce: str = "") -> str:
        """The address that lets `user`'s browser into an app host, or
        AppNotFound. A host the caller may not open and one that does not exist
        answer alike."""
        self._require()
        parsed = self.store.parse_host(host)
        if parsed is None:
            raise AppNotFound("앱이 없습니다.")
        app_id, environment = parsed
        app = self.repository.get(app_id)
        if app is None or not self.may_open(app, user, environment):
            logger.info("app.open refused app=%s env=%s sub=%s", app_id, environment, user.sub)
            raise AppNotFound("앱이 없거나 열 권한이 없습니다.")
        if not self.store.nonce_ok(nonce):
            # The app's own page starts every visit and leaves the nonce; a
            # request without one did not come that way.
            raise AppInvalid("앱 주소에서 다시 여세요.")
        host = self.store.host(app_id, environment)
        logger.info("app.open app=%s env=%s sub=%s", app_id, environment, user.sub)
        self._record(user, "app.open", app_id, after={"environment": environment})
        from urllib.parse import urlencode
        params = {"ticket": self.store.ticket(host, user.sub, nonce), "path": safe_path(path)}
        launch = re.fullmatch(r"v2-([0-9a-f]{12})[0-9a-f]{48}", nonce)
        if launch:
            params["attempt"] = launch.group(1)
        query = urlencode(params)
        return f"https://{host}/__gate/enter?{query}"

    def enter(self, ticket: str, path: str = "/", nonce: str = "") -> Tuple[str, Dict[str, str], int, str]:
        """Exchange a ticket for the host's cookies: (where to go, cookies, max
        age, host). `nonce` is the cookie the app host left in this browser."""
        self._require()
        data = self.store.check_ticket(ticket, nonce)
        if data is None:
            raise AppForbidden("입장권이 유효하지 않습니다. 플랫폼에서 앱을 다시 여세요.")
        # Good once. Checked after the signature so a forged ticket writes nothing.
        if not self.repository.use_ticket(data["id"], int(time.time()) + 3600):
            raise AppForbidden("이미 사용한 입장권입니다. 플랫폼에서 앱을 다시 여세요.")
        # Re-read the record: the ticket was cut seconds ago, but a suspension
        # in between must win.
        app_id, _ = self.store.parse_host(data["host"])
        app = self.repository.get(app_id)
        if app is None or app.revocation_pending or app.is_suspended or app.status in (STATUS_SUSPENDED, STATUS_DELETING):
            raise AppNotFound("앱이 없습니다.")
        # The pass is dated from the ticket: whatever revoked passes since the
        # platform said yes also revokes this one.
        cookies = self.store.cookies(data["host"], issued_at=data["issued"])
        return safe_path(path), cookies, self.store.session_seconds, data["host"]

    # ── revocation ───────────────────────────────────────────────────────────
    def _flush_app_revocation(self, app: HostedApp) -> None:
        if app.revocation_pending:
            try:
                self.store.revoke(app.app_id)
                app.revocation_pending = False
                self.repository.save(app)
            except Exception as exc:
                app.revocation_pending = True
                raise RevocationPending("권한 변경을 저장했습니다. 기존 입장권 회수를 재시도합니다.") from exc

    def people_changed(self, why: str) -> None:
        """Someone left a team, lost a role, or was disabled or deleted. Which
        apps that touches is not worth working out: every pass is re-decided."""
        if not self.configured:
            return
        try:
            token = self.repository.queue_global_revocation()
        except Exception:
            # A DynamoDB outage need not delay a successful edge revocation.
            self.store.revoke(None)
            return
        try:
            self.store.revoke(None)
            self.repository.finish_global_revocation(token)
        except Exception:
            logger.error("Hosted-app revocation queued for retry (%s)", why, exc_info=True)

    # ── reads ────────────────────────────────────────────────────────────────
    def _get(self, app_id: str) -> HostedApp:
        app = self.repository.get(app_id)
        if app is None:
            raise AppNotFound("앱이 없습니다.")
        return app

    def get_for(self, app_id: str, user: AuthUser, *, manage: bool = False) -> HostedApp:
        """404 for an app the caller may not see at all; 403 for one they may
        see but not change (routes/knowledge.py explains the two shapes)."""
        self._require()
        app = self._get(app_id)
        if not self.can_view(app, user):
            raise AppNotFound("앱이 없습니다.")
        if manage and not self._may_manage_now(app, user):
            raise AppForbidden("이 앱을 바꿀 권한이 없습니다.")
        return app

    def _may_manage_now(self, app: HostedApp, user: AuthUser) -> bool:
        """Changing someone else's app as an admin is decided by the directory,
        as the admin decisions are; the owner's own changes are not."""
        if not self.can_manage(app, user):
            return False
        if bool(user.sub) and user.sub == app.owner_sub:
            return True
        return self._standing(user) is True

    def list_visible(self, user: AuthUser) -> List[HostedApp]:
        self._require()
        memberships: Dict[str, bool] = {}  # one live Cognito read per team in this request
        return [app for app in self.repository.list() if self.can_view(app, user, memberships=memberships)]

    def quota(self, user: AuthUser, apps: Optional[List[HostedApp]] = None) -> Dict[str, int]:
        apps = self.repository.list() if apps is None else apps
        return {
            "used": len(apps),
            "limit": self.max_apps,
            "mine": sum(1 for a in apps if a.owner_sub == user.sub),
            "per_user": self.max_apps_per_user,
        }

    # ── audit ────────────────────────────────────────────────────────────────
    def _record(self, actor: Optional[AuthUser], action: str, app_id: str, **kwargs) -> None:
        if self.audit is None:
            return
        who = actor or AuthUser(sub="system", username="system", email="system")
        if actor is not None and "@" not in (actor.email or ""):
            # The access token carries no email; the ledger should still name a person.
            who = actor.model_copy(update={"email": self._label(actor)})
        self.audit.record(who, action, f"app:{app_id}", **kwargs)

    # ── bundles ──────────────────────────────────────────────────────────────
    @staticmethod
    def validate(body: bytes, filename: str) -> BundleReport:
        report, _ = app_bundle_service.validate(body, filename)
        return report

    @staticmethod
    def _key(app_id: str, n: int) -> str:
        return f"apps/{app_id}/v{n}.zip"

    def _store(self, app_id: str, n: int, bundle: app_bundle_service.ValidatedBundle) -> None:
        self.s3.put_object(
            Bucket=self.bucket, Key=self._key(app_id, n), Body=bundle.zip_bytes,
            ContentType="application/zip", Metadata={"sha256": bundle.sha256},
        )

    def version_files(self, user: AuthUser, app_id: str, n: int) -> List[Dict[str, Any]]:
        """The files version `n` is made of, as stored: [{"path", "size"}].
        Read from the bundle, so versions from before anything was recorded
        about their contents are answered too."""
        app = self.get_for(app_id, user, manage=True)
        if app.version(n) is None:
            raise AppNotFound(f"버전 {n} 이 없습니다.")
        try:
            body = self.s3.get_object(Bucket=self.bucket, Key=self._key(app_id, n))["Body"].read()
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") in ("NoSuchKey", "404"):
                raise AppNotFound(f"버전 {n} 의 보관본이 없습니다.") from exc
            raise
        entries = zipfile.ZipFile(io.BytesIO(body)).infolist()
        return [{"path": e.filename, "size": e.file_size}
                for e in sorted(entries, key=lambda e: e.filename) if not e.is_dir()]

    def _bundle(self, app: HostedApp, n: int) -> bytes:
        """The stored bundle for version `n`, only if it is still what was validated."""
        version = app.version(n)
        if version is None:
            raise DeployError(f"버전 {n} 이 없습니다.")
        body = self.s3.get_object(Bucket=self.bucket, Key=self._key(app.app_id, n))["Body"].read()
        if hashlib.sha256(body).hexdigest() != version.sha256:
            raise DeployError(f"보관된 번들(v{n})이 검사 때와 다릅니다. 배포하지 않습니다.")
        if not app_bundle_service.csp_intact(body):
            raise DeployError(f"보관된 번들(v{n})에 보안 정책이 빠져 있습니다. 배포하지 않습니다.")
        return body

    def _new_version(self, app: HostedApp, user: AuthUser, bundle: app_bundle_service.ValidatedBundle,
                     filename: str = "", source: Optional[VersionSource] = None) -> AppVersion:
        version = AppVersion(
            n=app.latest_version + 1,
            sha256=bundle.sha256,
            upload_sha256=bundle.upload_sha256,
            size=bundle.report.size,
            files=bundle.report.files,
            uploaded_by=user.sub,
            uploaded_by_email=self._label(user),
            uploaded_at=now_iso(),
            filename=upload_name(filename),
            source=source,
            warnings=bundle.report.warnings,
            external_refs=bundle.report.external_refs,
        )
        return version

    @staticmethod
    def _trim(app: HostedApp) -> None:
        """Keep the newest versions plus any an environment or a request names."""
        pinned = {app.preview_version, app.published_version, app.pending.version if app.pending else None}
        ordered = sorted(app.versions, key=lambda v: -v.n)
        keep = [v for i, v in enumerate(ordered) if i < MAX_VERSIONS_KEPT or v.n in pinned]
        app.versions = sorted(keep, key=lambda v: v.n)

    # ── claiming ─────────────────────────────────────────────────────────────
    def _claim(self, app: HostedApp, step: str, mutate: Optional[Callable[[HostedApp], None]] = None,
               *, force: bool = False) -> HostedApp:
        """Take the app for one operation. `force` takes it from an operation
        that is still running; that one stops at its next save (its revision is
        gone). Only closing an app may do this."""
        if app.status == STATUS_DELETING:
            raise AppBusy("삭제 중인 앱입니다.")
        if not force and app.status == STATUS_PROVISIONING and _age_seconds(app.updated_at) <= STALE_SECONDS:
            raise AppBusy("다른 작업이 진행 중입니다. 끝난 뒤 다시 시도하세요.")
        if mutate is not None:
            mutate(app)
        app.status = STATUS_PROVISIONING
        app.step = step
        app.error = None
        try:
            return self.repository.save(app)
        except Conflict as exc:
            raise AppBusy(str(exc)) from exc

    # ── operations ───────────────────────────────────────────────────────────
    def create(self, user: AuthUser, app_id: str, title: str, description: str,
               body: bytes, filename: str, source: Optional[VersionSource] = None) -> HostedApp:
        self._require()
        app_id = (app_id or "").strip().lower()
        problem = app_id_problem(app_id)
        if problem:
            raise AppInvalid(problem)
        report, bundle = app_bundle_service.validate(body, filename)
        if bundle is None:
            raise AppInvalid("번들 검사를 통과하지 못했습니다: " + " / ".join(report.errors[:5]))
        existing = self.repository.list()
        if len(existing) >= self.max_apps:
            raise AppInvalid(f"호스팅 앱이 상한({self.max_apps}개)에 도달했습니다. 관리자에게 문의하세요.")
        if not user.is_admin and sum(1 for a in existing if a.owner_sub == user.sub) >= self.max_apps_per_user:
            raise AppInvalid(f"한 사람이 올릴 수 있는 앱은 {self.max_apps_per_user}개까지입니다.")

        app = HostedApp(
            app_id=app_id,
            title=(title or app_id).strip()[:80],
            description=(description or "").strip()[:500],
            owner_sub=user.sub,
            owner_email=self._label(user),
            status=STATUS_PROVISIONING,
            step="queued",
        )
        version = self._new_version(app, user, bundle, filename, source)
        app.versions = [version]
        app.preview_version = version.n
        try:
            app = self.repository.create(app)  # claims the name
        except Conflict as exc:
            raise AppInvalid(str(exc)) from exc
        try:
            self._store(app_id, version.n, bundle)
        except Exception as exc:
            self._fail(app, "store", f"번들을 보관하지 못했습니다: {exc}")
            raise
        self._record(user, "app.create", app_id, after={
            "title": app.title, "version": version.n, "sha256": version.sha256,
            "files": version.files, "size": version.size,
        })
        return app

    def add_version(self, user: AuthUser, app_id: str, body: bytes, filename: str,
                    source: Optional[VersionSource] = None) -> HostedApp:
        app = self.get_for(app_id, user, manage=True)
        report, bundle = app_bundle_service.validate(body, filename)
        if bundle is None:
            raise AppInvalid("번들 검사를 통과하지 못했습니다: " + " / ".join(report.errors[:5]))
        version = self._new_version(app, user, bundle, filename, source)

        def mutate(a: HostedApp) -> None:
            a.versions.append(version)
            a.preview_version = version.n
            self._trim(a)

        # Stored only once the claim holds: an upload that raced this one for the
        # same version number is refused by the claim and never overwrites the
        # zip the record points at.
        pictured = {v.n for v in app.versions if v.thumbnail == THUMB_OK}
        app = self._claim(app, "queued", mutate)
        try:
            self._store(app_id, version.n, bundle)
        except Exception as exc:
            self._fail(app, "store", f"번들을 보관하지 못했습니다: {exc}")
            raise
        for n in pictured - {v.n for v in app.versions}:   # trimmed away
            try:
                self.s3.delete_object(Bucket=self.bucket, Key=self._thumb_key(app_id, n))
            except ClientError:
                logger.warning("Could not delete thumbnail of %s v%s", app_id, n, exc_info=True)
        self._record(user, "app.version", app_id, after={
            "version": version.n, "sha256": version.sha256, "files": version.files, "size": version.size,
        })
        return app

    def publish(self, user: AuthUser, app_id: str, req: PublishBody) -> HostedApp:
        """Change who the published copy is open to, and which version it is.

        private — immediately (it only narrows).
        team    — immediately, to a team the caller belongs to (admins: any).
        org     — an admin's decision. From anyone else, and from an admin about
                  their own app unless self-approval is on, it becomes a request.
        """
        app = self.get_for(app_id, user, manage=True)
        if req.visibility not in VISIBILITIES:
            raise AppInvalid("알 수 없는 공개 범위입니다.")
        if app.is_suspended:
            raise AppInvalid("중지된 앱은 공개 범위를 바꿀 수 없습니다.")
        version = req.version if req.version is not None else app.latest_version
        if app.version(version) is None:
            raise AppInvalid(f"버전 {version} 이 없습니다.")

        if req.visibility == VIS_PRIVATE:
            def mutate(a: HostedApp) -> None:
                a.visibility, a.team, a.pending = VIS_PRIVATE, None, None
                a.revocation_pending = True
            before = {"visibility": app.visibility, "team": app.team}
            app = self._claim(app, "queued", mutate)
            self._flush_app_revocation(app)
            self._record(user, "app.unpublish", app_id, before=before, after={"visibility": VIS_PRIVATE})
            return app

        if req.visibility == VIS_TEAM:
            team = (req.team or "").strip().lower()
            if not self._teams_enabled():
                raise AppInvalid("이 배포에는 팀이 없습니다.")
            if team not in self._team_names():
                raise AppInvalid("없는 팀입니다.")
            standing = self._standing(user)
            if standing is None or (not standing and not self._in_team(user, team)):
                raise AppForbidden("자신이 속한 팀에만 공개할 수 있습니다.")

            def mutate(a: HostedApp) -> None:
                if a.visibility == VIS_ORG or (a.visibility == VIS_TEAM and a.team != team):
                    a.revocation_pending = True
                a.visibility, a.team, a.pending = VIS_TEAM, team, None
                a.published_version = version
            before = {"visibility": app.visibility, "team": app.team, "version": app.published_version}
            app = self._claim(app, "queued", mutate)
            self._flush_app_revocation(app)
            self._record(user, "app.publish", app_id, before=before,
                         after={"visibility": VIS_TEAM, "team": team, "version": version})
            return app

        # org
        if self._standing(user) is True and not self._same_person_problem(user, app, version):
            return self._approve(app, user, version, note=req.note, via="direct")
        request = PublishRequest(
            visibility=VIS_ORG, version=version, requested_by=user.sub,
            requested_by_email=self._label(user), requested_at=now_iso(), note=req.note[:500],
        )
        app.pending = request
        try:
            app = self.repository.save(app)
        except Conflict as exc:
            raise AppBusy(str(exc)) from exc
        self._record(user, "app.request", app_id, after=request.model_dump())
        return app

    def _same_person_problem(self, admin: AuthUser, app: HostedApp, version: int,
                             requester: Optional[PublishRequest] = None) -> str:
        """Why `admin` cannot be the one who opens this version to everyone.

        Org-wide publication takes two people: whoever owns the app, uploaded
        the version or asked for it cannot also decide. Email is compared as
        well as `sub`, because one person signing in through two providers has
        two subs.
        """
        if self.self_approval:
            return ""
        me = {admin.sub, admin.idp_sub, self._label(admin).strip().lower()} - {""}
        uploaded = app.version(version)
        involved = {
            "앱의 소유자": (app.owner_sub, app.owner_email),
            "이 버전을 올린 사람": (uploaded.uploaded_by, uploaded.uploaded_by_email) if uploaded else ("", ""),
            "요청한 사람": (requester.requested_by, requester.requested_by_email) if requester else ("", ""),
        }
        for role, (sub, email) in involved.items():
            if sub in me or self._email_of(sub, email or "").strip().lower() in me:
                return f"{role}은 스스로 전사 공개를 결정할 수 없습니다. 다른 관리자가 승인해야 합니다."
        return ""

    def _approve(self, app: HostedApp, admin: AuthUser, version: int, *, note: str = "", via: str = "request") -> HostedApp:
        def mutate(a: HostedApp) -> None:
            a.visibility, a.team, a.pending = VIS_ORG, None, None
            a.published_version = version
        before = {"visibility": app.visibility, "team": app.team, "version": app.published_version}
        app = self._claim(app, "queued", mutate)
        self._record(admin, "app.approve", app.app_id, before=before, after={
            "visibility": VIS_ORG, "version": version, "via": via, "note": note[:500],
            "sha256": (app.version(version).sha256 if app.version(version) else ""),
        })
        return app

    def approve(self, admin: AuthUser, app_id: str) -> HostedApp:
        self._require()
        self.require_admin_now(admin)
        app = self._get(app_id)
        if app.pending is None:
            raise AppInvalid("승인을 기다리는 요청이 없습니다.")
        if app.is_suspended:
            raise AppInvalid("중지된 앱은 승인할 수 없습니다.")
        if app.version(app.pending.version) is None:
            raise AppInvalid("요청한 버전이 더 이상 없습니다.")
        problem = self._same_person_problem(admin, app, app.pending.version, app.pending)
        if problem:
            raise AppForbidden(problem)
        return self._approve(app, admin, app.pending.version)

    def reject(self, admin: AuthUser, app_id: str, reason: str) -> HostedApp:
        self._require()
        self.require_admin_now(admin)
        app = self._get(app_id)
        if app.pending is None:
            raise AppInvalid("승인을 기다리는 요청이 없습니다.")
        before = app.pending.model_dump()
        app.pending = None
        try:
            app = self.repository.save(app)
        except Conflict as exc:
            raise AppBusy(str(exc)) from exc
        self._record(admin, "app.reject", app_id, before=before, message=reason[:500])
        return app

    def suspend(self, admin: AuthUser, app_id: str, reason: str) -> HostedApp:
        """Take both hosts down. Recorded state, so the reconciler keeps the
        app closed. No new pass is issued from this write on; the hosts stop
        answering once the edges see the pointer gone (under a minute). Passes
        already out are revoked too, so resuming does not bring them back."""
        self._require()
        self.require_admin_now(admin)

        def mutate(a: HostedApp) -> None:
            a.suspended_at, a.suspended_by, a.suspended_reason = now_iso(), admin.sub, reason[:500]
            a.pending = None
            a.revocation_pending = True
        # Closing does not wait for whatever is running on the app: it takes the
        # record, and the running operation stops when its next save is refused.
        for attempt in range(5):
            app = self._get(app_id)
            try:
                app = self._claim(app, "queued", mutate, force=True)
                break
            except AppBusy:
                if app.status == STATUS_DELETING or attempt == 4:
                    raise
        # After the claim, as with unpublishing: the record already refuses new
        # passes, so the stamp only has to cover the ones issued before it.
        self._flush_app_revocation(app)
        self._record(admin, "app.suspend", app_id, message=reason[:500])
        return app

    def resume(self, admin: AuthUser, app_id: str) -> HostedApp:
        self._require()
        self.require_admin_now(admin)
        app = self._get(app_id)
        if not app.is_suspended:
            raise AppInvalid("중지된 앱이 아닙니다.")

        def mutate(a: HostedApp) -> None:
            a.suspended_at = a.suspended_by = a.suspended_reason = ""
        app = self._claim(app, "queued", mutate)
        self._record(admin, "app.resume", app_id)
        return app

    def retry(self, user: AuthUser, app_id: str) -> HostedApp:
        app = self.get_for(app_id, user, manage=True)
        return self._claim(app, "queued")

    def delete(self, user: AuthUser, app_id: str) -> None:
        """Take both hosts down and remove the content, then the record. Bundles
        move under `deleted/`, which the bucket expires, so an investigation
        still has them."""
        app = self.get_for(app_id, user, manage=True)
        if app.is_suspended and not user.is_admin:
            # Deleting would free the name, and the owner could bring the same
            # app back under it: the suspension is an admin's to lift.
            raise AppForbidden("중지된 앱은 관리자만 지울 수 있습니다.")
        if app.status == STATUS_PROVISIONING and _age_seconds(app.updated_at) <= STALE_SECONDS:
            raise AppBusy("다른 작업이 진행 중입니다. 끝난 뒤 다시 시도하세요.")
        self._delete_app(app, user)

    def _delete_app(self, app: HostedApp, actor: Optional[AuthUser] = None) -> None:
        if app.status == STATUS_DELETING and not app.error and _age_seconds(app.updated_at) <= STALE_SECONDS:
            raise AppBusy("앱을 삭제하고 있습니다.")
        app_id = app.app_id
        app.status = STATUS_DELETING
        app.deletion_id = app.deletion_id or uuid.uuid4().hex
        app.error = None
        try:
            self.repository.save(app)
        except Conflict as exc:
            raise AppBusy(str(exc)) from exc
        try:
            self.store.delete_app(app_id)
            for prefix in (f"apps/{app_id}/", f"thumbs/{app_id}/"):
                after = ""
                while True:
                    page = self.s3.list_objects_v2(Bucket=self.bucket, Prefix=prefix,
                                                   **({"StartAfter": after} if after else {}))
                    for obj in page.get("Contents", []):
                        key = obj["Key"]
                        if prefix.startswith("apps/"):
                            self.s3.copy_object(
                                Bucket=self.bucket, Key=f"deleted/{app_id}/{app.deletion_id}/{key[len(prefix):]}",
                                CopySource={"Bucket": self.bucket, "Key": key},
                            )
                        self.s3.delete_object(Bucket=self.bucket, Key=key)
                        after = key
                    if not page.get("IsTruncated"):
                        break
                    self.repository.save(app)
            self.repository.delete(app)
        except Exception as exc:
            app.error = {"step": "delete", "message": str(exc)[:300], "at": now_iso()}
            self._save_quietly(app)
            self._record(actor, "app.delete", app_id, result="error", message=str(exc)[:300])
            raise
        self._record(actor, "app.delete", app_id, before={
            "owner": app.owner_email, "visibility": app.visibility, "team": app.team,
            "versions": [v.n for v in app.versions],
        })

    # ── convergence ──────────────────────────────────────────────────────────
    def _progress(self, app: HostedApp, step: str) -> None:
        app.step = step
        self.repository.save(app)

    def _fail(self, app: HostedApp, step: str, message: str) -> None:
        app.status = STATUS_ERROR
        app.step = step
        app.error = {"step": step, "message": message[:1000], "at": now_iso()}
        try:
            self.repository.save(app)
        except Conflict:
            logger.warning("Could not record failure for app %s (changed underneath)", app.app_id)
        except Exception:
            logger.error("Could not record failure for app %s", app.app_id, exc_info=True)

    def _take_down(self, app: HostedApp, reason: str) -> None:
        """Stop serving both hosts: the gate cannot be trusted while content is up."""
        logger.error("Taking hosted app %s down: %s", app.app_id, reason)
        for environment in ENVIRONMENTS:
            try:
                self.store.unpoint(app.app_id, environment)
            except Exception:
                logger.error("Take-down of %s (%s) failed", app.app_id, environment, exc_info=True)
                reason += f" ({environment} 주소를 내리지 못했습니다. 즉시 확인하세요.)"
        app.served, app.deployments = {}, {}
        self._record(None, "app.takedown", app.app_id, message=reason[:500])

    @staticmethod
    def _index_sha(zip_bytes: bytes) -> str:
        return hashlib.sha256(zipfile.ZipFile(io.BytesIO(zip_bytes)).read("index.html")).hexdigest()

    def _owned(self, app: HostedApp) -> bool:
        """Whether the record is still the one this converge last saved and the
        app is not suspended. Re-read, because a suspension or a new operation
        writes the record without this converge's knowledge."""
        current = self.repository.get(app.app_id)
        return current is not None and current.rev == app.rev and not current.is_suspended

    def converge(self, app_id: str) -> None:
        """Make what is served match the record. Only acts on an app that is claimed."""
        try:
            app = self.repository.get(app_id)
        except Exception:
            logger.error("Could not read app %s to converge it", app_id, exc_info=True)
            return
        if app is None or app.status != STATUS_PROVISIONING:
            return
        store = self.store
        step = "queued"
        live = False
        try:
            self._flush_app_revocation(app)
            if app.is_suspended:
                step = "close"
                self._progress(app, step)
                for environment in ENVIRONMENTS:
                    store.unpoint(app_id, environment)
                app.served, app.deployments = {}, {}
                app.status, app.step, app.error = STATUS_SUSPENDED, "", None
                self.repository.save(app)
                return

            wanted = {PREVIEW: app.preview_version, PRODUCTION: app.published_version}
            for environment in ENVIRONMENTS:
                want = wanted[environment]
                if want is None:
                    # Nothing is meant to be here (never published). Whatever a
                    # host answers with was not put there by the record.
                    if store.pointer(app_id, environment) is not None:
                        store.unpoint(app_id, environment)
                    app.served.pop(environment, None)
                    app.deployments.pop(environment, None)
                    continue
                version = app.version(want)
                if version is None:
                    raise DeployError(f"버전 {want} 이 없습니다.")
                prefix = store.prefix(app_id, environment, want, version.sha256)
                host = store.host(app_id, environment)
                in_place = (
                    app.served.get(environment) == want
                    and app.deployments.get(environment) == prefix
                    and store.pointer(app_id, environment) == prefix
                )
                if not in_place:
                    step = f"deploy:{environment}"
                    self._progress(app, step)
                    body = self._bundle(app, want)
                    store.deploy(app_id, environment, want, version.sha256, body)
                    # A suspension (or any operation) that landed since our last
                    # save makes this converge stale: the host must not move.
                    if not self._owned(app):
                        raise Conflict("changed before the pointer moved")
                    store.point(app_id, environment, prefix)
                    if not self._owned(app):
                        # Moved while the record was changing under us: take it back.
                        store.unpoint(app_id, environment)
                        raise Conflict("changed as the pointer moved")
                    step = f"verify:{environment}"
                    self._progress(app, step)
                    ok, detail = store.serves(host, self._index_sha(body))
                    if not ok:
                        raise DeployError(f"{host} 가 새 버전으로 응답하지 않습니다 ({detail}).")
                closed, detail = store.closed_to_strangers(host)
                if not closed:
                    raise _GateBreach(f"{environment}: {detail}")
                if not in_place:
                    # Recorded as served only now: the audience of a version is
                    # let in when that version is what the host answers with.
                    previous = app.deployments.get(environment)
                    app.served[environment] = want
                    app.deployments[environment] = prefix
                    self._progress(app, step)
                    try:
                        store.prune(app_id, environment, [prefix] + ([previous] if previous else []))
                    except Exception:
                        logger.warning("Could not prune old content of %s", app_id, exc_info=True)

            app.status, app.step, app.error = STATUS_LIVE, "", None
            self.repository.save(app)
            live = True
        except RevocationPending:
            logger.warning("App %s is waiting for its edge revocation", app_id, exc_info=True)
        except _GateBreach as exc:
            self._take_down(app, f"배포 후 확인에서 관문이 동작하지 않았습니다 ({exc}).")
            self._fail(app, step, f"로그인 없이 열리는 것이 확인되어 앱을 내렸습니다 ({exc}).")
        except (DeployError, HostingNotConfigured) as exc:
            self._fail(app, step, str(exc))
        except Conflict:
            logger.warning("App %s changed during converge; leaving it to the next run", app_id)
        except Exception as exc:  # boto errors, network, storage
            logger.error("Converge failed for app %s at %s", app_id, step, exc_info=True)
            self._fail(app, step, f"{type(exc).__name__}: {exc}")
        if live:
            self.capture_thumbnails(app_id)

    # ── reconciliation ───────────────────────────────────────────────────────
    def inspect(self, app: HostedApp) -> List[Dict[str, Any]]:
        """Differences between what the hosts serve and what the record says. Read-only."""
        findings: List[Dict[str, Any]] = []

        def add(kind: str, severity: str, detail: str, env: str = "") -> None:
            findings.append({"kind": kind, "severity": severity, "env": env, "detail": detail, "at": now_iso()})

        for environment in ENVIRONMENTS:
            pointer = self.store.pointer(app.app_id, environment)
            recorded = app.deployments.get(environment)
            if app.is_suspended:
                if pointer:
                    add("suspended_serving", "critical", "중지된 앱의 주소가 열려 있습니다.", environment)
                continue
            if not recorded:
                if pointer:
                    add("pointer_unknown", "critical", f"기록에 없는 내용이 게시되어 있습니다 ({pointer}).", environment)
                continue
            if pointer is None:
                add("pointer_missing", "high", "주소가 내려가 있습니다.", environment)
            elif pointer != recorded:
                add("pointer_changed", "critical", f"게시된 내용이 기록({recorded})과 다릅니다 ({pointer}).", environment)
            elif not self.store.content_present(recorded):
                add("content_missing", "high", "게시된 파일이 없습니다.", environment)
        return findings

    def reconcile(self) -> Dict[str, Any]:
        """One pass over every app: find drift, record it, converge it away."""
        if not self.configured:
            return {"configured": False}
        apps = self.repository.list()
        # TeamService answers an empty set when its table cannot be read. Empty is
        # therefore "unknown": deleting a team with apps is refused up front, so
        # this check is only a backstop and can afford to do nothing.
        team_names = (self._team_names() if self._teams_enabled() else None) or None
        summary: Dict[str, Any] = {"configured": True, "checked": 0, "repaired": [], "failed": [], "orphans": []}
        try:
            token = self.repository.pending_global_revocation()
            if token:
                self.store.revoke(None)
                self.repository.finish_global_revocation(token)
        except Exception as exc:
            summary["failed"].append({"app_id": "*", "message": str(exc)[:200]})
        for app in apps:
            if app.status == STATUS_DELETING:
                if app.error or _age_seconds(app.updated_at) > STALE_SECONDS:
                    try:
                        self._delete_app(app)
                        summary["repaired"].append({"app_id": app.app_id, "status": "deleted"})
                    except Exception as exc:
                        summary["failed"].append({"app_id": app.app_id, "message": str(exc)[:200]})
                continue
            if app.revocation_pending:
                try:
                    self._flush_app_revocation(app)
                    if app.status == STATUS_PROVISIONING:
                        self.converge(app.app_id)
                except Exception as exc:
                    summary["failed"].append({"app_id": app.app_id, "message": str(exc)[:200]})
                continue
            if app.status == STATUS_PROVISIONING and _age_seconds(app.updated_at) <= STALE_SECONDS:
                continue
            summary["checked"] += 1
            try:
                findings = self.inspect(app)
            except Exception as exc:
                logger.warning("Inspect failed for app %s", app.app_id, exc_info=True)
                summary["failed"].append({"app_id": app.app_id, "message": str(exc)[:200]})
                continue
            team_gone = (
                team_names is not None and app.visibility == VIS_TEAM and app.team not in team_names
            )
            if team_gone:
                findings.append({"kind": "team_removed", "severity": "high", "env": PRODUCTION,
                                 "detail": f"팀 '{app.team}' 이 없어져 공개 범위를 본인으로 되돌립니다.", "at": now_iso()})
            exposed = any(f["severity"] == "critical" for f in findings)
            if app.status == STATUS_ERROR and not exposed and not team_gone:
                # A failed app with nothing provably exposed is the owner's to
                # retry; re-running it every pass would only repeat the failure.
                if findings != app.drift:
                    app.drift, app.reconciled_at = findings, now_iso()
                    self._save_quietly(app)
                continue
            if not findings:
                if app.drift or _age_seconds(app.reconciled_at) > 300:
                    app.drift, app.reconciled_at = [], now_iso()
                    self._save_quietly(app)
                continue

            def mutate(a: HostedApp, findings=findings, team_gone=team_gone) -> None:
                a.drift, a.reconciled_at = findings, now_iso()
                if team_gone:
                    a.visibility, a.team = VIS_PRIVATE, None
                    a.revocation_pending = True
                for finding in findings:
                    if finding["env"]:
                        # Forget what we believed was served so converge puts ours back.
                        a.served.pop(finding["env"], None)
                        a.deployments.pop(finding["env"], None)
            try:
                self._claim(app, "reconcile", mutate)
            except AppBusy:
                continue
            self._record(None, "app.reconcile", app.app_id, before={"findings": findings})
            self.converge(app.app_id)
            after = self.repository.get(app.app_id)
            (summary["repaired"] if after and after.status in (STATUS_LIVE, STATUS_SUSPENDED) else summary["failed"]).append(
                {"app_id": app.app_id, "findings": [f["kind"] for f in findings],
                 "status": after.status if after else "gone"})
        try:
            known = {self.store.label(a.app_id, env) for a in apps for env in ENVIRONMENTS}
            summary["orphans"] = sorted(label for label in self.store.labels() if label not in known)
        except Exception:
            logger.warning("Could not list served hosts for orphan check", exc_info=True)
        for label in summary["orphans"]:
            # A host with no record: nobody can be given a pass for it, but it
            # should not keep answering either.
            logger.warning("Removing served host with no record: %s", label)
            try:
                app_id, env = self.store.parse_host(f"{label}.{self.store.domain}")
                self.store.unpoint(app_id, env)
            except Exception:
                logger.warning("Could not remove orphan host %s", label, exc_info=True)
        self._forget_old_stamps({a.app_id for a in apps})
        self._watch_teams(apps)
        self._backfill_thumbnails(apps)
        self.last_reconcile = {**summary, "at": now_iso()}
        return summary

    def _backfill_thumbnails(self, apps: List[HostedApp]) -> None:
        """Photograph what still wants a picture: apps served before thumbnails
        existed, captures a converge lost to a concurrent write, and failed
        tries with tries left. On a thread of its own, so the repairs above
        never wait on someone's page; one backfill at a time."""
        if self.thumbnailer is None or not getattr(self.thumbnailer, "configured", False):
            return
        wanted = [a.app_id for a in apps if a.status == STATUS_LIVE and any(
            (v := a.version(n)) is not None and v.wants_thumbnail for n in a.served.values())]
        if not wanted or not self._backfilling.acquire(blocking=False):
            return

        def run() -> None:
            try:
                for app_id in wanted:
                    self.capture_thumbnails(app_id)
            finally:
                self._backfilling.release()
        self.backfill_thread = threading.Thread(target=run, name="app-thumb-backfill", daemon=True)
        self.backfill_thread.start()

    def _forget_old_stamps(self, known: set) -> None:
        """A deleted app's stamp has done its work once every pass issued
        before the deletion has run out (an hour is the longest a pass lasts)."""
        try:
            for app_id, at in self.store.stamps().items():
                if app_id not in known and time.time() - at > 3600:
                    self.store.forget_stamp(app_id)
        except Exception:
            logger.warning("Could not tidy revocation stamps", exc_info=True)

    def _watch_teams(self, apps: List[HostedApp]) -> None:
        """Catch a team losing a member by some way other than this server's
        own pages (the user pool's console, a sync job). Compared with what this
        task saw on its previous pass; the first pass only takes the baseline."""
        if self._team_member_subs is None:
            return
        seen: Dict[str, frozenset] = {}
        for team in {a.team for a in apps if a.visibility == VIS_TEAM and a.team}:
            try:
                seen[team] = frozenset(self._team_member_subs(team))
            except Exception:
                logger.warning("Members of team %s unreadable; keeping the last view", team, exc_info=True)
                if team in self._team_view:
                    seen[team] = self._team_view[team]
        left = [team for team, members in seen.items() if self._team_view.get(team, members) - members]
        if left:
            self.people_changed("team membership shrank: " + ",".join(sorted(left)))
        self._team_view = seen

    def _save_quietly(self, app: HostedApp) -> None:
        try:
            self.repository.save(app)
        except Conflict:
            pass

    def team_apps(self, team: str) -> List[str]:
        """Apps published to `team`; a team cannot be deleted while any exist."""
        if not self.configured:
            return []
        return [a.app_id for a in self.repository.list() if a.visibility == VIS_TEAM and a.team == team]

    def overview(self) -> Dict[str, Any]:
        return {
            "configured": self.configured,
            "enabled": self.enabled,
            "domain": self.store.domain if self.store is not None else "",
            "session_seconds": self.store.session_seconds if self.store is not None else 0,
            "self_approval": self.self_approval,
            "last_reconcile": self.last_reconcile,
        }

    async def run_forever(self, interval_seconds: int) -> None:
        """Reconcile on a timer. Passes run in a worker thread; every write is
        conditional, so a second server task doing the same pass is harmless."""
        while True:
            try:
                await asyncio.to_thread(self.reconcile)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.error("App hosting reconcile pass failed", exc_info=True)
            await asyncio.sleep(interval_seconds)

def safe_path(path: str) -> str:
    """A path on the app's own host to send the browser to. Anything that could
    be read as another host, or that carries control characters, becomes `/`."""
    path = path or "/"
    if not path.startswith("/") or path.startswith("//") or "\\" in path or any(ord(c) < 32 for c in path):
        return "/"
    if path.startswith("/__gate/"):
        return "/"
    return path[:2000]
