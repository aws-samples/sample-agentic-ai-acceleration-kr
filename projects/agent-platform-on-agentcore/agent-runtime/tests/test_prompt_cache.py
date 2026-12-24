"""프롬프트 캐싱이 실제로 모델에 붙는지 — 그리고 붙으면 안 되는 곳엔 안 붙는지.

`cacheReadInputTokens`가 채워지려면 Converse 요청에 cachePoint가 있어야 하고,
Strands는 `cache_config`에서 그 마커를 만든다. 그런데 cachePoint는
캐싱을 지원하지 않는 모델에서는 no-op이 아니라 *검증 오류*라, Anthropic 모델에만
붙여야 한다. 이 두 성질이 깨지면 인사이트의 캐시 읽기가 조용히 0으로 돌아가거나(마커
누락) 다른 모델을 고른 순간 턴이 통째로 실패한다 — 둘 다 배포에서만 드러난다.
"""
import os
import sys
import warnings

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config import Config  # noqa: E402
from agents.base import build_bedrock_model  # noqa: E402


MESSAGES = [
    {"role": "user", "content": [{"text": "첫 질문"}]},
    {"role": "assistant", "content": [{"text": "첫 답변"}]},
    {"role": "user", "content": [{"text": "다음 질문"}]},
]
TOOLS = [{"name": "lookup", "description": "d", "inputSchema": {"json": {"type": "object"}}}]


def _cached_sections(config, model_id=None):
    """Which parts of the Converse request carry a cachePoint, read from the
    request Strands builds rather than from the settings handed to it."""
    with warnings.catch_warnings():
        # A deprecated cache setting is a failure here, not noise.
        warnings.simplefilter("error", UserWarning)
        model = build_bedrock_model(config, model_id, "us-east-1")
        request = model.format_request(
            [dict(m, content=list(m["content"])) for m in MESSAGES], TOOLS,
            [{"text": "system"}],
        )
    has = lambda blocks: any("cachePoint" in block for block in blocks)
    return {
        "system": has(request.get("system") or []),
        "tools": has((request.get("toolConfig") or {}).get("tools") or []),
        "messages": any(has(m["content"]) for m in request["messages"]),
    }


ALL = {"system": True, "tools": True, "messages": True}
NONE = {"system": False, "tools": False, "messages": False}


def test_caching_covers_the_conversation_as_well_as_the_static_prefix():
    # 툴 루프 한 번에 모델을 여러 번 부르고, 그때마다 앞선 대화 전체를 다시 보낸다.
    assert _cached_sections(Config()) == ALL


def test_no_cachepoint_on_unsupported_model():
    # 캐싱을 지원하지 않는 모델에 cachePoint를 붙이면 Converse가 요청을 거절한다.
    assert _cached_sections(Config(), "amazon.titan-text-premier-v1:0") == NONE


def test_flag_off_disables_caching():
    assert _cached_sections(Config(prompt_cache=False)) == NONE


def test_env_turns_caching_off(monkeypatch):
    monkeypatch.setenv("PROMPT_CACHE", "false")
    assert Config.from_env().prompt_cache is False
    monkeypatch.setenv("PROMPT_CACHE", "true")
    assert Config.from_env().prompt_cache is True


# Config() defaults to Sonnet 5.5, which takes adaptive thinking; the budgeted-form
# tests pin a Claude 4.x id so they keep exercising the budget arithmetic.
LEGACY_MODEL = "global.anthropic.claude-haiku-4-5-20251001-v1:0"


def _reasoning_fields(config, model_id=None):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        cfg = build_bedrock_model(config, model_id, "us-east-1").get_config()
    return cfg.get("additional_request_fields"), cfg.get("temperature")


def test_reasoning_off_by_default_builds_model_unchanged():
    """Budget 0 must not touch the request: no thinking field, no forced temp."""
    fields, temp = _reasoning_fields(Config(), "global.anthropic.claude-sonnet-5")
    assert fields is None
    assert temp is None


def test_reasoning_budget_enables_thinking_and_forces_temperature():
    fields, temp = _reasoning_fields(Config(reasoning_budget=2048), LEGACY_MODEL)
    assert fields == {"thinking": {"type": "enabled", "budget_tokens": 2048}}
    assert temp == 1.0


def test_claude_5_models_get_adaptive_thinking_instead_of_a_budget():
    """Sonnet 5 rejects thinking.type=enabled (ValidationException at ConverseStream);
    the same budget on a Claude 5 id must become the adaptive block."""
    for model_id in ("global.anthropic.claude-sonnet-5", "global.anthropic.claude-opus-5",
                     "us.anthropic.claude-haiku-5-20270101-v1:0"):
        fields, _ = _reasoning_fields(Config(reasoning_budget=2048), model_id)
        assert fields == {"thinking": {"type": "adaptive"}}, model_id
    # Earlier generations keep the budgeted form.
    fields, _ = _reasoning_fields(Config(reasoning_budget=2048), "global.anthropic.claude-opus-4-8")
    assert fields == {"thinking": {"type": "enabled", "budget_tokens": 2048}}
    fields, _ = _reasoning_fields(Config(reasoning_budget=2048), "global.anthropic.claude-haiku-4-5-20251001-v1:0")
    assert fields["thinking"]["type"] == "enabled"


def test_reasoning_budget_is_floored_to_the_anthropic_minimum():
    fields, _ = _reasoning_fields(Config(reasoning_budget=100), LEGACY_MODEL)
    assert fields["thinking"]["budget_tokens"] == 1024


def test_reasoning_budget_cannot_meet_or_exceed_max_tokens():
    """budget_tokens must stay below max_tokens; the builder makes room."""
    fields, _ = _reasoning_fields(Config(reasoning_budget=8192, max_tokens=8192), LEGACY_MODEL)
    assert fields["thinking"]["budget_tokens"] < 8192


def test_env_sets_reasoning_budget(monkeypatch):
    monkeypatch.setenv("REASONING_BUDGET", "3000")
    assert Config.from_env().reasoning_budget == 3000
    monkeypatch.delenv("REASONING_BUDGET", raising=False)
    assert Config.from_env().reasoning_budget == 0


# --- preserved thinking: a trimmed history must not fail the turn ---------------
#
# Claude Sonnet 5.5 / Opus 5.5 / Haiku 5.5 (and Fable/Mythos 5.1+) bind each
# thinking block to the conversation that produced it, and think by default. The
# runner keeps one Agent across a session's turns and Strands' sliding window
# drops the oldest messages past 40, so a long chat replays thinking blocks whose
# earlier context is gone. On an account where the check is enforced (created on
# or after 2026-08-31) that is a 400: `Invalid signature in thinking block. The
# block is bound to a different conversation`. Measured 2026-11-14 on Sonnet 5.5:
# the oldest turn removed is a 400 under "error" and a 200 under "drop_block".

DROP_BLOCK = {
    "thinking": {
        "type": "adaptive",
        "block_binding": {"prefix_mismatch_behavior": "drop_block"},
    },
    "anthropic_beta": ["thinking-binding-controls-2026-08-01"],
}

PRESERVED_THINKING_MODELS = (
    "global.anthropic.claude-sonnet-5-5",
    "global.anthropic.claude-opus-5-5",
    "us.anthropic.claude-haiku-5-5",
    "anthropic.claude-fable-5-2",
)


def test_preserved_thinking_models_drop_a_block_that_fails_the_check():
    """With no budget set too: these models think whether or not it is asked for."""
    for model_id in PRESERVED_THINKING_MODELS:
        fields, temp = _reasoning_fields(Config(), model_id)
        assert fields == DROP_BLOCK, model_id
        assert temp is None, model_id


def test_a_reasoning_budget_keeps_the_setting_and_still_forces_temperature():
    fields, temp = _reasoning_fields(Config(reasoning_budget=2048), "global.anthropic.claude-sonnet-5-5")
    assert fields == DROP_BLOCK
    assert temp == 1.0


def test_models_without_preserved_thinking_are_sent_nothing_extra():
    """`block_binding` is beta; older models have no use for it."""
    for model_id in ("global.anthropic.claude-sonnet-5", "global.anthropic.claude-opus-5",
                     LEGACY_MODEL, "amazon.nova-pro-v1:0"):
        fields, _ = _reasoning_fields(Config(), model_id)
        assert fields is None, model_id
