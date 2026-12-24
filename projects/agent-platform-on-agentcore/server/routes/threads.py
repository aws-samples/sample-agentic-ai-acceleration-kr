"""
Thread routes.

Every route depends on `current_user`, including the writes: creating a thread
and streaming a run *are* an ordinary user's chat, so `require_admin` here would
leave non-admins unable to start a conversation at all.

A session alone is not enough, though — a thread belongs to the Cognito `sub`
that created it, and every route below is scoped through
`ThreadService.require_owned`: 404 for a thread that does not exist, 403 for one
that belongs to someone else. The attachment routes are included because their
bytes are addressed by thread id, so leaving them ungated would leak the files
out of an otherwise closed thread.

Admin sees and may delete everything, matching knowledge bases. The one
exception is streaming a run: that is not administration and it would write
another user's conversation into the admin's own AgentCore Memory scope — see
`ThreadService.get_or_create_thread`.

Streaming carries a second check on a different axis: a thread is pinned to one
registry agent, and a turn addressed to another is 409. Ownership asks *who* may
speak; this asks *which agent* may answer, and mixing two would collide their
AgentCore Memory scopes — see `Thread.agent_record_id`.

test_thread_ownership.py is the regression guard. test_route_auth.py pins the
auth dependency of each route but says nothing about ownership; a new route here
needs a case in both.
"""
import asyncio
import json
import unicodedata
from urllib.parse import quote
from fastapi import APIRouter, Depends, HTTPException, Query, Body, Request, File, UploadFile
from fastapi.responses import StreamingResponse, Response
from typing import Literal, List, Optional, Dict, Any, Union
from pydantic import BaseModel, Field
from models import (
    Thread,
    ThreadStatus,
    ThreadStateUpdate,
    StreamRequest,
)
from core.auth import AuthUser, current_user
from models.common import StreamConfig
from core.dependencies import (
    thread_service,
    streaming_service,
    attachment_service,
    browser_screenshot_service,
    tool_approval_service,
)
from agents.agentcore_client import AgentCoreClient
from services.audit_service import audit
from services.tool_approval_service import AlreadyDecided, NoSuchCall
from models.attachment import MAX_BYTES, Attachment, UnsupportedAttachment
from services.attachment_service import AttachmentNotFound, AttachmentsNotConfigured
from services.browser_screenshot_service import (
    ScreenshotNotFound,
    ScreenshotUnavailable,
    ScreenshotsNotConfigured,
)
from services.budget_service import BudgetExceeded
from services.streaming_service import AgentNotApproved, SSE_HEADERS
import services.streaming_service as streaming_module
from services import turn_queue
from repositories.thread_repository import ThreadConflict, ThreadTooLarge
from services.run_broker import RunAlreadyActive
from services.run_leases import RunLeaseUnavailable
from services.run_leases import FORWARDED_HEADER, RUN_ID_HEADER, forward_cancel, open_peer_stream
from services.agent_access import AgentTargetMismatch
from services.thread_service import (
    ThreadAgentMismatch,
    ThreadForbidden,
    ThreadNotFound,
)
import logging

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/threads", tags=["threads"])


def _owned(thread_id: str, user: AuthUser) -> Thread:
    """A thread this caller may use, or the matching HTTP error.

    Every handler starts here rather than each translating the two exceptions
    itself, so a route cannot accidentally report "not found" for a thread it
    refused on ownership grounds, or vice versa.

    Admin passes, on writes as well as reads.
    """
    try:
        return thread_service.require_owned(
            thread_id, user.sub, is_admin=user.is_admin
        )
    except ThreadNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ThreadForbidden as exc:
        raise HTTPException(status_code=403, detail=str(exc))


#
# The handlers below are deliberately plain `def`, not `async def`: every one of
# them calls straight into blocking boto3. Declared `async`, they run *on* the
# event loop, so a single DynamoDB scan stalls every other request in the process
# — concurrent /threads calls serialised at ~200ms each and degraded to ~5s under
# load, which is what made the thread list hang while a chat was streaming. As
# plain `def`, FastAPI dispatches them to its threadpool instead. Handlers that
# genuinely await (the streaming ones) stay `async def`.
#


@router.get("/{thread_id}")
def get_thread(
    thread_id: str,
    user: AuthUser = Depends(current_user),
):
    """Get thread by ID, repairing a busy row stranded by a killed task."""
    thread = _owned(thread_id, user)
    if thread.status == ThreadStatus.BUSY:
        broker = streaming_service.run_broker
        if broker.leases and not broker.get(thread_id):
            try:
                repaired = broker.leases.interrupt_orphan(thread_id)
            except Exception:
                logger.warning("Could not check the busy status of thread %s", thread_id, exc_info=True)
            else:
                if repaired:
                    return _owned(thread_id, user)
    return thread


@router.get("")
def search_threads(
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    sort_by: str = Query("updated_at", pattern="^(updated_at|created_at)$"),
    sort_order: str = Query("desc", pattern="^(asc|desc)$"),
    status: Optional[ThreadStatus] = Query(None),
    metadata: Optional[str] = Query(None),  # JSON string
    user: AuthUser = Depends(current_user),
):
    """The caller's own threads — every thread, for an admin"""
    try:
        metadata_dict = json.loads(metadata) if metadata else {}
    except json.JSONDecodeError:
        metadata_dict = {}

    threads = thread_service.search_threads(
        # None means unscoped. Admin sees the whole table, so the sidebar
        # matches what the per-thread routes will actually open.
        owner_sub=None if user.is_admin else user.sub,
        limit=limit,
        offset=offset,
        sort_by=sort_by,
        sort_order=sort_order,
        status=status,
        metadata=metadata_dict,
    )

    # Return as list (LangGraph SDK expects a list)
    return threads


@router.post("")
def create_thread(
    thread_data: Optional[Dict[str, Any]] = Body(None),
    user: AuthUser = Depends(current_user),
):
    """Create a new thread owned by the caller"""
    # The owner comes from the verified token, never from thread_data: the body
    # is stored as the thread's `values` and is entirely caller-controlled.
    try:
        return thread_service.create_thread(owner_sub=user.sub, thread_data=_client_values(thread_data))
    except ThreadTooLarge as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc


# Thread values only the server writes. The transcript is what later reads trust
# — a stored tool result names the screenshot object to serve back, for one —
# so a client may not replace it wholesale; turns add to it through the stream.
_SERVER_ONLY_VALUES = ("messages", "mcpApps")


def _client_values(values: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not isinstance(values, dict):
        return values
    return {k: v for k, v in values.items() if k not in _SERVER_ONLY_VALUES}


@router.get("/{thread_id}/state")
def get_thread_state(
    thread_id: str,
    user: AuthUser = Depends(current_user),
):
    """Get thread state"""
    thread = _owned(thread_id, user)

    return {
        "values": thread.values or {},
        "metadata": thread.metadata or {},
    }


@router.patch("/{thread_id}/state")
def update_thread_state(
    thread_id: str,
    update: ThreadStateUpdate,
    user: AuthUser = Depends(current_user),
):
    """Update thread state"""
    _owned(thread_id, user)
    update = update.model_copy(update={"values": _client_values(update.values)})
    try:
        thread = thread_service.update_thread_state(thread_id, update)
        return thread
    except ThreadTooLarge as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    except ThreadConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


async def _stream(thread_id: str, request: StreamRequest, user: AuthUser):
    """Start a turn in a thread allocated by POST /threads."""
    try:
        return await streaming_service.stream_thread_execution(
            thread_id,
            request,
            # `sub`, not `username`: Memory scopes are long-lived and a
            # reassigned username would inherit the previous account's memory.
            actor_id=user.sub or None,
            owner_sub=user.sub,
            caller=user,
        )
    except ThreadNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ThreadForbidden as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except AgentNotApproved as exc:
        # Also 403, but about the agent rather than the caller: only an APPROVED
        # registry record may be pinned to a new thread. The UI keeps unapproved
        # agents out of the picker; this holds the same line against a request
        # that names the record id directly.
        raise HTTPException(status_code=403, detail=str(exc))
    except AgentTargetMismatch as exc:
        # The ARNs or model the request named are not the bound agent's. The
        # server derives the target itself (services/agent_access.py); a client
        # that disagrees is trying to reach something it was not given.
        raise HTTPException(status_code=403, detail=str(exc))
    except BudgetExceeded as exc:
        # 429: nothing is wrong with the request or the caller's rights; they
        # (or their team) have spent today's limit. The detail says which limit,
        # how much, and when it lifts, and the client shows it as is.
        raise HTTPException(status_code=429, detail=str(exc))
    except ThreadAgentMismatch as exc:
        # 409, not 403: the caller owns this thread, so it is a conflict with the
        # thread's state rather than a permission failure. The client turns this
        # into "start a new chat", which is the only resolution.
        raise HTTPException(status_code=409, detail=str(exc))
    except RunLeaseUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc), headers={"Retry-After": "1"}) from exc
    except ThreadConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except RunAlreadyActive as exc:
        # 409 like ThreadAgentMismatch: the thread is the caller's, but it is
        # already running a turn. A second tab sent this; it should attach
        # (GET …/runs/stream) rather than start another.
        raise HTTPException(status_code=409, detail=f"Thread {exc} already has a run in flight")


@router.post("/{thread_id}/runs/stream")
async def stream_thread_run(
    thread_id: str,
    request: StreamRequest = Body(...),
    user: AuthUser = Depends(current_user),
):
    """Stream thread execution (Server-Sent Events) - LangGraph SDK compatible endpoint"""
    return await _stream(thread_id, request, user)


@router.post("/{thread_id}/stream")
async def stream_thread_direct(
    thread_id: str,
    request: StreamRequest,
    user: AuthUser = Depends(current_user),
):
    """Stream thread execution (direct endpoint)"""
    return await _stream(thread_id, request, user)


class QueuedMessage(BaseModel):
    id: str = Field(min_length=1, max_length=64)
    content: Union[str, List[Dict[str, Any]]]


class QueueTurnRequest(BaseModel):
    message: QueuedMessage
    config: Optional[StreamConfig] = None


def _own_thread(thread_id: str, user: AuthUser) -> Thread:
    """The caller's own thread. An admin is somebody else here: a queued request
    runs with its sender's rights, so only the owner may add or release one."""
    try:
        return thread_service.require_owned(thread_id, user.sub, is_admin=False)
    except ThreadNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ThreadForbidden as exc:
        raise HTTPException(status_code=403, detail=str(exc))


def _run_in_flight(thread_id: str) -> bool:
    broker = streaming_service.run_broker
    if broker.get(thread_id) is not None:
        return True
    try:
        return broker.remote_holder(thread_id) is not None
    except Exception:
        # Unknown: say no, and the start that follows is refused by the claim.
        logger.warning("Run lease for thread %s unreadable", thread_id, exc_info=True)
        return False


@router.post("/{thread_id}/queued-turns")
async def queue_turn(thread_id: str, body: QueueTurnRequest, user: AuthUser = Depends(current_user)):
    """Send a request while the agent is still working (services/turn_queue.py).

    `started` is true when nothing was running any more and the queue began to
    move at once: the turn may end while this request is on its way.
    """
    await asyncio.to_thread(_own_thread, thread_id, user)
    try:
        thread = await asyncio.to_thread(
            turn_queue.add, thread_service, thread_id, body.message.model_dump(),
            body.config.model_dump(exclude_none=True) if body.config else {},
        )
    except turn_queue.QueueRefused as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ThreadNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ThreadTooLarge as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    except ThreadConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    # Checked after the write, never before: a run that ends in between has
    # already looked at the queue or is about to, and one of the two sees it.
    started = False
    if not await asyncio.to_thread(_run_in_flight, thread_id):
        started = await streaming_service.start_queued_turn(thread_id, user)
    return {"queued_turns": thread.queued_turns, "started": started}


@router.delete("/{thread_id}/queued-turns/{message_id}")
def drop_queued_turn(thread_id: str, message_id: str, user: AuthUser = Depends(current_user)):
    """Take a waiting request back. One that already started is not in the list,
    and stopping it is the run's own Stop."""
    _own_thread(thread_id, user)
    try:
        return {"queued_turns": turn_queue.remove(thread_service, thread_id, message_id).queued_turns}
    except ThreadNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ThreadConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


def _run_holder(thread_id: str, request: Request) -> Optional[str]:
    """The other server task running this thread's turn, if the run is not here.

    None for a request another task already forwarded: that task read the same
    lease and sent it here, so the answer is whatever this task has.
    """
    if request.headers.get(FORWARDED_HEADER):
        return None
    try:
        return streaming_service.run_broker.remote_holder(thread_id)
    except Exception:
        logger.warning("Run lease for thread %s unreadable", thread_id, exc_info=True)
        return None


@router.get("/{thread_id}/runs/stream")
async def attach_thread_run(thread_id: str, request: Request, user: AuthUser = Depends(current_user)):
    """Follow a run already in flight on this thread.

    Replays every frame the run has produced, then tails it live. This is how a
    reopened `busy` thread catches up after the browser left: the run itself
    never depended on the browser staying.

    A run on another server task is relayed from it (services/run_leases.py).
    Async for that relay; the two blocking reads go to the threadpool.
    """
    await asyncio.to_thread(_owned, thread_id, user)
    run = streaming_service.run_broker.get(thread_id)
    if run is None:
        holder = await asyncio.to_thread(_run_holder, thread_id, request)
        if holder:
            relayed = await open_peer_stream(holder, request.url.path, request.headers.get("authorization"))
            if relayed is not None:
                return StreamingResponse(relayed, media_type="text/event-stream", headers=SSE_HEADERS)
        # Not an error for the UI: the run finished (or never existed) and the
        # stored record is now the truth. The client re-reads the thread.
        raise HTTPException(status_code=404, detail="No run in flight on this thread")

    async def body():
        # First, which stored messages predate this run (plus its own question).
        # The client has just loaded the row, which also holds this run's
        # partial work under the same ids the replay is about to rebuild; this
        # tells it exactly what to keep instead of guessing from the last human
        # message — a guess that cut one turn too many for a run started without
        # a new human message, or when the row was read before the question was
        # saved.
        baseline = {"event": "run_baseline", "data": {"message_ids": run.baseline_message_ids}}
        yield f"data: {json.dumps(baseline)}\n\n"
        # Read through the module at call time, like the start route does, so the
        # interval stays one knob (and one monkeypatch) for both.
        async for frame in run.subscribe(
            heartbeat_interval=streaming_module.HEARTBEAT_INTERVAL_SECONDS
        ):
            yield frame

    return StreamingResponse(body(), media_type="text/event-stream", headers=SSE_HEADERS)


def _cancel_run(thread_id: str, user: AuthUser, request: Request) -> Optional[str]:
    """Return the exact run stopped. Pin it before any network handoff."""
    broker = streaming_service.run_broker
    local = broker.get(thread_id)
    forwarded = request.headers.get(FORWARDED_HEADER)
    target = request.headers.get(RUN_ID_HEADER) if forwarded else None
    if forwarded and not target:
        return None
    if local is not None:
        run_id = target or local.run_id
        return run_id if broker.cancel(thread_id, owner_sub=user.sub, run_id=run_id) else None
    if forwarded or broker.leases is None:
        return None
    try:
        remote = broker.leases.remote_run(thread_id)
        if not remote:
            return None
        run_id = remote["run_id"]
        stopped = forward_cancel(remote["holder"], f"{router.prefix}/{thread_id}/runs/cancel",
                                 request.headers.get("authorization"), run_id)
        if stopped is None:
            stopped = broker.leases.request_cancel(thread_id, run_id, user.sub)
        return run_id if stopped else None
    except Exception:
        logger.warning("Could not stop run on thread %s", thread_id, exc_info=True)
        return None


@router.post("/{thread_id}/runs/cancel")
def cancel_thread_run(thread_id: str, request: Request, user: AuthUser = Depends(current_user)):
    """Stop the run on this thread, if any.

    Dropping the connection used to be the stop; now that a run outlives its
    connections, Stop has to say so explicitly. `cancelled: false` (200, not
    404) when nothing was running, so a Stop that races the run's own end is
    not an error on the client.
    """
    try:
        _owned(thread_id, user)
    except HTTPException as exc:
        # Not found is allowed through: a Stop during a first turn's setup
        # arrives before the thread row exists. The reservation it lands on is
        # bound to its reserver, so it can only ever cancel this caller's run.
        if exc.status_code != 404:
            raise
    run_id = _cancel_run(thread_id, user, request)
    if run_id and tool_approval_service.configured:
        try:
            tool_approval_service.deny_all_pending(AgentCoreClient._session_id(thread_id), run_id=run_id)
        except Exception:
            logger.warning("Could not release tool confirmations on thread %s", thread_id, exc_info=True)
    return {"cancelled": bool(run_id)}


class ToolApprovalDecision(BaseModel):
    decision: Literal["allow_once", "allow_for_thread", "deny"]


@router.post("/{thread_id}/tool-approvals/{tool_call_id}")
def decide_tool_approval(
    thread_id: str,
    tool_call_id: str,
    body: ToolApprovalDecision,
    user: AuthUser = Depends(current_user),
):
    """Answer "may this tool run?" for a harness tool call waiting on its
    confirmation card (services/tool_approval_service.py).

    Only the conversation's owner, and here an admin is somebody else: allowing
    a tool is acting as that person, not administration — the same reason an
    admin may not stream a run on another person's thread.

    The answer is a row the waiting hook Lambda reads, so this needs no run on
    this server task; the turn's own task sees the row change and updates the
    card. 409 when the question was already answered or had lapsed.

    The audit record names the tool and the scope, never the input: a tool
    input can hold anything the conversation did.
    """
    if not tool_approval_service.configured:
        raise HTTPException(status_code=404, detail="Tool confirmation is not enabled")
    try:
        thread_service.require_owned(thread_id, user.sub, is_admin=False)
    except ThreadNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ThreadForbidden as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    # Derived here, never taken from the request: the session a caller may
    # answer for is the one their own thread runs on.
    session_id = AgentCoreClient._session_id(thread_id)
    tool = tool_approval_service.tool_of(session_id, tool_call_id)
    try:
        outcome = tool_approval_service.decide(session_id, tool_call_id, body.decision, user.sub)
    except NoSuchCall:
        raise HTTPException(status_code=404, detail="확인을 기다리는 도구 호출이 없습니다.")
    except AlreadyDecided:
        raise HTTPException(status_code=409, detail="이미 처리되었거나 시간이 지난 요청입니다.")
    if body.decision == "deny":
        audit(user, "tool.deny", f"thread/{thread_id}", after={"tool": tool})
    else:
        audit(user, "tool.approve", f"thread/{thread_id}", after={
            "tool": tool, "scope": "thread" if body.decision == "allow_for_thread" else "once"})
    return {"outcome": outcome}


@router.delete("/{thread_id}")
def delete_thread(
    thread_id: str,
    request: Request,
    user: AuthUser = Depends(current_user),
):
    """Delete a thread"""
    _owned(thread_id, user)
    # A run no longer dies with its connection, so it would keep spending model
    # and harness time on a thread nobody can see — and its next persist could
    # put the deleted row back.
    _cancel_run(thread_id, user, request)
    try:
        thread_service.delete_thread(thread_id)
        return {"status": "deleted"}
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.post("/{thread_id}/attachments", response_model=Attachment)
def upload_attachment(
    thread_id: str,
    file: UploadFile = File(...),
    user: AuthUser = Depends(current_user),
):
    """Store one attachment and return the reference the message will carry.

    Plain `def` like its neighbours. It used to be `async def` to await the
    body, which put the ownership read and the S3 write on the event loop; the
    upload is already spooled, so it is read synchronously on the threadpool.

    New chats allocate the thread before uploading the first attachment.
    """
    _owned(thread_id, user)
    body = file.file.read(MAX_BYTES + 1)
    try:
        return attachment_service.store(thread_id, file.filename or "file", body)
    except AttachmentsNotConfigured as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except UnsupportedAttachment as exc:
        # Oversize gets its own code: the UI says something different for it.
        status = 413 if "too large" in str(exc).lower() else 400
        raise HTTPException(status_code=status, detail=str(exc))


@router.get("/{thread_id}/attachments/{attachment_id}")
def get_attachment(
    thread_id: str,
    attachment_id: str,
    user: AuthUser = Depends(current_user),
):
    """Stream an attachment back for a thumbnail or a download."""
    _owned(thread_id, user)
    try:
        body, media_type, filename = attachment_service.fetch(thread_id, attachment_id)
    except AttachmentsNotConfigured as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except AttachmentNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc))

    # HTTP headers are latin-1, so a non-ASCII filename cannot go in `filename=`
    # — the ASGI server raises UnicodeEncodeError and the request becomes a 500.
    # RFC 5987's `filename*` carries the real name UTF-8 percent-encoded, with an
    # ASCII `filename` kept alongside for clients that ignore the extended form.
    stripped = (
        unicodedata.normalize("NFKD", filename)
        .encode("ascii", "ignore")
        .decode("ascii")
    )
    # A wholly non-ASCII name leaves nothing but the extension, so fall back to
    # the attachment id rather than serving a file called ".png". Every current
    # browser prefers `filename*` anyway; this is for the ones that do not.
    stem = stripped.rsplit(".", 1)[0] if "." in stripped else stripped
    ascii_fallback = stripped if stem else f"{attachment_id}{stripped}"
    disposition = (
        f'inline; filename="{ascii_fallback}"; '
        f"filename*=UTF-8''{quote(filename, safe='')}"
    )

    return Response(
        content=body,
        media_type=media_type,
        headers={"Content-Disposition": disposition},
    )


@router.get("/{thread_id}/browser-screenshots/{tool_call_id}")
def get_browser_screenshot(
    thread_id: str,
    tool_call_id: str,
    user: AuthUser = Depends(current_user),
):
    """The PNG a `browser_screenshot` tool call captured, by tool call id.

    The service checks the stored tool call and the gateway's capture scope
    against the owned thread. The key lives in its messages, which is why this only
    answers once the turn has been persisted: mid-stream the UI still has the
    Lambda's presigned URL and uses that.
    """
    thread = _owned(thread_id, user)
    try:
        body = browser_screenshot_service.fetch(
            (thread.values or {}).get("messages") or [], tool_call_id, AgentCoreClient._session_id(thread_id)
        )
    except (ScreenshotsNotConfigured, ScreenshotUnavailable) as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except ScreenshotNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc))

    # No Content-Disposition: this is rendered inline in a chat bubble, never
    # downloaded, and the filename is a millisecond timestamp nobody wants.
    return Response(content=body, media_type="image/png", headers={"Cache-Control": "private, no-store"})
