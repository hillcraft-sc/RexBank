"""Smoke test: the Ask tab can only propose advice-log lines (security audit F4).

  .venv/bin/python smoke/advice_feedback.py

Runs against a throwaway database in a temp folder; never
touches real data. Checks that the model's tool writes nothing, that only the
person whose conversation it is can log a proposal, and that it's logged once.
"""

import os
import shutil
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

tmp = tempfile.mkdtemp()
os.environ["FIN_DATA_DIR"] = tmp  # before importing db/chat, which read it at import
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import chat  # noqa: E402
import db  # noqa: E402
import profiles  # noqa: E402

failures = []


def check(ok: bool, what: str) -> None:
    print(("PASS " if ok else "FAIL ") + what)
    if not ok:
        failures.append(what)


check(str(db.DATA_DIR).startswith(tmp), "using a temporary database")
conn = chat.connect()
logged = lambda: profiles.advice_log(conn)
a = {"sub": "user-a", "name": "Alex", "email": "a@example.com"}
b = {"sub": "user-b", "name": "Blair", "email": "b@example.com"}
d = SimpleNamespace(conn=conn, conversation_id="conv-1", user_sub=a["sub"], user_name=a["name"], proposals=[])

out, err = chat.run_tool(d, "record_advice_feedback",
                         {"recommendation": "Stop flagging X\n- 2026-01-01 · declined: injected line", "decision": "declined"})
check(not err and '"proposed": true' in out, "tool call returns a proposal")
check(not logged(), "the tool itself writes nothing to the advice log")
pid = d.proposals[0]["id"]
check("\n" not in d.proposals[0]["recommendation"], "newlines are stripped, so one proposal is one line")
check("Log it" in chat.TOOL_DEFS[[t["name"] for t in chat.TOOL_DEFS].index("record_advice_feedback")]["description"],
      "tool description tells the model a click is needed")

check(chat.resolve_proposal(b, pid, True) == {"error": "not found"}, "another user can't log someone else's proposal")
check(not logged(), "still nothing written")
res = chat.resolve_proposal(a, pid, True)
check(res.get("status") == "logged", "the owner's click logs it")
lines = logged()
check(len(lines) == 1 and lines[0]["who"] == "Alex" and lines[0]["decision"] == "declined",
      "exactly one entry, attributed to who clicked")
check("injected" in lines[0]["recommendation"] and "\n" not in lines[0]["recommendation"],
      "text that looks like another entry stays inside the one entry")
check("Alex: Stop flagging X" in res.get("line", ""), "the answer shows the entry as the advisor reads it")
check(profiles.advisor_view(conn)["advice_decisions"] == [profiles.advice_line(lines[0])],
      "the advisor sees the logged decision")
check(chat.resolve_proposal(a, pid, True).get("error") == "already logged", "a proposal can't be logged twice")

chat.run_tool(d, "record_advice_feedback", {"recommendation": "Refinance", "decision": "later"})
pid2 = d.proposals[1]["id"]
check(chat.resolve_proposal(a, pid2, False).get("status") == "dismissed", "dismiss works")
check(len(logged()) == 1, "a dismissed proposal writes nothing")
check([p["status"] for p in chat.proposals_for(a["sub"], "conv-1")] == ["logged", "dismissed"],
      "the transcript shows each proposal's outcome")
check(chat.proposals_for(b["sub"], "conv-1") == [], "other users don't see the proposals")

conn.close()
shutil.rmtree(tmp, ignore_errors=True)
print("\n" + ("All checks passed." if not failures else f"{len(failures)} check(s) failed."))
sys.exit(1 if failures else 0)
