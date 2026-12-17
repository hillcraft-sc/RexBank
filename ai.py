"""The app's AI parts, behind switches: the Ask tab, category suggestions and the monthly written review all use
the one AI service the server's admin set up (ai_provider.py: Claude, ChatGPT, Gemini, a local model or another).

AI is off until the admin sets a service up on the This server page (or in the environment). The admin can also
offer it to only some households (households.may_use), and each household's owner can switch it off (Settings,
AI; on by default once the server offers it). Everything else works without AI: the numbers, insights, money
score, Kakeibo, goals, the savings plan, the quarterly check-up and the reminders are plain arithmetic. status()
says which parts are ready and why not, in words the Settings page shows.
"""

import os

import ai_provider
import settings

WITHOUT_AI = ("Everything else works without AI: your accounts and spending, the month plan and its category limits, goals and the savings "
              "plan, net worth, the money score, the rule-based tips, the quarterly check-up and reminders.")
NOT_SET_UP = "Not set up: the person who runs this server turns AI on and chooses the service on the This server page."
NOT_OFFERED = "Not offered to this household: the person who runs this server decides who can use it."


def enabled(conn) -> bool:
    return settings.get(conn, "ai_enabled", True) is not False


def _allowed(service: str) -> bool:
    """Whether the server's admin lets this household use AI for `service` (households.py)."""
    import households
    return households.may_use(os.environ.get("PLAID_ENV", "production"), service)


def configured() -> bool:
    return ai_provider.config() is not None


def ask_ready(conn) -> bool:
    """The Ask tab and category suggestions."""
    return enabled(conn) and configured() and _allowed("ask")


def review_ready(conn) -> bool:
    """The monthly written review."""
    return enabled(conn) and configured() and _allowed("review")


def status(conn) -> dict:
    on = enabled(conn)
    cfg = ai_provider.config()

    def part(service: str) -> dict:
        if not cfg:
            return {"ready": False, "why": NOT_SET_UP}
        if not _allowed(service):
            return {"ready": False, "why": NOT_OFFERED}
        if not on:
            return {"ready": False, "why": "Off: AI is switched off for this household."}
        return {"ready": True, "why": "Ready."}
    return {"enabled": on, "configured": cfg is not None, "name": cfg.label if cfg else "AI",
            "local": bool(cfg and ai_provider.SERVICES[cfg.service]["local"]),
            "ask": part("ask"), "review": part("review"), "without": WITHOUT_AI}
