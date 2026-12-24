"""Who may read what nobody has approved yet.

A record's descriptors, and the prompt and tools of the harness it points at, are
what a review exists to look at first. Until then they are for the person who
registered them and the admins; everyone else gets the card. Every route that
returns any of it asks here, so one of them cannot answer what another refuses.
"""
import logging
from typing import Any, Optional

from models.harness import ComposableRecord, HarnessSummary
from models.registry import RegistryRecordSummary
from services.registry_service import OWNER_FIELD, owner_identity

logger = logging.getLogger(__name__)

# What a card in the list shows: not the ARNs, which a prompt is read by.
CARD_FIELDS = set(RegistryRecordSummary.model_fields) - {
    "agent_runtime_arn", "harness_arn", "qualifier", "source_arn"}
# A composer follows their new harness to READY by these.
_HARNESS_CARD_FIELDS = {
    "harness_id", "harness_arn", "harness_name", "status", "runtime_arn",
    "failure_reason", "created_at", "updated_at"}


def is_reviewed(record: Any) -> bool:
    """Only APPROVED says so: a draft can be deprecated without anyone approving it."""
    return (getattr(record, "status", None) or "").upper() == "APPROVED"


def owned_by(record: Any, user: Any) -> bool:
    """Whether the server recorded this person as the one who registered it."""
    owner = str((getattr(record, "custom_metadata", None) or {}).get(OWNER_FIELD) or "").strip().lower()
    return bool(owner) and owner in {
        str(v).strip().lower() for v in (owner_identity(user), user.email, user.username, user.sub, user.idp_sub) if v}


def may_read(record: Any, user: Optional[Any]) -> bool:
    """`user` None = server-internal, nothing to hide."""
    return user is None or user.is_admin or is_reviewed(record) or owned_by(record, user)


def record_card(record: RegistryRecordSummary) -> RegistryRecordSummary:
    """The same kind of object (summary or detail) with only the card filled in."""
    return type(record)(**record.model_dump(include=CARD_FIELDS))


def composable_card(record: ComposableRecord) -> ComposableRecord:
    return record.model_copy(update={"url": None, "gateway_arn": None, "s3_uri": None})


def harness_card(harness: HarnessSummary) -> HarnessSummary:
    # None, not the model's []: "not shown", which is not "nothing marked".
    return HarnessSummary(**harness.model_dump(include=_HARNESS_CARD_FIELDS), confirm_tools=None)


def readable_deployments(registry: Any, user: Any) -> set:
    """The ARNs a member may read the definition of: those an approved revision, or
    a record of their own, points at. A harness carries no owner or approval of
    its own. A registry that cannot be read vouches for nothing."""
    try:
        records = registry.agent_records()
        vouched = [r for r in registry.published_summaries(records) if is_reviewed(r)]
        vouched += [r for r in records if owned_by(r, user)]
    except Exception as exc:  # noqa: BLE001 — an authorization read fails closed
        logger.warning("Could not read which deployments are approved: %s", exc)
        return set()
    return {arn for r in vouched for arn in (r.harness_arn, r.agent_runtime_arn, r.source_arn) if arn}
