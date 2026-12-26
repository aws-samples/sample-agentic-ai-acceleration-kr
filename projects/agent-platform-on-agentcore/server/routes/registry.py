"""AWS Bedrock AgentCore Agent Registry routes."""
import logging
from typing import Optional
from datetime import datetime, timedelta, timezone
import traceback

from botocore.exceptions import ClientError
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile

from core.auth import AuthUser, current_user, require_admin
from core.dependencies import knowledge_repository
from models.registry import (
    CreateRecordRequest,
    DESCRIPTOR_AGENT_SKILLS,
    RegistryRecordDetail,
    RegistryRecordSummary,
    SyncAgentsRequest,
    SyncAgentsResponse,
    UpdateRecordRequest,
    UpdateStatusRequest,
)
from models.skill import (
    MAX_BUNDLE_BYTES,
    SKILL_NAME_PATTERN,
    InvalidSkillBundle,
    SkillBundleInfo,
    SkillFilesResponse,
    SkillStoreNotConfigured,
)
from routes.edit_ledger import begin_edit as _begin_edit, fail_edit as _fail_edit, record_key as _record_key
from routes.harness import _service as _harness_service
from services.agent_sync_service import AgentSyncService, is_harness_managed_runtime
from services.harness_service import HarnessNotConfigured
from services.registry_service import (
    RegistryNotConfigured,
    RegistryService,
    is_deprecated,
    is_registry_unavailable,
    registry_enabled,
    skill_source_of,
    owner_identity,
)
from services.team_access import can_see, filter_visible, team_of, visibility_known
from services.audit_service import audit
from services import registry_review, review_access
from core import config as cfg
from core.aws_errors import client_error_http
from services.default_agent import default_record, is_default_record, mark_default
from services.agent_defaults import AgentDefaults, resolve_agent_defaults
from services.skill_bundle_service import (
    DiscoveredSkill,
    SkillBundleService,
    StagedBundle,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/registry", tags=["registry"])


_service = RegistryService()
_sync_service = AgentSyncService(registry=_service, harness=_harness_service, knowledge=knowledge_repository)
_skills = SkillBundleService()


def _registry() -> RegistryService:
    return _service


def _sync() -> AgentSyncService:
    return _sync_service


from core.dependencies import team_service as _team_service  # noqa: E402 — after the singletons
from core.dependencies import usage_service as _usage_service  # noqa: E402

# Tests swap this for a TeamService with or without declared teams.
_teams_override = None


def _teams_enabled() -> bool:
    teams = _teams_override or _team_service
    return bool(getattr(teams, "enabled", False))


def _visible(records, user: AuthUser):
    return filter_visible(records, user, teams_enabled=_teams_enabled())


def _can_see_detail(detail, user: AuthUser) -> bool:
    return can_see(
        team_of(detail), user, teams_enabled=_teams_enabled(), known=visibility_known(detail)
    )


def _bundles() -> SkillBundleService:
    return _skills


def _deployed_detail(record_id: str) -> RegistryRecordDetail:
    """Detail for a deployed-fallback record, synthesised from the deployed
    resource instead of fetched from the registry.

    A `deployed:<arn>` id is not a real registry record — it exists only in the
    registry-off fallback (`AgentSyncService.deployed_agent_records`) — so handing
    it to the AgentCore GetRegistryRecord API gets rejected as a malformed
    recordId (a 502). The list route already answers these records from the same
    fallback; this is the single-record counterpart, so opening one by id degrades
    the same way the listing does. 404 when the id names no live deployment.
    """
    for summary in _sync().deployed_agent_records():
        if summary.record_id == record_id:
            return RegistryRecordDetail(**summary.model_dump())
    raise HTTPException(status_code=404, detail=f"Record not found: {record_id}")


def _fail(exc: Exception) -> None:
    if isinstance(
        exc, (RegistryNotConfigured, HarnessNotConfigured, SkillStoreNotConfigured)
    ):
        raise HTTPException(status_code=503, detail=str(exc))
    if isinstance(exc, InvalidSkillBundle):
        # Every broken rule at once, so one upload attempt is enough to fix them.
        raise HTTPException(status_code=400, detail="\n".join(exc.errors))
    if isinstance(exc, ValueError):
        raise HTTPException(status_code=400, detail=str(exc))
    if isinstance(exc, ClientError):
        raise client_error_http(exc)
    logger.error("Registry route error: %s", exc)
    logger.error(traceback.format_exc())
    raise HTTPException(status_code=500, detail=str(exc))


@router.get("/info")
def get_registry_info(_: AuthUser = Depends(current_user)):
    try:
        return _registry().get_registry_info()
    except Exception as exc:
        _fail(exc)


@router.get("/records")
def list_records(
    type: str | None = Query(None, description="Filter by descriptorType"),
    status: str | None = Query(None, description="Filter by record status"),
    name: str | None = Query(None, description="Exact record name"),
    user: AuthUser = Depends(current_user),
):
    # Registry off: the chattable agents are the deployed resources themselves.
    if not registry_enabled():
        records = _visible(_sync().deployed_agent_records(), user)
        return {"records": mark_default(records), "count": len(records)}
    try:
        registry = _registry()
        records = registry.list_records(descriptor_type=type, status=status, name=name)
        if user is not None and not user.is_admin:
            records = [r if review_access.may_read(r, user) else review_access.record_card(r)
                       for r in registry.published_summaries(records)]
    except Exception as exc:
        # Registry configured but unreachable (SCP, retired namespace, outage):
        # Only the explicitly configured default remains usable without review.
        if not is_registry_unavailable(exc):
            _fail(exc)
        logger.warning("Registry unavailable; limiting fallback to the configured default: %s", exc)
        records = [record for record in _sync().deployed_agent_records() if is_default_record(record)]
    # Outside the try: a filter error must never read as "registry unavailable".
    records = _visible(records, user)
    return {"records": mark_default(records), "count": len(records)}


def _parse_meta_filters(meta: list[str] | None) -> dict[str, str]:
    """`meta=team=search&meta=tier=internal` → {"team": "search", "tier": "internal"}.

    The key is a field of the registry's custom metadata schema; AWS validates
    it, so an unknown key comes back as a 502 ValidationException rather than
    being silently ignored here.
    """
    parsed: dict[str, str] = {}
    for item in meta or []:
        key, sep, value = item.partition("=")
        if sep and key.strip():
            parsed[key.strip()] = value
    return parsed


@router.get("/search")
def search_records(
    q: str = Query(..., min_length=1, max_length=256),
    type: list[str] | None = Query(None, description="descriptorType filter, repeatable"),
    meta: list[str] | None = Query(
        None, description="custom metadata filter as key=value, repeatable"
    ),
    user: AuthUser = Depends(current_user),
):
    try:
        records = _registry().search_records(
            query=q, descriptor_types=type, custom_metadata=_parse_meta_filters(meta)
        )
    except Exception as exc:
        _fail(exc)
    records = _visible(records, user)
    return {"records": records, "count": len(records)}


@router.get("/runtimes")
def list_agent_runtimes(_: AuthUser = Depends(require_admin)):
    """Runtimes offered when registering an A2A agent by hand.

    A harness's companion runtime is left out: it rejects InvokeAgentRuntime, so a
    record bound to it is an agent that can never answer. The harness itself is the
    registerable target, and it is offered by /deployed instead.
    """
    try:
        runtimes = [
            runtime
            for runtime in _registry().list_agent_runtimes()
            if not is_harness_managed_runtime(runtime)
        ]
        return {"runtimes": runtimes, "count": len(runtimes)}
    except Exception as exc:
        _fail(exc)


@router.get("/gateways")
def list_gateways(_: AuthUser = Depends(require_admin)):
    """Deployed MCP gateways, offered as composable tool surfaces."""
    try:
        gateways = _sync().composable_gateways()
        return {"gateways": gateways, "count": len(gateways)}
    except Exception as exc:
        _fail(exc)


@router.get("/deployed")
def list_deployed_targets(user: AuthUser = Depends(current_user)):
    """Deployed runtimes, harnesses and gateways, annotated with registration state."""
    try:
        targets = _sync().list_deployed_targets(caller=user)
        return {
            "targets": targets,
            "count": len(targets),
            # Matches what a bulk sync would register, so the UI's drift badge
            # never promises more than pressing the button delivers. Retired
            # targets need explicit intent and so are counted separately, and
            # other projects' resources are not ours to register at all.
            "unregistered": sum(
                1 for t in targets
                if not t.registered and not t.reason and not t.retired and not t.foreign
            ),
            "retired": sum(1 for t in targets if t.retired and not t.reason),
        }
    except Exception as exc:
        _fail(exc)


@router.post("/sync", response_model=SyncAgentsResponse)
def sync_deployed_agents(
    req: SyncAgentsRequest | None = None,
    user: AuthUser = Depends(require_admin),
):
    """Register deployed agents that have no registry record yet. The admin
    who runs the sync becomes the owner of every record it creates."""
    try:
        out = _sync().sync(req or SyncAgentsRequest(), owner=owner_identity(user))
        audit(user, "registry.sync", "deployed",
              after={"registered": [r.record_id for r in out.registered], "failed": len(out.failed)})
        return out
    except Exception as exc:
        _fail(exc)


# --- skill bundles ---------------------------------------------------------
#
# A skill is a directory, and the registry's AGENT_SKILLS descriptor holds only
# two inline strings — AWS documents its markdown as discovery metadata and says
# outright that the registry does not store the other files. So an upload is
# validated, published to a content-addressed directory in SKILLS_BUCKET, and the record is
# created pointing at that prefix. The harness fetches the prefix; nobody touches
# S3 by hand.


def _stage(file: UploadFile) -> StagedBundle:
    # The handlers below are plain `def` so FastAPI runs them on its threadpool:
    # unpacking the zip, writing the bundle to S3 and the registry calls are all
    # blocking. Starlette has already spooled the upload, so the sync read is local.
    # One byte past the limit is enough for `inspect` to say "too large"; the
    # rest of an oversized upload is never brought into memory.
    body = file.file.read(MAX_BUNDLE_BYTES + 1)
    return _bundles().inspect(file.filename or "", body)


@router.post("/skills/validate", response_model=SkillBundleInfo)
def validate_skill_bundle(
    file: UploadFile = File(...),
    _: AuthUser = Depends(current_user),
):
    """
    Check a `.md` or `.zip` against the AgentSkills spec without storing it.

    Open to any signed-in user because it writes nothing: it exists so the upload
    dialog can show what is wrong before asking to publish. A failed check is a
    200 with a populated `errors` list, not a 4xx — the caller wants the whole
    report, and "this bundle is invalid" is the answer to the question, not an
    error in asking it.
    """
    try:
        return _stage(file).info
    except Exception as exc:
        _fail(exc)


# --- bucket-only skills (registry-off) ------------------------------------
#
# The registry-off half of the skills flow. When there is no registry there is no
# AGENT_SKILLS record to create, but the bundle still belongs in the skills bucket
# so the harness's bucket-skill picker (catalog.bucket_skills) can offer it. These
# read and write the bucket directly and never touch the registry. Registered
# before the `/skills/{record_id}` routes so the literal `bucket` path wins.


@router.get("/skills/bucket")
def list_bucket_skills(user: AuthUser = Depends(current_user)):
    """Skill bundles in SKILLS_BUCKET, listed without the registry — the
    registry-off counterpart to what `GET /records` does for agents.

    With a registry, a non-admin is shown the bundles they could attach by URI
    (HarnessService._bucket_skill_uris): the ones an approved record they can
    see points at, not every upload of every team.
    """
    try:
        skills = _bundles().list_skills()
        attachable = _harness_service._bucket_skill_uris(user)
        if attachable is not None:
            skills = [s for s in skills if s.uri.rstrip("/") in attachable]
        return {"skills": skills, "count": len(skills)}
    except Exception as exc:
        _fail(exc)


@router.post("/skills/bucket", response_model=DiscoveredSkill)
def publish_bucket_skill(
    file: UploadFile = File(...),
    user: AuthUser = Depends(require_admin),
):
    """Publish a bundle straight to the bucket, with no registry record.

    `publish` writes `skills/<name>/` and needs no registry, so this populates the
    same store the harness picker reads when the registry is off. Name and
    description come from the SKILL.md frontmatter; a same-named bundle is
    overwritten (publish prunes what it replaced), which is the registry-off
    equivalent of replacing a record's bundle.
    """
    if registry_enabled():
        raise HTTPException(status_code=409, detail="Publish the bundle through its registry record.")
    try:
        staged = _stage(file)
        info = staged.info
        if not info.valid:
            raise InvalidSkillBundle(
                "번들이 AgentSkills 형식을 만족하지 않습니다.", info.errors
            )
        source = _bundles().publish(staged)
        audit(user, "skill.publish", source.uri, after={"name": info.name})
        return DiscoveredSkill(
            name=info.name, description=info.description or "", uri=source.uri
        )
    except HTTPException:
        raise
    except Exception as exc:
        _fail(exc)


@router.delete("/skills/bucket")
def delete_bucket_skill(
    uri: str = Query(..., description="The s3://.../skills/<name>/ prefix to remove"),
    user: AuthUser = Depends(require_admin),
):
    """Remove an uploaded bundle by its S3 prefix, without the registry.

    The uri is checked to be inside this server's own skills bucket, so a caller
    cannot aim delete at an arbitrary location.
    """
    if registry_enabled():
        raise HTTPException(status_code=409, detail="Manage the bundle through its registry record.")
    bucket = _bundles().bucket
    if not bucket:
        raise HTTPException(
            status_code=503, detail="Skill storage (SKILLS_BUCKET) is not configured."
        )
    root = f"s3://{bucket}/skills/"
    if not uri.startswith(root) or not SKILL_NAME_PATTERN.fullmatch(uri[len(root):].removesuffix("/")):
        raise HTTPException(status_code=400, detail=f"Not a skills-bucket uri: {uri}")
    try:
        removed = _bundles().delete_prefix(uri)
        audit(user, "skill.delete", uri, after={"removed": removed})
        return {"deleted": uri, "removed": removed}
    except Exception as exc:
        _fail(exc)


@router.post("/skills", response_model=RegistryRecordSummary)
def create_skill_record(
    file: UploadFile = File(...),
    version: str | None = Form(None),
    submit_for_approval: bool = Form(True),
    user: AuthUser = Depends(require_admin),
):
    """Publish a bundle to S3 and register it as an AGENT_SKILLS record.

    Name and description come from the SKILL.md frontmatter rather than the form:
    the frontmatter is what the agent reads and what the S3 prefix is keyed on, so
    a second, editable copy could only ever disagree with it.
    """
    try:
        staged = _stage(file)
        info = staged.info
        if not info.valid:
            raise InvalidSkillBundle(
                "번들이 AgentSkills 형식을 만족하지 않습니다.", info.errors
            )

        registry = _registry()
        clash = next(
            (
                record
                for record in registry.list_records(
                    descriptor_type=DESCRIPTOR_AGENT_SKILLS, name=info.name
                )
                if not is_deprecated(record)
            ),
            None,
        )
        if clash:
            # The registry exposes one active record per skill name.
            raise HTTPException(
                status_code=409,
                detail=(
                    f"'{info.name}' 스킬이 이미 등록되어 있습니다. 새 레코드를 만들지 "
                    "말고 해당 레코드에서 번들을 교체해주세요."
                ),
            )

        source = _bundles().publish(staged, revision=True)
        created = registry.create_record(
            CreateRecordRequest(
                name=info.name,
                description=info.description,
                descriptor_type=DESCRIPTOR_AGENT_SKILLS,
                version=version or None,
                skill_markdown=info.skill_md,
                skill_source=source.model_dump(),
                submit_for_approval=submit_for_approval,
            ),
            owner=owner_identity(user),
        )
        audit(user, "skill.publish", _record_key(created.record_id),
              after={"name": info.name, "uri": source.uri, "status": created.status})
        return created
    except HTTPException:
        raise
    except Exception as exc:
        _fail(exc)


@router.put("/skills/{record_id:path}", response_model=RegistryRecordDetail)
def replace_skill_bundle(
    record_id: str,
    file: UploadFile = File(...),
    user: AuthUser = Depends(require_admin),
):
    """Republish an existing skill's bundle and update its record.

    On an APPROVED record this creates a new DRAFT revision, as any edit does —
    the approved revision stays in search until a curator approves the new one.
    """
    op = _begin_edit(user, "skill.replace", record_id)
    try:
        registry = _registry()
        current = registry.get_record(record_id)
        if current.descriptor_type != DESCRIPTOR_AGENT_SKILLS:
            raise ValueError(
                f"'{current.name}' 은 스킬 레코드가 아니라 "
                f"{current.descriptor_type} 레코드입니다."
            )

        staged = _stage(file)
        info = staged.info
        if not info.valid:
            raise InvalidSkillBundle(
                "번들이 AgentSkills 형식을 만족하지 않습니다.", info.errors
            )
        if info.name != current.name:
            # The S3 prefix is keyed on the name, so a rename here would publish to
            # a prefix the record does not point at and orphan the old one.
            raise ValueError(
                f"업로드한 SKILL.md의 name은 '{info.name}' 인데 레코드 이름은 "
                f"'{current.name}' 입니다. 이름을 바꾸려면 새 스킬로 등록해주세요."
            )

        source = _bundles().publish(staged, revision=True)
        updated = registry.update_record(
            record_id,
            UpdateRecordRequest(
                description=info.description,
                skill_markdown=info.skill_md,
                skill_source=source.model_dump(),
            ),
        )
        audit(user, "skill.replace", _record_key(record_id), after={"name": info.name, "uri": source.uri})
        return updated
    except Exception as exc:
        _fail_edit(user, "skill.replace", record_id, op, exc)
        _fail(exc)


@router.get("/skills/{record_id:path}/files", response_model=SkillFilesResponse)
def list_skill_files(record_id: str, user: AuthUser = Depends(current_user)):
    """A skill record's published bundle, listed from S3 rather than the record.

    The descriptor's file list is a snapshot from publish time; this reads the
    prefix, so it also tells the truth about a bundle written outside the app.
    """
    # Same lookup and visibility rule as the detail route: another team's skill
    # is a 404 here too, not a file listing.
    detail = _record_detail(record_id, user)
    try:
        source = skill_source_of(detail.descriptor_content)
        if not source:
            # An inline-markdown record: no bundle, and that is not an error.
            return SkillFilesResponse()
        files = _bundles().list_files(source["uri"])
        return SkillFilesResponse(
            uri=source["uri"],
            files=files,
            total_bytes=sum(f.size_bytes for f in files),
        )
    except Exception as exc:
        _fail(exc)


# `{record_id:path}` on every record route: a deployed-fallback id is
# `deployed:<arn>` and an ARN carries slashes (`…:harness/name`), which a plain
# path segment stops at — the route 404s and the UI spins forever.
def _record_detail(record_id: str, user: AuthUser) -> RegistryRecordDetail:
    """Shared by the detail and defaults routes: same lookup, same visibility rule."""
    # A deployed-fallback id has no registry record to fetch; answer it from the
    # same synthesis the list route uses rather than 502 against the AWS API.
    if record_id.startswith("deployed:"):
        detail = _deployed_detail(record_id)
        # Its status is made up here, so it says nothing about a review.
        if registry_enabled() and user is not None and not user.is_admin and not is_default_record(detail):
            if not {detail.harness_arn, detail.agent_runtime_arn} & review_access.readable_deployments(_registry(), user):
                detail = review_access.record_card(detail)
    else:
        try:
            registry = _registry()
            detail = registry.get_record(record_id)
            if not review_access.may_read(detail, user):
                detail = registry.approved_revision(record_id) or review_access.record_card(detail)
        except Exception as exc:
            _fail(exc)
    # Deployed records too: a teamed harness carries its Team tag as metadata.
    if not _can_see_detail(detail, user):
        raise HTTPException(status_code=404, detail="Record not found")
    return detail


@router.get("/records/{record_id:path}/defaults", response_model=AgentDefaults)
def get_record_defaults(record_id: str, user: AuthUser = Depends(current_user)):
    """The model and system prompt this agent runs with when a thread overrides
    neither — the baseline the override popover shows. See services/agent_defaults.
    Null fields are unknowable (a runtime's prompt), not empty."""
    detail = _record_detail(record_id, user)
    return resolve_agent_defaults(detail, usage=_usage_service, harness=_harness_service)


@router.get("/records/{record_id:path}", response_model=RegistryRecordDetail)
def get_record(record_id: str, user: AuthUser = Depends(current_user)):
    """Members read the published revision when one exists. Admins can review edits."""
    detail = _record_detail(record_id, user)
    # The same one record the list flags, not "points at the default runtime".
    chosen = default_record(_registry()) if is_default_record(detail) else None
    detail.is_default = bool(chosen and chosen.record_id == detail.record_id)
    if user is not None and user.is_admin:
        try:
            detail.review_digest = _content_digest(detail)
        except Exception as exc:  # noqa: BLE001 — still readable, just not approvable
            logger.warning("No review fingerprint for %s: %s", record_id, exc)
    return detail


@router.post("/records", response_model=RegistryRecordSummary)
def create_record(req: CreateRecordRequest, user: AuthUser = Depends(require_admin)):
    # The owner metadata is the caller, never the form (see RegistryService).
    try:
        created = _registry().create_record(req, owner=owner_identity(user))
    except Exception as exc:
        _fail(exc)
    audit(user, "record.create", _record_key(created.record_id),
          after={"name": created.name, "descriptor_type": created.descriptor_type})
    return created


@router.patch("/records/{record_id:path}", response_model=RegistryRecordDetail)
def update_record(
    record_id: str,
    req: UpdateRecordRequest,
    user: AuthUser = Depends(require_admin),
):
    op = _begin_edit(user, "record.update", record_id)
    try:
        updated = _registry().update_record(record_id, req)
    except Exception as exc:
        _fail_edit(user, "record.update", record_id, op, exc)
        _fail(exc)
    audit(user, "record.update", _record_key(record_id), after={"fields": sorted(req.model_dump(exclude_none=True))})
    return updated


@router.post("/records/{record_id:path}/status", response_model=RegistryRecordSummary)
def update_status(
    record_id: str,
    req: UpdateStatusRequest,
    user: AuthUser = Depends(require_admin),
):
    after: dict = {}
    if req.action == "approve":
        # What was looked at, before who may decide: an approval nobody vouched
        # for is refused whoever sends it.
        left = registry_review.missing(req.review)
        if left:
            raise HTTPException(
                status_code=400,
                detail=f"승인 전에 확인해야 할 항목이 남았습니다: {', '.join(left)}",
            )
        after["review"] = registry_review.confirmed(req.review)
        _require_second_approver(record_id, user)
        # Last, so that as little as possible fits between it and the approval.
        harness_id = _require_same_content(record_id, req.reviewed_digest, user)
        if harness_id:
            after["harness"] = harness_id  # what `_edited_pending_revision` asks of an approval
    try:
        result = _registry().update_status(record_id, req.action, reason=req.reason)
    except Exception as exc:
        audit(user, f"record.{req.action}", _record_key(record_id), result="error", message=str(exc)[:300])
        _fail(exc)
    audit(
        user, f"record.{req.action}", _record_key(record_id),
        after={"status": result.status, **after}, message=req.reason or "",
    )
    return result


def _content_digest(detail: RegistryRecordDetail) -> str:
    """Raises when the harness the record points at cannot be read."""
    harness = _harness_service.get_harness(_harness_id(detail)) if detail.harness_arn else None
    return registry_review.content_digest(detail, harness)


def _harness_id(detail: RegistryRecordDetail) -> str:
    return (detail.harness_arn or "").rsplit("/", 1)[-1]


def _require_same_content(record_id: str, reviewed: Optional[str], user: AuthUser) -> str:
    """Approve what was looked at, not whatever the record says by now. Returns
    the id of the harness it covers, empty when the record points at none."""
    if not reviewed:
        raise HTTPException(status_code=400, detail="검토한 내용을 확인할 수 없습니다. 레코드를 다시 열고 승인해 주세요.")
    try:
        detail = _registry().get_record(record_id)
        current = _content_digest(detail)
    except Exception as exc:
        _fail(exc)
    if current != reviewed:
        audit(user, "record.approve", _record_key(record_id), result="error", message="changed since it was reviewed")
        raise HTTPException(status_code=409, detail="검토하는 동안 레코드가 바뀌었습니다. 다시 열어 바뀐 내용을 확인해 주세요.")
    return _harness_id(detail)


def _require_second_approver(record_id: str, user: AuthUser) -> None:
    """Approval is a second person's decision: whoever registered a record does
    not also sign it off. The owner is the server-stamped `owner` metadata, so
    it cannot be edited away first. A deployment with a single curator opts out
    with REGISTRY_ALLOW_SELF_APPROVAL; a record nobody is recorded as owning has
    no first person to compare against and is approvable as before.
    """
    if cfg.REGISTRY_ALLOW_SELF_APPROVAL:
        return
    try:
        detail = _registry().get_record(record_id)
    except Exception as exc:
        _fail(exc)
    if review_access.owned_by(detail, user):
        audit(user, "record.approve", _record_key(record_id), result="error", message="self-approval refused")
        raise HTTPException(status_code=403, detail="등록한 사람은 승인할 수 없습니다. 다른 관리자가 승인해야 합니다.")
    if _edited_pending_revision(record_id, user, _harness_id(detail)):
        audit(user, "record.approve", _record_key(record_id), result="error", message="approval of own edit refused")
        raise HTTPException(status_code=403, detail="수정한 사람은 승인할 수 없습니다. 다른 관리자가 승인해야 합니다.")


# What puts content into the revision that is waiting for approval.
_REVISION_EDITS = {"record.create", "record.update", "record.sync", "skill.publish", "skill.replace",
                   "agent.compose", "agent.update"}  # these two are under the harness's id
_REVISION_LOOKBACK_DAYS = 365


def _edited_pending_revision(record_id: str, user: AuthUser, harness_id: str = "") -> bool:
    """True when `user` changed the record, or the harness it points at, since it
    was last approved.

    The owner check alone leaves a way round: another admin edits someone
    else's record and approves their own edit. The audit ledger is the only
    place the editor of a revision is recorded (the registry keeps one owner,
    not an edit history), so it is read newest first up to the last approval.

    Fails closed: with no ledger, or one that cannot be read, nobody can be
    shown not to have edited the record, so the approval is refused (503). A
    deployment without a ledger sets REGISTRY_ALLOW_SELF_APPROVAL.
    """
    from core.dependencies import audit_service

    unavailable = HTTPException(
        status_code=503,
        detail="감사 기록을 읽을 수 없어 승인할 수 없습니다. 잠시 후 다시 시도해 주세요.",
    )
    if not audit_service.configured:
        raise unavailable
    now = datetime.now(timezone.utc)
    try:
        record_entries, harness_entries = (
            audit_service.list(
                (now - timedelta(days=_REVISION_LOOKBACK_DAYS)).isoformat(), now.isoformat(),
                target=target, limit=5000, strict=True,
            ) if target else []
            for target in (_record_key(record_id), harness_id)
        )
    except Exception as exc:
        logger.warning("Audit ledger unreadable; refusing approval of %s: %s", record_id, exc)
        raise unavailable from exc
    # A legacy actor can still disqualify an approver while its issuer is unknown.
    actors = {user.sub or user.username, user.idp_sub} - {""}
    if _edited_since_approval(record_entries, actors):
        return True
    # An approval given while the record pointed at another harness, or one from
    # before approvals said which, vouched for nothing in this one.
    covering = [
        entry for entry in record_entries
        if entry.get("action") == "record.approve" and isinstance(entry.get("after"), dict)
        and entry["after"].get("harness") == harness_id
    ]
    both = sorted([*harness_entries, *covering], key=lambda entry: str(entry.get("at", "")), reverse=True)
    return _edited_since_approval(both, actors)


def _edited_since_approval(entries: list, actors: set) -> bool:
    """`entries` newest first."""
    # An edit is written as "started" before it runs (`_begin_edit`); one that
    # then failed names that entry, and changed nothing.
    failed = {
        (entry.get("after") or {}).get("op")
        for entry in entries
        if entry.get("result") == "error" and isinstance(entry.get("after"), dict)
    }
    for entry in entries:
        mine = entry.get("action") in _REVISION_EDITS and entry.get("actor_sub") in actors
        if entry.get("result") == "started":
            if mine and entry.get("id") not in failed:
                return True
            continue
        if entry.get("result") != "ok":
            continue
        if entry.get("action") == "record.approve":
            return False
        if mine:
            return True
    return False


@router.post("/records/{record_id:path}/sync", response_model=RegistryRecordDetail)
def sync_record(record_id: str, user: AuthUser = Depends(require_admin)):
    """Re-fetch the record's definition from its synchronisation source.

    Admin-only like every other write: the fetch runs with the registry's
    outbound credentials and rewrites the descriptor (and, as AWS does on sync,
    the record's name, description and version from what the source says).
    """
    op = _begin_edit(user, "record.sync", record_id)
    try:
        synced = _registry().trigger_sync(record_id)
    except Exception as exc:
        _fail_edit(user, "record.sync", record_id, op, exc)
        _fail(exc)
    audit(user, "record.sync", _record_key(record_id))
    return synced


@router.delete("/records/{record_id:path}")
def delete_record(record_id: str, user: AuthUser = Depends(require_admin)):
    """Delete a record, and with it any bundle it was the only pointer to.

    Deprecation deliberately does not do this: a deprecated record is kept for the
    audit trail, and harnesses already composed against its prefix keep working.
    Deleting the record removes the last thing that knew where the bundle was, so
    leaving the objects behind would just be unreachable storage.
    """
    try:
        registry = _registry()
        source = None
        try:
            detail = registry.get_record(record_id)
            if detail.descriptor_type == DESCRIPTOR_AGENT_SKILLS:
                source = skill_source_of(detail.descriptor_content)
        except Exception as exc:
            # A record that cannot be read can still be deleted; losing the bundle
            # cleanup is better than refusing the delete.
            logger.warning("Could not read %s before delete: %s", record_id, exc)

        registry.delete_record(record_id)
        audit(user, "record.delete", _record_key(record_id),
              after={"bundle": source["uri"]} if source else None)

        if source:
            try:
                removed = _bundles().delete_prefix(source["uri"])
                logger.info("Removed %d bundle object(s) for %s", removed, record_id)
            except Exception as exc:
                # The record is already gone, so this cannot fail the request.
                logger.warning(
                    "Could not remove bundle %s for %s: %s",
                    source["uri"],
                    record_id,
                    exc,
                )
        return {"deleted": record_id}
    except Exception as exc:
        _fail(exc)
