import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from api.guardrails import check_pii, redact_pii


@pytest.mark.parametrize(("text", "emails", "redacted"), [
    ("문의 <ops+qa%kr@example.co.kr>.", ["ops+qa%kr@example.co.kr"], "문의 <[EMAIL_REDACTED]>."),
    ("invalid@host and @example.org", [], "invalid@host and @example.org"),
    ("문의: ops@api.example.co.kr.", ["ops@api.example.co.kr"], "문의: [EMAIL_REDACTED]."),
    ("a@.org", [], "a@.org"),
    ("a@example.org@other.net", ["a@example.org"], "[EMAIL_REDACTED]@other.net"),
    ("a@b.co1@c.net", ["a@b.co", "1@c.net"], "[EMAIL_REDACTED][EMAIL_REDACTED]"),
    ("a@b.co, c@d.co, e@f.co, g@h.co", ["a@b.co", "c@d.co", "e@f.co"],
     "[EMAIL_REDACTED], [EMAIL_REDACTED], [EMAIL_REDACTED], [EMAIL_REDACTED]"),
])
def test_email_detection_and_redaction(text, emails, redacted):
    assert [v.matched_text for v in check_pii(text) if v.rule_id == "pii.email"] == emails
    assert redact_pii(text) == redacted
