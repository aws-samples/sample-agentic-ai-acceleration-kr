"""Hosted apps — static web bundles published behind the platform's sign-in.

Two "forbidden" shapes, as in routes/knowledge.py: an app the caller may not
see is 404 (a 403 would confirm it exists); one they may see but not change is
403. Decisions (approve, reject, suspend, resume) are admin-only.

Uploads are answered as soon as the record is written; putting the content in
place runs after the response (`BackgroundTasks`) and the page polls the app's
status.

Opening an app is two calls. `POST /open` (signed in, on the platform) decides
whether the caller may open a host and answers with an address on that host
carrying a ticket. `GET /gate/enter` is where that address lands: CloudFront
forwards `<app host>/__gate/enter` here, and the ticket is exchanged for the
host's cookies. It takes no session — the ticket is the credential — and is
listed as open in tests/test_route_auth.py.
"""
import logging
import traceback
from typing import Optional

from botocore.exceptions import ClientError
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import RedirectResponse, Response
from pydantic import BaseModel
from starlette.background import BackgroundTasks

from core.auth import AuthUser, current_user, require_admin
from core.aws_errors import client_error_http
from core.dependencies import app_builder_service, app_hosting_service, artifact_service, thread_service
from models.hosted_app import BundleReport, PublishBody, ReasonBody, VersionSource
from routes.edit_ledger import begin_edit, fail_edit
from services.app_bundle_service import MAX_BUNDLE_BYTES
from services.app_hosting_service import (
    AppBusy,
    AppForbidden,
    AppHostingService,
    AppInvalid,
    AppNotFound,
    RevocationPending,
)
from services.app_site_store import NONCE_COOKIE, HostingNotConfigured
from services.app_builder_service import AppBuilderError
from services.artifact_service import ArtifactNotFound, ArtifactsNotConfigured
from services.audit_service import audit
from services.thread_service import ThreadForbidden, ThreadNotFound

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/apps", tags=["apps"])

_service_override = None


def _service() -> AppHostingService:
    return _service_override or app_hosting_service


def _fail(exc: Exception) -> None:
    if isinstance(exc, HTTPException):
        raise exc
    if isinstance(exc, HostingNotConfigured):
        raise HTTPException(status_code=501, detail=str(exc))
    if isinstance(exc, AppNotFound):
        raise HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, AppForbidden):
        raise HTTPException(status_code=403, detail=str(exc))
    if isinstance(exc, AppBusy):
        raise HTTPException(status_code=409, detail=str(exc))
    if isinstance(exc, RevocationPending):
        raise HTTPException(status_code=503, detail=str(exc))
    if isinstance(exc, AppInvalid):
        raise HTTPException(status_code=400, detail=str(exc))
    if isinstance(exc, (ArtifactNotFound, ArtifactsNotConfigured, ThreadNotFound)):
        raise HTTPException(status_code=404, detail="출처로 지정한 artifact를 찾을 수 없습니다.")
    if isinstance(exc, ThreadForbidden):
        raise HTTPException(status_code=403, detail="출처로 지정한 artifact가 본인의 대화에 속하지 않습니다.")
    if isinstance(exc, ClientError):
        raise client_error_http(exc)
    logger.error("Apps route error: %s", exc)
    logger.error(traceback.format_exc())
    raise HTTPException(status_code=500, detail="요청을 처리하지 못했습니다.")


def _read(file: UploadFile) -> bytes:
    # One byte past the limit is enough to know it is over; never read more.
    body = file.file.read(MAX_BUNDLE_BYTES + 1)
    if len(body) > MAX_BUNDLE_BYTES:
        raise HTTPException(status_code=413, detail=f"파일이 너무 큽니다. 한도는 {MAX_BUNDLE_BYTES // (1024 * 1024)} MB입니다.")
    return body


def _source(artifact_id: str, artifact_version: int, user: AuthUser,
            body: bytes, filename: str) -> Optional[VersionSource]:
    """The artifact a version is published from, when the panel's button sent
    one. Which conversation it belongs to is read from the artifact's record
    and the caller must own that conversation (as in routes/artifacts.py): the
    form only names the artifact, it does not get to say where it came from.
    A source that cannot be confirmed refuses the upload rather than being
    dropped, so a version never looks self-made when it was not."""
    if not artifact_id:
        if artifact_version:
            raise AppInvalid("출처 artifact ID가 필요합니다.")
        return None
    artifact_service._require_configured()
    record = artifact_service._require_version(artifact_id, artifact_version)
    thread_service.require_owned(record.thread_id, user.sub, is_admin=user.is_admin)
    if record.kind != "html" or not filename.lower().endswith((".html", ".htm")):
        raise AppInvalid("HTML artifact만 앱의 출처로 지정할 수 있습니다.")
    if record.size_bytes != len(body) or artifact_service.binary_body(artifact_id, artifact_version)[0] != body:
        raise AppInvalid("올린 파일이 출처 artifact의 내용과 다릅니다.")
    return VersionSource(artifact_id=record.artifact_id, artifact_version=record.version,
                         thread_id=record.thread_id, title=(record.title or "")[:200])


@router.get("")
def list_apps(user: AuthUser = Depends(current_user)):
    service = _service()
    if not service.configured:
        return {"enabled": False, "apps": [], "quota": None, "teams": [], "is_admin": user.is_admin}
    try:
        everything = service.repository.list()
        visible = [app for app in everything if service.can_view(app, user)]
        return {
            "enabled": True,
            "apps": [service.view(app, user) for app in visible],
            "quota": service.quota(user, everything),
            "teams": list(user.teams or []) if not user.is_admin else sorted(service._team_names()),
            "is_admin": user.is_admin,
            "pending": sum(1 for app in everything if app.pending) if user.is_admin else 0,
        }
    except Exception as exc:
        _fail(exc)


@router.post("/validate", response_model=BundleReport)
def validate_bundle(file: UploadFile = File(...), _: AuthUser = Depends(current_user)):
    """Check a bundle without storing it, so the form can show what would be refused."""
    try:
        _service()._require()
        return _service().validate(_read(file), file.filename or "")
    except Exception as exc:
        _fail(exc)


@router.post("")
def create_app(
    background: BackgroundTasks,
    app_id: str = Form(...),
    title: str = Form(""),
    description: str = Form(""),
    file: UploadFile = File(...),
    artifact_id: str = Form(""),
    artifact_version: int = Form(0),
    user: AuthUser = Depends(current_user),
):
    try:
        service = _service()
        service._require()
        body, filename = _read(file), file.filename or ""
        source = _source(artifact_id, artifact_version, user, body, filename)
        app = service.create(user, app_id, title, description, body, filename, source)
        background.add_task(service.converge, app.app_id)
        return service.view(app, user)
    except Exception as exc:
        _fail(exc)


def _builder_error(exc: Exception) -> HTTPException:
    if isinstance(exc, (AppBuilderError, ValueError)):
        return HTTPException(status_code=409, detail=str(exc))
    logger.error("App builder: %s", exc, exc_info=True)
    return HTTPException(status_code=502, detail="앱 빌더의 상태를 확인하지 못했습니다.")


@router.get("/builder")
def builder_status(_: AuthUser = Depends(current_user)):
    """Whether this deployment has an app builder, and the agent to chat with."""
    try:
        return app_builder_service.status()
    except Exception as exc:
        raise _builder_error(exc) from exc


@router.post("/builder")
def ensure_builder(user: AuthUser = Depends(require_admin)):
    """Create the app builder, or move it to the deployment's current image."""
    # The second-approver rule for the builder's record reads the edit under the
    # harness id, written before the change (routes/harness.py does the same).
    edit: dict = {}

    def before_update(harness_id: str) -> None:
        edit["id"] = harness_id
        edit["op"] = begin_edit(user, "agent.update", harness_id)

    try:
        created = app_builder_service.ensure(user, before_update=before_update)
    except HTTPException:
        raise  # the edit could not be recorded, so nothing was changed
    except Exception as exc:
        if "id" in edit:
            # AWS may have taken the update before failing, so it still counts.
            fail_edit(user, "agent.update", edit["id"], None, exc)
        raise _builder_error(exc) from exc
    audit(user, "agent.compose" if created else "agent.update", edit.get("id") or _builder_id(),
          after={"image": app_builder_service.image_uri})
    return builder_status(user)


def _builder_id() -> str:
    """The harness id the audit entry is filed under; the name when it cannot be read."""
    try:
        found = app_builder_service.find()
    except Exception:  # noqa: BLE001
        found = None
    return found.harness_id if found else app_builder_service.name


@router.get("/admin/overview")
def admin_overview(user: AuthUser = Depends(require_admin)):
    try:
        service = _service()
        out = service.overview()
        if service.configured:
            apps = service.repository.list()
            out["apps"] = [service.view(app, user) for app in apps]
            out["quota"] = service.quota(user, apps)
        return out
    except Exception as exc:
        _fail(exc)


@router.post("/admin/reconcile")
def admin_reconcile(user: AuthUser = Depends(require_admin)):
    try:
        _service()._require()
        _service().require_admin_now(user)
        return _service().reconcile()
    except Exception as exc:
        _fail(exc)


class OpenBody(BaseModel):
    host: str
    path: str = "/"
    nonce: str = ""


@router.post("/open")
def open_app(body: OpenBody, user: AuthUser = Depends(current_user)):
    """Whether the caller may open this app host, and the address that lets them in."""
    try:
        return {"url": _service().open_ticket(user, body.host, body.path, body.nonce)}
    except Exception as exc:
        _fail(exc)


_PASS_COOKIES = ("CloudFront-Policy", "CloudFront-Signature", "CloudFront-Key-Pair-Id")


@router.get("/gate/enter")
def gate_enter(request: Request, ticket: str = Query(""), path: str = Query("/"),
               attempt: Optional[str] = Query(None, pattern=r"^[0-9a-f]{12}$")):
    """Reached as `https://<app host>/__gate/enter`. Sets the cookies CloudFront
    checks, on the host the browser asked for, and sends it to the page."""
    nonce_cookie = f"{NONCE_COOKIE}-{attempt}" if attempt else NONCE_COOKIE
    try:
        location, cookies, max_age, host = _service().enter(ticket, path, request.cookies.get(nonce_cookie, ""))
    except Exception as exc:
        _fail(exc)
    response = RedirectResponse(location, status_code=302)
    # Another app can plant cookies of these names for a domain above this host,
    # and the browser would send them ahead of ours. Clear those first.
    for domain in _service().store.parent_domains(host):
        for name in _PASS_COOKIES:
            response.set_cookie(name, "", max_age=0, path="/", domain=domain, secure=True)
    for name, value in cookies.items():
        # Host-only (no Domain), so they are sent to this app and no other.
        response.set_cookie(name, value, max_age=max_age, path="/", secure=True, httponly=True, samesite="lax")
    response.set_cookie(nonce_cookie, "", max_age=0, path="/", secure=True, samesite="lax")
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@router.get("/{app_id}")
def get_app(app_id: str, user: AuthUser = Depends(current_user)):
    try:
        service = _service()
        return service.view(service.get_for(app_id, user), user)
    except Exception as exc:
        _fail(exc)


@router.get("/{app_id}/thumbnail/{n}")
def get_thumbnail(app_id: str, n: int, user: AuthUser = Depends(current_user)):
    """The picture on the app's card. Addressed by version, so it never changes
    under one address and the browser may keep it; private, because who may
    see it is decided per caller."""
    try:
        image = _service().thumbnail(user, app_id, n)
    except Exception as exc:
        _fail(exc)
    return Response(image, media_type="image/jpeg", headers={
        "Cache-Control": "private, max-age=86400",
        "X-Content-Type-Options": "nosniff",
    })


@router.get("/{app_id}/versions/{n}/files")
def version_files(app_id: str, n: int, user: AuthUser = Depends(current_user)):
    """What a version is made of. For those who manage the app, like the rest
    of what is known about its versions."""
    try:
        return _service().version_files(user, app_id, n)
    except Exception as exc:
        _fail(exc)


@router.post("/{app_id}/versions")
def add_version(app_id: str, background: BackgroundTasks, file: UploadFile = File(...),
                artifact_id: str = Form(""), artifact_version: int = Form(0),
                user: AuthUser = Depends(current_user)):
    try:
        service = _service()
        service.get_for(app_id, user, manage=True)      # the app first: its answer is the one to give
        body, filename = _read(file), file.filename or ""
        source = _source(artifact_id, artifact_version, user, body, filename)
        app = service.add_version(user, app_id, body, filename, source)
        background.add_task(service.converge, app.app_id)
        return service.view(app, user)
    except Exception as exc:
        _fail(exc)


@router.post("/{app_id}/publish")
def publish_app(app_id: str, body: PublishBody, background: BackgroundTasks,
                user: AuthUser = Depends(current_user)):
    try:
        service = _service()
        app = service.publish(user, app_id, body)
        background.add_task(service.converge, app.app_id)
        return service.view(app, user)
    except Exception as exc:
        _fail(exc)


@router.post("/{app_id}/retry")
def retry_app(app_id: str, background: BackgroundTasks, user: AuthUser = Depends(current_user)):
    try:
        service = _service()
        app = service.retry(user, app_id)
        background.add_task(service.converge, app.app_id)
        return service.view(app, user)
    except Exception as exc:
        _fail(exc)


@router.post("/{app_id}/approve")
def approve_app(app_id: str, background: BackgroundTasks, user: AuthUser = Depends(require_admin)):
    try:
        service = _service()
        app = service.approve(user, app_id)
        background.add_task(service.converge, app.app_id)
        return service.view(app, user)
    except Exception as exc:
        _fail(exc)


@router.post("/{app_id}/reject")
def reject_app(app_id: str, body: ReasonBody, user: AuthUser = Depends(require_admin)):
    try:
        service = _service()
        return service.view(service.reject(user, app_id, body.reason), user)
    except Exception as exc:
        _fail(exc)


@router.post("/{app_id}/suspend")
def suspend_app(app_id: str, body: ReasonBody, background: BackgroundTasks,
                user: AuthUser = Depends(require_admin)):
    try:
        service = _service()
        app = service.suspend(user, app_id, body.reason)
        background.add_task(service.converge, app.app_id)
        return service.view(app, user)
    except Exception as exc:
        _fail(exc)


@router.post("/{app_id}/resume")
def resume_app(app_id: str, background: BackgroundTasks, user: AuthUser = Depends(require_admin)):
    try:
        service = _service()
        app = service.resume(user, app_id)
        background.add_task(service.converge, app.app_id)
        return service.view(app, user)
    except Exception as exc:
        _fail(exc)


@router.delete("/{app_id}", status_code=204)
def delete_app(app_id: str, user: AuthUser = Depends(current_user)) -> None:
    try:
        _service().delete(user, app_id)
    except Exception as exc:
        _fail(exc)
