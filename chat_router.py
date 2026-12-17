"""Pick the cheapest model setup that will answer a chat question well, and
keep track of what the Ask tab costs.

The server's AI service (ai_provider.py) has a main model and, optionally, a
quicker, cheaper one (Claude: Opus 5.5 and Sonnet 5.5). Each question is
labeled by a quick call to the quick model (keyword rules when there is no
quick model, or the call fails):
  quick     one lookup or a simple fact              -> quick model, effort low
  standard  analysis across several lookups          -> quick model, effort medium
  deep      advice and decisions with money at stake -> main model, effort medium
(Effort only matters to Claude; other services ignore it.)

Within a conversation the model only ever moves up (quick -> main): switching
down would throw away the prompt cache and the earlier reasoning, which costs
more than it saves.

Environment:
  AI_CHAT_ROUTING         auto (default) or fixed (always AI_CHAT_MODEL, else the main model)
  AI_CHAT_MONTHLY_BUDGET  dollars per calendar month for each household's AI use (default 20; 0 = no cap):
                          the Ask tab, category suggestions and the monthly review. From 80% on, questions
                          stay on the quick model unless someone asks for deep analysis; at 100% AI pauses
                          until next month. Only applies when the service is priced (ai_provider.Config.priced).
"""

import datetime
import json
import os
import re

import ai_provider

SONNET, OPUS = ai_provider.SONNET, ai_provider.OPUS
TIERS = {  # tier -> (which model, effort, max_tokens)
    "quick": ("quick", "low", 16000),
    "standard": ("quick", "medium", 32000),
    "deep": ("main", "medium", 64000),
}
ROUTING = os.environ.get("AI_CHAT_ROUTING", "auto")
FIXED_MODEL = os.environ.get("AI_CHAT_MODEL", "")
FIXED_EFFORT = os.environ.get("AI_CHAT_EFFORT", "medium")
MONTHLY_BUDGET = float(os.environ.get("AI_CHAT_MONTHLY_BUDGET", "20"))
SOFT_CAP = 0.8


def models(cfg) -> dict:
    """{"main": model, "quick": model}; without a quick model both are the main one."""
    return {"main": cfg.model, "quick": cfg.quick_model or cfg.model}


ROUTER_PROMPT = """You route questions for a household finance assistant to the cheapest setup that will still answer well. The assistant has read-only tools over the household's bank, card and loan data.

Tiers:
- quick: one lookup or a simple fact. A balance, a total for one category, merchant or month, finding or explaining a single transaction, when something is due, what a term means, a short follow-up like "and in August?". Also greetings and thanks.
- standard: analysis that needs several lookups or comparisons but no recommendation with money at stake. Trends, why something went up, month-over-month comparisons, where the money went, reviewing subscriptions, explaining the forecast or a budget.
- deep: advice or a decision with real money at stake, or anything where a shallow answer could mislead. What should we do, prioritizing goals, debt payoff strategy, saving, investing or retirement planning, whether they can afford something, full check-ups ("how are we doing"), tradeoffs, money stress. When torn between standard and deep on a money decision, pick deep.

Judge the newest question in the context of the conversation so far. Reply with the tier and a few words of reason."""

ROUTER_SCHEMA = {
    "type": "object",
    "properties": {"tier": {"type": "string", "enum": list(TIERS)}, "reason": {"type": "string"}},
    "required": ["tier", "reason"],
    "additionalProperties": False,
}

DEEP_WORDS = re.compile(
    r"\b(should|advice|advise|recommend|plan|planning|afford|strategy|prioriti[sz]e|invest\w*|retire\w*|"
    r"pay ?off|payoff|refinanc\w*|how are we doing|check-?up|worth it|goal|emergency fund|debt free)\b", re.I)
QUICK_START = re.compile(r"^(how much|what('s| is| was| did)|when|which|show|list|find|did we|do we|thanks|thank you)\b", re.I)


def cost(model: str, usage: dict | None) -> float:
    """Dollar cost of one call from its usage, at the configured service's prices."""
    return ai_provider.cost(ai_provider.config(), model, usage)


def heuristic(question: str) -> tuple[str, str]:
    q = question.strip()
    if DEEP_WORDS.search(q):
        return "deep", "asks for advice or a decision (keyword rules)"
    if len(q) <= 80 and QUICK_START.search(q):
        return "quick", "short factual question (keyword rules)"
    return "standard", "analysis (keyword rules)"


def _context(history: list[dict]) -> str:
    """The last few questions and answers, trimmed, for routing follow-ups."""
    turns = []
    for m in history:
        if m["role"] == "user" and isinstance(m["content"], str):
            turns.append("User: " + m["content"].split("\n", 1)[-1][:300])
        elif m["role"] == "assistant":
            text = "".join(b.get("text", "") for b in m["content"] if b.get("type") == "text").strip()
            if text:
                turns.append("Assistant: " + text[:300])
    return "\n".join(turns[-4:])


async def classify(adapter, cfg, question: str, history: list[dict]) -> tuple[str, str, dict | None]:
    """(tier, reason, usage of the routing call or None if keyword rules decided)."""
    m = models(cfg)
    if m["quick"] == m["main"]:
        tier, reason = heuristic(question)  # one model: the tier only sets the effort, not worth a call
        return tier, reason, None
    context = _context(history)
    prompt = (f"Conversation so far:\n{context}\n\n" if context else "") + f"Newest question:\n{question}"
    try:
        r = await adapter.complete_json(model=m["quick"], system=ROUTER_PROMPT, user=prompt, schema=ROUTER_SCHEMA,
                                        max_tokens=300)
        out = json.loads(r.text)
        if out.get("tier") in TIERS:
            return out["tier"], str(out.get("reason", ""))[:120], r.usage or None
    except Exception as e:  # never let routing break the chat
        print(f"[chat] router failed, using keyword rules: {type(e).__name__}: {e}", flush=True)
    tier, reason = heuristic(question)
    return tier, reason, None


def spend_between(conn, start: str, end: str | None = None) -> dict:
    """AI spending from start (inclusive) to end (exclusive), as
    {"ask": Ask tab, "other": category suggestions and reviews}, in dollars."""
    rng, args = "created_at >= ?" + (" AND created_at < ?" if end else ""), (start, end) if end else (start,)
    ask = 0.0
    for r in conn.execute(f"SELECT model, usage, cost_usd FROM chat_messages WHERE {rng} "
                          "AND (cost_usd IS NOT NULL OR usage IS NOT NULL)", args):
        if r["cost_usd"] is not None:
            ask += r["cost_usd"]
        else:  # answers from before cost tracking were all Claude Opus
            p_in, p_out, p_write, p_read = ai_provider.CLAUDE_PRICES[OPUS]
            u = json.loads(r["usage"])
            ask += ((u.get("input_tokens") or 0) * p_in + (u.get("output_tokens") or 0) * p_out
                    + (u.get("cache_creation_input_tokens") or 0) * p_write
                    + (u.get("cache_read_input_tokens") or 0) * p_read) / 1e6
    # Other AI calls on the same key (category suggestions, the monthly review).
    other = conn.execute(f"SELECT COALESCE(SUM(cost_usd), 0) FROM ai_usage WHERE {rng}", args).fetchone()[0]
    return {"ask": round(ask, 4), "other": round(other, 4)}


def month_spend(conn) -> float:
    """AI spending so far this calendar month (UTC), in dollars."""
    s = spend_between(conn, datetime.date.today().replace(day=1).isoformat())
    return round(s["ask"] + s["other"], 4)


def spend_report(conn) -> dict:
    """This month's AI spending with its breakdown, plus last month's total."""
    today = datetime.date.today()
    start = today.replace(day=1)
    prev = (start - datetime.timedelta(days=1)).replace(day=1)
    days = ((start + datetime.timedelta(days=32)).replace(day=1) - start).days
    now, last = spend_between(conn, start.isoformat()), spend_between(conn, prev.isoformat(), start.isoformat())
    return {**budget_status(conn), "ask": round(now["ask"], 2), "other": round(now["other"], 2),
            "last_month": round(last["ask"] + last["other"], 2), "day": today.day, "days_in_month": days}


def budget_status(conn) -> dict:
    """This household's spending against its monthly budget, and the whole server's against AI_SERVER_MONTHLY_BUDGET
    (when set: a server shared by several households). "limit" says which one stops it: household, server or None."""
    import households
    spent = month_spend(conn)
    cap = MONTHLY_BUDGET
    total = households.note_ai_spend(os.environ.get("PLAID_ENV", "production"), spent)
    server_cap = households.server_ai_budget()
    cfg = ai_provider.config()
    priced = cfg.priced if cfg else True
    free = bool(cfg and ai_provider.SERVICES[cfg.service]["local"])
    if free or not priced:  # a local model costs nothing; without prices dollars can't be counted
        cap = server_cap = 0
    mine, everyone = bool(cap) and spent >= cap, bool(server_cap) and total >= server_cap
    return {"spent": round(spent, 2), "budget": cap, "priced": priced, "free": free,
            "soft_capped": (bool(cap) and spent >= cap * SOFT_CAP) or (bool(server_cap) and total >= server_cap * SOFT_CAP),
            "exhausted": mine or everyone, "limit": "household" if mine else "server" if everyone else None}


def budget_message(spend: dict) -> str:
    """Why AI is paused this month, in plain words."""
    if spend.get("limit") == "server":
        return "The AI budget for this whole server is used up this month. It resumes on the 1st."
    return f"This household's ${spend['budget']:,.2f} AI budget for the month is used up. It resumes on the 1st."


def plan(tier: str, conversation_model: str | None, deep_requested: bool, soft_capped: bool,
         cfg) -> tuple[str, str, str, int, str]:
    """(tier, model, effort, max_tokens, note) for this question."""
    note = ""
    m = models(cfg)
    if deep_requested:
        tier = "deep"
    elif soft_capped and tier == "deep" and m["quick"] != m["main"]:
        tier, note = "standard", "Kept on the quicker model: this month's AI budget is past 80%."
    which, effort, max_tokens = TIERS[tier]
    model = m[which]
    if conversation_model == m["main"]:
        model = m["main"]  # never switch a conversation down (cache and reasoning would be lost)
    return tier, model, effort, max_tokens, note
