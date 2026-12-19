"""Chat binding tolerates deployed-fallback ids and a registry outage, but a
DRAFT record on a working registry is still refused."""
import os
import sys
from types import SimpleNamespace

import pytest
from botocore.exceptions import ClientError

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from services.agent_access import AgentNotApproved, _resolve_record, deployed_id_usable  # noqa: E402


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


def test_verification_requires_the_current_approved_revision():
    assert _resolve_record("rec-1", _Reg()).status == "APPROVED"
    for reg in (_Reg(status="DRAFT"), _Reg(exc=RuntimeError("down")),
                _Reg(exc=ClientError({"Error": {"Code": "AccessDeniedException"}}, "GetRegistryRecord"))):
        with pytest.raises(AgentNotApproved):
            _resolve_record("rec-1", reg)


def test_configured_registry_limits_synthetic_records_to_the_default_runtime(monkeypatch):
    from services import agent_access
    monkeypatch.setattr(agent_access, "registry_enabled", lambda: True)
    monkeypatch.setattr(agent_access, "_default_runtime_arn", lambda _: "arn:aws:rt/default")
    assert deployed_id_usable("deployed:arn:aws:rt/default")
    assert not deployed_id_usable("deployed:arn:aws:harness/mine")
    with pytest.raises(AgentNotApproved):
        _resolve_record("deployed:arn:aws:harness/mine", _Reg())
