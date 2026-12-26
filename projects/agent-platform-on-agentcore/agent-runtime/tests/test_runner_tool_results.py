import asyncio

from agents.base import SingleAgentRunner


def test_only_observed_tool_results_are_forwarded_and_native_order_is_preserved():
    start = {"event": {"contentBlockStart": {"start": {"toolUse": {"toolUseId": "one"}}}}}
    stop = {"event": {"messageStop": {"stopReason": "tool_use"}}}
    blocks = [{"toolResult": {"toolUseId": ident, "status": "error", "content": [
        {"text": "refused", "offloaded": "private locator"}, {"json": {"code": 5}},
        {"image": {"source": {"bytes": b"binary"}}},
    ]}} for ident in ["one", "unseen", "one"]]

    class StrandsAgent:
        async def stream_async(self, prompt):
            for event in [start, stop, {"message": {"role": "user", "content": blocks}}]:
                yield event

    async def collect():
        return [event async for event in SingleAgentRunner(StrandsAgent()).stream("test")]

    assert asyncio.run(collect()) == [start, stop, {"event": {"toolResult": {
        "toolUseId": "one", "status": "error", "result": [{"text": "refused"}, {"json": {"code": 5}}],
    }}}]
