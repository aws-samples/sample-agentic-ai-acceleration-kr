"""
Thread service for business logic
"""
import random
import time
import uuid
from functools import wraps
from typing import Dict, Any, Callable, List, Optional
from datetime import datetime

from repositories.thread_repository import ThreadAlreadyExists, ThreadConflict, ThreadNotFound, ThreadRepository
from models.thread import Thread, ThreadStateUpdate, ThreadStatus
from models.common import ThreadStatus as ThreadStatusEnum
from core.config import LEGACY_BASIC_CHAT_RECORD_ID, OVERRIDES_METADATA_KEY


def retry_conflicts(change):
    """Reapply a logical edit to a fresh row when another writer committed first."""
    @wraps(change)
    def apply(*args, **kwargs):
        for attempt in range(8):
            try:
                return change(*args, **kwargs)
            except ThreadConflict:
                if attempt == 7:
                    raise
                # A direct PutItem may race an in-flight turn transaction.
                time.sleep(random.uniform(0, min(0.1, 0.005 * 2**attempt)))
    return apply


@retry_conflicts
def mutate_thread(service: "ThreadService", thread_id: str, change: Callable[[Thread], None]) -> Thread:
    thread = service.get_thread(thread_id)
    if thread is None:
        raise ThreadNotFound(f"Thread {thread_id} not found")
    if thread.values is None:
        thread.values = {}
    change(thread)
    thread.updated_at = datetime.utcnow().isoformat()
    service.repository.update(thread_id, thread)
    return thread


def save_messages(service: "ThreadService", thread_id: str, messages: list, *, append_only: bool = False) -> Thread:
    """Apply this edit to the latest transcript. Untyped and id-less messages append."""
    def change(thread):
        stored = list(thread.values.get("messages") or [])
        for message in messages:
            if isinstance(message, dict) and message.get("id") and message.get("type"):
                index = next((i for i, old in enumerate(stored) if isinstance(old, dict)
                              and old.get("type") == message["type"] and old.get("id") == message["id"]), None)
                if index is not None:
                    if not append_only:
                        stored[index] = message
                    continue
            stored.append(message)
        thread.values["messages"] = stored
    return mutate_thread(service, thread_id, change)


class ThreadForbidden(Exception):
    """The thread exists but belongs to another user."""


class ThreadAgentMismatch(Exception):
    """The thread is pinned to a different agent than the one being invoked.

    Distinct from ThreadForbidden because it is not an entitlement problem: the
    caller owns the thread. It is a state conflict, and the fix is a new thread
    rather than different credentials — so the route answers 409, not 403.
    """


class ThreadService:
    """Service for thread business logic"""

    def __init__(self, repository: ThreadRepository):
        self.repository = repository

    def require_owned(
        self, thread_id: str, owner_sub: str, is_admin: bool = False
    ) -> Thread:
        """The thread, if this caller may use it. Otherwise it raises.

        The single ownership check behind every thread route, and behind the
        artifact and attachment routes that address data through a thread id.

        `ThreadForbidden` (403) rather than 404 on a mismatch, matching
        `require_admin`: the caller is known, just not entitled. It does confirm
        the id exists, which is an accepted trade for a debuggable boundary.

        Admin passes, read and write alike, as it does for knowledge bases
        (`KnowledgeService._readable`/`_writable`) — one rule across the
        platform's user data rather than a different answer per feature.

        `is_admin` is a parameter rather than something read off an AuthUser
        here, so the streaming path can pass False: see get_or_create_thread.
        """
        thread = self.repository.get(thread_id)
        if not thread:
            raise ThreadNotFound(f"Thread {thread_id} not found")
        if is_admin:
            return thread
        # An absent owner is nobody, not everybody: records written before
        # ownership existed must not stay readable by any account. The backfill
        # script (scripts/backfill_thread_owner.py) is how they get an owner.
        if not thread.owner_sub or thread.owner_sub != owner_sub:
            raise ThreadForbidden(f"Thread {thread_id} belongs to another user")
        return thread

    def owners_of(self, thread_ids: List[str]) -> Dict[str, str]:
        """thread id -> owner sub, for the threads that exist."""
        return self.repository.owners_of(thread_ids)

    def get_thread(self, thread_id: str) -> Optional[Thread]:
        """Get thread by ID, with no ownership check.

        Internal reads only — routes must go through require_owned.
        """
        return self.repository.get(thread_id)

    def search_threads(
        self,
        owner_sub: Optional[str],
        limit: int = 20,
        offset: int = 0,
        sort_by: str = "updated_at",
        sort_order: str = "desc",
        status: Optional[ThreadStatusEnum] = None,
        metadata: Optional[Dict[str, Any]] = None,
        agent_record_id: Optional[str] = None,
    ) -> List[Thread]:
        """The caller's own threads, or everyone's when `owner_sub` is None.

        `agent_record_id` narrows to the threads one agent answered in; the
        insights drill-down needs that list to fetch a span timeline or start an
        evaluation, and neither the registry nor the usage counters hold it.
        """
        return self.repository.search(
            owner_sub=owner_sub,
            limit=limit,
            offset=offset,
            sort_by=sort_by,
            sort_order=sort_order,
            status=status,
            metadata=metadata,
            agent_record_id=agent_record_id,
        )

    def create_thread(
        self,
        owner_sub: str,
        thread_data: Optional[Dict[str, Any]] = None,
        agent_record_id: str = "",
        agent_name: str = "",
    ) -> Thread:
        """Create a new thread owned by `owner_sub`.

        The agent may be left unset here: an empty thread has no memory events
        yet, so the first turn can still pin it (see get_or_create_thread).
        """
        thread_id = str(uuid.uuid4())

        thread = Thread(
            thread_id=thread_id,
            created_at=datetime.utcnow().isoformat(),
            updated_at=datetime.utcnow().isoformat(),
            values=thread_data or {},
            status=ThreadStatusEnum.IDLE,
            metadata=None,
            owner_sub=owner_sub,
            agent_record_id=agent_record_id,
            agent_name=agent_name,
        )
        while True:
            try:
                return self.repository.create(thread)
            except ThreadAlreadyExists:
                thread.thread_id = str(uuid.uuid4())

    @staticmethod
    def _has_turns(thread: Thread) -> bool:
        """Whether anything has been said in this thread.

        The dividing line for pinning an unpinned thread: the hazard is only ever
        about memory events that already exist, and a thread with no turns has
        none.
        """
        messages = (thread.values or {}).get("messages")
        return bool(messages)

    @retry_conflicts
    def get_or_create_thread(
        self,
        thread_id: str,
        owner_sub: str,
        initial_values: Optional[Dict[str, Any]] = None,
        agent_record_id: str = "",
        agent_name: str = "",
        agent_target: Optional[Dict[str, Optional[str]]] = None,
        adopted_model_id: Optional[str] = None,
    ) -> Thread:
        """Open a server-allocated thread for its owner's next turn.

        Stored artifacts and runtime sessions can outlive deletion. A missing ID
        must stay inaccessible even when the conversation row no longer exists.
        Admins may inspect another owner's conversation but cannot run a turn
        in it, since the runtime uses the caller's own memory identity.
        """
        thread = self.require_owned(thread_id, owner_sub)
        thread = self._pin_agent(thread, agent_record_id, agent_name, adopted_model_id)
        if agent_target and agent_record_id and thread.agent_record_id == agent_record_id:
            thread.agent_target = agent_target
        thread.status = ThreadStatusEnum.BUSY
        return self.repository.update(thread_id, thread)

    def _pin_agent(
        self,
        thread: Thread,
        agent_record_id: str,
        agent_name: str,
        adopted_model_id: Optional[str] = None,
    ) -> Thread:
        """Bind the thread to this agent, or refuse if it is bound to another.

        Three cases, in the order they are decided:

        - Already pinned to this agent: nothing to do, the common path.
        - Pinned to a different one: refuse. Continuing would either mix both
          agents' turns into one AgentCore Memory event stream or hand the agent
          a conversation it has no memory of — see Thread.agent_record_id.
        - Not pinned: adopt this agent, but only while the thread has no turns.
          A thread with turns predates pinning, and its memory events are already
          attributed to an agent this record cannot name. Claiming it for whoever
          happens to speak next would assert a fact we do not have, so those stay
          unpinned and refuse — the backfill script is how they get an agent.

        A caller that names no agent (`agent_record_id` empty) is left alone
        rather than refused: a local runtime configured by ARN alone has no
        registry record, and that path worked before pinning existed.

        A thread pinned by the retired basic-chat path is the one exception to
        "pinned to a different one": it moves onto the record the binding
        resolved for it (the default agent), see _adopt_default_agent.
        """
        if not agent_record_id:
            return thread

        if thread.agent_record_id == LEGACY_BASIC_CHAT_RECORD_ID:
            return self._adopt_default_agent(thread, agent_record_id, agent_name, adopted_model_id)

        if thread.agent_record_id:
            if thread.agent_record_id != agent_record_id:
                raise ThreadAgentMismatch(
                    f"Thread {thread.thread_id} is bound to agent "
                    f"'{thread.agent_name or thread.agent_record_id}'. Start a "
                    "new chat to talk to a different agent."
                )
            # Refresh the display name: the record may have been renamed since.
            if agent_name and thread.agent_name != agent_name:
                thread.agent_name = agent_name
            return thread

        if self._has_turns(thread):
            raise ThreadAgentMismatch(
                f"Thread {thread.thread_id} predates agent pinning and cannot "
                "be continued: which agent wrote its history is not recorded. "
                "Start a new chat."
            )

        thread.agent_record_id = agent_record_id
        thread.agent_name = agent_name
        return thread

    @staticmethod
    def _adopt_default_agent(
        thread: Thread, agent_record_id: str, agent_name: str, adopted_model_id: Optional[str]
    ) -> Thread:
        """Move a basic-chat thread onto the default agent's record.

        The model it was pinned to becomes the thread's override — the same
        place a harness thread keeps a chosen model — so the conversation keeps
        answering with the model it was built under. An override already present
        wins: it is a later, explicit choice. The retired attribute is cleared so
        this runs once.
        """
        if adopted_model_id:
            metadata = dict(thread.metadata or {})
            overrides = dict(metadata.get(OVERRIDES_METADATA_KEY) or {})
            overrides.setdefault("modelId", adopted_model_id)
            metadata[OVERRIDES_METADATA_KEY] = overrides
            thread.metadata = metadata
        thread.agent_record_id = agent_record_id
        thread.agent_name = agent_name
        thread.basic_chat_model_id = None
        return thread

    def update_thread_state(self, thread_id: str, update: ThreadStateUpdate) -> Thread:
        def change(thread):
            if update.values:
                thread.values.update(update.values)
            if update.metadata:
                thread.metadata = {**(thread.metadata or {}), **update.metadata}
        return mutate_thread(self, thread_id, change)

    def update_thread_status(self, thread_id: str, status: ThreadStatusEnum) -> Thread:
        def change(thread):
            thread.status = status
        return mutate_thread(self, thread_id, change)

    def update_thread_messages(self, thread_id: str, messages: List[Dict[str, Any]]) -> Thread:
        return save_messages(self, thread_id, messages)

    @retry_conflicts
    def merge_thread_values(
        self,
        thread_id: str,
        new_values: Dict[str, Any],
    ) -> Thread:
        """Merge new values into thread, preserving existing messages"""
        thread = self.repository.get(thread_id)
        if not thread:
            raise ValueError(f"Thread {thread_id} not found")
        
        if thread.values is None:
            thread.values = {}
        
        # Preserve existing messages
        existing_messages = thread.values.get("messages", [])
        
        # Add new messages from request
        if "messages" in new_values:
            new_messages = new_values.get("messages", [])
            
            # Create a map of existing message IDs to avoid duplicates
            existing_ids = {msg.get("id") for msg in existing_messages if isinstance(msg, dict) and msg.get("id")}
            
            # Add new messages that don't already exist
            for new_msg in new_messages:
                if isinstance(new_msg, dict) and new_msg.get("id"):
                    if new_msg.get("id") not in existing_ids:
                        existing_messages.append(new_msg)
                        existing_ids.add(new_msg.get("id"))
                else:
                    # Messages without IDs are always added
                    existing_messages.append(new_msg)
            
            # Keep existing messages and add new ones
            thread.values["messages"] = existing_messages
            # Update other values (todos, files, etc.) normally
            other_values = {k: v for k, v in new_values.items() if k != "messages"}
            thread.values.update(other_values)
        else:
            # No messages in request, just update other values
            thread.values.update(new_values)
        
        thread.updated_at = datetime.utcnow().isoformat()
        return self.repository.update(thread_id, thread)

    def delete_thread(self, thread_id: str) -> None:
        """Delete a thread"""
        if not self.repository.get(thread_id):
            raise ValueError(f"Thread {thread_id} not found")
        self.repository.delete(thread_id)







