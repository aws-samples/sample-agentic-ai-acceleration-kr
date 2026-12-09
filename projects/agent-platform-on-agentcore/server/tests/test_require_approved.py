"""Chat binding tolerates deployed-fallback ids and a registry outage, but a
DRAFT record on a working registry is still refused."""
import os
import sys
from types import SimpleNamespace

import pytest
from botocore.exceptions import ClientError

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from services.streaming_service import AgentNotApproved, StreamingService  # noqa: E402


class _Reg:
    def __init__(self, exc=None, status="APPROVED"):
        self._exc, self._status = exc, status

    def get_record(self, record_id):
        if self._exc:
            raise self._exc
        return SimpleNamespace(status=self._status)
    def chattable_record(self, record_id):
        # The approval gate reads the chattable revision; these doubles have one.
        return self.get_record(record_id)


def _svc(reg):
    s = StreamingService.__new__(StreamingService)
    s.registry_service = reg
    return s


def test_synthetic_deployed_id_skips_lookup():
    class Boom:
        def get_record(self, rid):
            raise AssertionError("should not be called")
        def chattable_record(self, record_id):
            # The approval gate reads the chattable revision; these doubles have one.
            return self.get_record(record_id)

    _svc(Boom())._require_approved("deployed:arn:aws:...:harness/hx", "hx")


def test_client_error_is_tolerated():
    err = ClientError({"Error": {"Code": "AccessDeniedException"}}, "GetRegistryRecord")
    _svc(_Reg(exc=err))._require_approved("rec-1", "a")


def test_other_failures_still_fail_closed():
    with pytest.raises(AgentNotApproved):
        _svc(_Reg(exc=RuntimeError("boom")))._require_approved("rec-1", "a")


def test_draft_still_blocked():
    with pytest.raises(AgentNotApproved):
        _svc(_Reg(status="DRAFT"))._require_approved("rec-1", "a")


# --- `deployed:` ids on a configured registry -------------------------------
# The prefix used to return before any check, so any READY harness — composing
# one is open to every signed-in user — chatted without curation.

class _Up:
    """A configured registry that answers."""
    def reachable(self):
        return True


class _Down:
    def reachable(self):
        return False


@pytest.fixture
def registry_on(monkeypatch):
    from services import agent_access
    monkeypatch.setattr(agent_access, "registry_enabled", lambda: True)
    monkeypatch.setattr(agent_access, "_default_runtime_arn", lambda _=None: "arn:aws:rt/default")


def test_a_deployed_id_is_refused_while_the_registry_answers(registry_on):
    with pytest.raises(AgentNotApproved):
        _svc(_Up())._require_approved("deployed:arn:aws:harness/mine", "mine")


def test_a_deployed_id_still_binds_during_a_registry_outage(registry_on):
    _svc(_Down())._require_approved("deployed:arn:aws:harness/mine", "mine")


def test_the_default_runtime_binds_by_its_deployed_id(registry_on):
    _svc(_Up())._require_approved("deployed:arn:aws:rt/default", "default")


def test_resolving_a_deployed_id_is_refused_on_a_working_registry(registry_on):
    from services.agent_access import AgentTargetMismatch, _resolve_record
    with pytest.raises(AgentTargetMismatch):
        _resolve_record("deployed:arn:aws:harness/mine", _Up())
