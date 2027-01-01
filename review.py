"""The monthly written review, by the server's AI service (ai_provider.py).

The app builds the household's summary itself (fin.advisor_pack), then sends one message to the main model: the
instructions in prompts/review.md, the summary as JSON and the previous review. The answer, in Markdown, is saved
as reviews/YYYY-MM-DD.md in the household's folder and appears on the Advisor tab after the dashboard is rebuilt.
The model gets no tools and no access to anything else: what it is sent is all it sees.

jobs.run_review runs this once a month for each household with AI on; `fin.py review` runs it now.
"""

import asyncio
import datetime
import json
import os
import re
from pathlib import Path

import ai_provider
import chat_router
import fin

ROOT = Path(__file__).resolve().parent
PROMPT = ROOT / "prompts" / "review.md"


def _message(pack: dict, previous: Path | None, today: str) -> str:
    parts = [f"Today is {today}. Write this household's review now.",
             "## The summary\n\n```json\n" + json.dumps(pack, separators=(",", ":"), default=str) + "\n```"]
    if previous:
        parts.append(f"## The previous review ({previous.stem})\n\n" + previous.read_text())
    else:
        parts.append("## The previous review\n\nNone: this is the first review, so leave out \"Since the last review\".")
    return "\n\n".join(parts)


def _clean(text: str) -> str:
    """The review's Markdown: without a code fence or chat around it, starting at its first heading."""
    text = text.strip()
    fence = re.fullmatch(r"```(?:markdown|md)?\s*\n(.*)\n```", text, re.S)
    if fence:
        text = fence.group(1).strip()
    start = text.find("# ")
    if start > 0 and text[start - 1] == "\n":
        text = text[start:]
    return text.strip() + "\n"


async def write_async(env: str | None = None, today: datetime.date | None = None) -> Path:
    """Write the review for the current household (db.use_household). Raises ai_provider.AIError with a plain
    message when it can't."""
    import chat  # makes sure the AI spending tables exist
    env = env or os.environ.get("PLAID_ENV", "production")
    cfg = ai_provider.config()
    if not cfg:
        raise ai_provider.AIError("AI isn't set up on this server.", "off")
    today_s = (today or datetime.date.today()).isoformat()
    conn = chat.connect()
    try:
        spend = chat_router.budget_status(conn)
        if spend["exhausted"]:
            raise ai_provider.AIError(chat_router.budget_message(spend), "budget")
        pack = fin.advisor_pack(conn, env)
        folder = fin.reviews_dir(env)
        folder.mkdir(parents=True, exist_ok=True)
        earlier = sorted(f for f in folder.glob("*.md") if f.stem < today_s)
        message = _message(pack, earlier[-1] if earlier else None, today_s)
        r = await ai_provider.adapter(cfg).complete_text(model=cfg.model, system=PROMPT.read_text(), user=message,
                                                         max_tokens=32000)
        usage = r.usage or None
        cost = ai_provider.cost(cfg, r.model or cfg.model, usage)
        with conn:
            conn.execute("INSERT INTO ai_usage (purpose, model, usage, cost_usd) VALUES (?, ?, ?, ?)",
                         ("monthly review", r.model or cfg.model, json.dumps(usage), cost))
        # A local model given more than its context length may drop the start of the message without saying so:
        # then it read only part of the summary, and the review would be built on that.
        read = (usage or {}).get("input_tokens") or 0
        if cfg.protocol == "openai" and read and read < (len(message) + len(PROMPT.read_text())) / 4 * 0.4:
            raise ai_provider.AIError(
                f"The model read only about {read:,} tokens of a much longer summary, so it would have written the "
                "review from part of it. Give the model a larger context length (Help explains how), or use "
                "another model.", "context")
        if r.stop_reason == "max_tokens":
            raise ai_provider.AIError("The review was cut off before the end. Try again, or use another model.")
        text = _clean(r.text)
        if len(text) < 200 or "#" not in text:
            raise ai_provider.AIError("The AI's answer wasn't a review (it was empty or too short). Try again, or "
                                      "use another model.")
        out = folder / f"{today_s}.md"
        out.write_text(text)
        print(f"[review] wrote {out.name} with {cfg.service} {r.model or cfg.model}: "
              f"in={read} out={(usage or {}).get('output_tokens', '?')} cost=${cost:.4f}", flush=True)
        return out
    finally:
        conn.close()


def write(env: str | None = None, today: datetime.date | None = None) -> Path:
    """write_async for callers outside an event loop (the scheduler's threads, the command line)."""
    path = asyncio.run(write_async(env, today))
    fin.build_dashboard(env or os.environ.get("PLAID_ENV", "production"))
    return path
