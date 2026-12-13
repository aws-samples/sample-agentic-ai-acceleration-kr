"""Does an answer that used the knowledge base say what the documents say?

After a turn that retrieved from a knowledge base, the server hands the answer,
the retrieved text and the question to a guardrail that holds only a contextual
grounding check. The result is advisory: the answer has streamed, so a low score
becomes a note under it, not a block.
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from services import grounding_service as gs  # noqa: E402
from services.grounding_service import GroundingService  # noqa: E402


def _response(score, threshold=0.7):
    hit = score < threshold
    return {
        "action": "GUARDRAIL_INTERVENED" if hit else "NONE",
        "assessments": [{"contextualGroundingPolicy": {"filters": [
            {"type": "GROUNDING", "threshold": threshold, "score": score,
             "action": "BLOCKED" if hit else "NONE", "detected": hit},
        ]}}],
    }


class Client:
    def __init__(self, response=None, fail=False):
        self.response, self.fail, self.calls = response, fail, []

    def apply_guardrail(self, **kwargs):
        self.calls.append(kwargs)
        if self.fail:
            raise RuntimeError("bedrock down")
        return self.response


def _svc(client, guardrail="gr-1"):
    return GroundingService(guardrail_id=guardrail, guardrail_version="1", client=client)


# ── which tool results are documents ───────────────────────────────────────
def test_a_knowledge_base_retrieve_is_recognised_whatever_the_target_is_called():
    assert gs.is_knowledge_tool("kb-hr-docs___Retrieve")
    assert gs.is_knowledge_tool("Retrieve")
    assert not gs.is_knowledge_tool("web___search")
    assert not gs.is_knowledge_tool("kb___RetrieveAndDelete")
    assert not gs.is_knowledge_tool(None)


def test_result_text_is_pulled_out_of_the_shapes_a_tool_result_takes():
    assert gs.result_text("plain") == "plain"
    assert gs.result_text([{"text": "a"}, {"json": {"k": "b"}}, {"image": "…"}]) == 'a\n{"k": "b"}'
    assert gs.result_text({"content": [{"text": "c"}]}) == "c"
    assert gs.result_text(None) == ""


# ── the check ──────────────────────────────────────────────────────────────
def test_unconfigured_checks_nothing():
    client = Client(_response(1))
    assert not _svc(client, guardrail="").configured
    assert _svc(client, guardrail="").check("q", ["doc"], "answer") is None
    assert client.calls == []


def test_no_documents_or_no_answer_means_nothing_to_compare():
    client = Client(_response(1))
    assert _svc(client).check("q", [], "answer") is None
    assert _svc(client).check("q", ["   "], "answer") is None
    assert _svc(client).check("q", ["doc"], "  ") is None
    assert client.calls == []


def test_a_grounded_answer_passes_with_its_score():
    client = Client(_response(0.93))
    note = _svc(client).check("일비는?", ["일비는 5만원"], "5만원입니다")
    assert note == {"method": "grounding", "verdict": "PASS", "score": 0.93, "threshold": 0.7}
    sent = client.calls[0]
    assert sent["guardrailIdentifier"] == "gr-1" and sent["guardrailVersion"] == "1" and sent["source"] == "OUTPUT"
    assert [(c["text"]["qualifiers"], c["text"]["text"]) for c in sent["content"]] == [
        (["grounding_source"], "일비는 5만원"), (["query"], "일비는?"), (["guard_content"], "5만원입니다"),
    ]


def test_an_answer_the_documents_do_not_support_is_a_warning():
    note = _svc(Client(_response(0.12))).check("q", ["doc"], "answer")
    assert note["verdict"] == "WARN" and note["score"] == 0.12


def test_a_failed_check_says_nothing_rather_than_passing_or_warning():
    assert _svc(Client(fail=True)).check("q", ["doc"], "answer") is None
    assert _svc(Client({"action": "NONE", "assessments": []})).check("q", ["doc"], "answer") is None


def test_text_over_the_service_limits_is_cut_and_the_note_says_so():
    client = Client(_response(1))
    note = _svc(client).check("q" * 2000, ["d" * 80_000, "e" * 80_000], "a" * 9000)
    sent = {c["text"]["qualifiers"][0]: c["text"]["text"] for c in client.calls[0]["content"]}
    assert len(sent["query"]) == 1000 and len(sent["guard_content"]) == 5000
    assert len(sent["grounding_source"]) == 100_000
    assert note["partial"] is True


def test_a_missing_question_still_checks_the_answer_against_the_documents():
    client = Client(_response(1))
    assert _svc(client).check("", ["doc"], "answer")["verdict"] == "PASS"
    assert [c["text"]["qualifiers"] for c in client.calls[0]["content"]] == [["grounding_source"], ["guard_content"]]


def test_a_long_question_alone_does_not_mark_the_verdict_partial():
    # The question only steers the check; the documents and the answer were read whole.
    client = Client(_response(0.95))
    note = _svc(client).check("질문 " * 600, ["출장 일비는 하루 5만원이다."], "하루 5만원입니다.")
    assert "partial" not in note


def test_the_client_it_builds_gives_up_quickly_and_does_not_retry(monkeypatch):
    import boto3

    seen = {}

    def fake_client(name, **kwargs):
        seen.update(kwargs, name=name)
        return Client(_response(0.95))

    monkeypatch.setattr(boto3, "client", fake_client)
    GroundingService(guardrail_id="gr-1", guardrail_version="1").check("q", ["src"], "ans")
    cfg = seen["config"]
    assert cfg.connect_timeout <= 3 and cfg.read_timeout <= 10
    assert cfg.retries["total_max_attempts"] == 1


def test_a_retrieve_result_is_reduced_to_the_passages_it_carries():
    # What the connector really returns (bst, 2026-10): a JSON string whose
    # passages sit beside scores, locations and metadata. Only the passages are
    # the document; the rest is noise the check would read as text to match.
    raw = json.dumps({"retrievalResults": [
        {"content": {"text": "휴가 규정\n1. 연차는 15일이다."}, "location": {"s3Location": {"uri": "s3://b/k"}}, "score": 0.61},
        {"content": {"text": "2. 반차는 4시간 단위로 쓴다."}, "metadata": {"x-amz-bedrock-kb-chunk-id": "c1"}},
    ]}, ensure_ascii=False)
    assert gs.source_text(raw) == "휴가 규정\n1. 연차는 15일이다.\n\n2. 반차는 4시간 단위로 쓴다."
    assert gs.source_text([{"text": raw}]) == "휴가 규정\n1. 연차는 15일이다.\n\n2. 반차는 4시간 단위로 쓴다."


def test_a_result_in_any_other_shape_is_kept_as_it_came():
    assert gs.source_text("그냥 본문") == "그냥 본문"
    assert gs.source_text('{"retrievalResults": "?"}') == '{"retrievalResults": "?"}'
    assert gs.source_text('{"other": 1}') == '{"other": 1}'
