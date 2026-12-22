"""Smoke test: one Ask question at a time per person, and the monthly budget
rechecked between rounds (security audit F12).

  .venv/bin/python smoke/chat_limits.py

Uses a fake AI service (no network, no cost) and a throwaway database.
"""

import asyncio
import os
import shutil
import sys
import tempfile
from pathlib import Path

tmp = tempfile.mkdtemp()
os.environ.update(FIN_DATA_DIR=tmp, ANTHROPIC_API_KEY="test-not-used", AI_CHAT_ROUTING="fixed")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import ai_provider  # noqa: E402
import chat  # noqa: E402
import chat_router  # noqa: E402

failures = []


def check(ok: bool, what: str) -> None:
    print(("PASS " if ok else "FAIL ") + what)
    if not ok:
        failures.append(what)


def response(stop_reason, content, input_tokens=100):
    return ai_provider.Reply(content=content, usage={"input_tokens": input_tokens, "output_tokens": 10},
                             stop_reason=stop_reason, model=chat_router.OPUS, id="msg_test")


TEXT = [{"type": "text", "text": "ok"}]
TOOL = [{"type": "tool_use", "id": "t1", "name": "get_recurring_charges", "input": {}}]


class FakeAdapter:
    """Stands in for the AI service: answers each turn with the next response, after `gate` opens."""

    def __init__(self, responses, gate=None):
        self.queue, self.gate = list(responses), gate

    async def stream_turn(self, **kw):
        if self.gate:
            await self.gate.wait()
        yield "done", self.queue.pop(0) if len(self.queue) > 1 else self.queue[0]


def fake_client(responses, gate=None):
    adapter = FakeAdapter(responses, gate)
    return lambda cfg=None: adapter


async def collect(gen):
    return [ev async for ev in gen]


async def main():
    user = {"sub": "u1", "email": "a@example.com", "name": "Alex"}
    gate = asyncio.Event()
    chat.ai_provider.adapter = fake_client([response("end_turn", TEXT)], gate)
    first = asyncio.create_task(collect(chat.answer(user, None, "first question")))
    await asyncio.sleep(0.2)  # the first question is now waiting on the AI
    try:  # without the lock this would wait on the AI too, so give up after 5 seconds
        second = await asyncio.wait_for(collect(chat.answer(user, None, "second question")), 5)
    except asyncio.TimeoutError:
        second = []
    check(any(e["type"] == "error" and "still being answered" in e["message"] for e in second),
          "a second question is refused while the first is being answered")
    other = {"sub": "u2", "email": "b@example.com", "name": "Blair"}
    chat.ai_provider.adapter = fake_client([response("end_turn", TEXT)])
    third = await collect(chat.answer(other, None, "someone else's question"))
    check(any(e["type"] == "done" for e in third), "another person can ask at the same time")
    gate.set()
    done = await first
    check(any(e["type"] == "done" for e in done), "the first question finishes")
    chat.ai_provider.adapter = fake_client([response("end_turn", TEXT)])
    again = await collect(chat.answer(user, None, "next question"))
    check(any(e["type"] == "done" for e in again), "after it finishes, the same person can ask again")

    # Budget: the first round costs more than the whole budget, so the loop stops before round two.
    chat_router.MONTHLY_BUDGET = 1.0
    chat.ai_provider.adapter = fake_client([response("tool_use", TOOL, input_tokens=1_000_000),
                                                         response("end_turn", TEXT)])
    over = await collect(chat.answer(other, None, "an expensive question"))
    check(any(e["type"] == "text" and "budget is used up" in e["text"] for e in over),
          "a long answer stops when the budget runs out between rounds")
    check("u2" not in chat._answering and "u1" not in chat._answering, "nobody is left marked as answering")


asyncio.run(main())
shutil.rmtree(tmp, ignore_errors=True)
print("\n" + ("All checks passed." if not failures else f"{len(failures)} check(s) failed."))
sys.exit(1 if failures else 0)
