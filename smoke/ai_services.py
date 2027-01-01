"""Any AI service, off until the admin sets it up: the Server admin page's AI box, the OpenAI-compatible connection
(ChatGPT, Gemini, Ollama, LM Studio, others) and Claude's, the Ask tab, category suggestions and the monthly review
through them, and the spending count.

  FIN_DATA_DIR=$(mktemp -d) .venv/bin/python smoke/ai_services.py

A fake OpenAI-compatible service runs on this machine (no network, no cost); Claude's SDK is stubbed.
"""

import asyncio
import base64
import json
import os
import re
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
tmp = tempfile.mkdtemp()
os.environ.update(FIN_DATA_DIR=tmp, PUBLIC_URL="https://finances.example", SESSION_SECRET="test-secret",
                  OIDC_ISSUER="https://auth.example/", OIDC_CLIENT_ID="x", OIDC_CLIENT_SECRET="x",
                  ENABLE_SCHEDULER="0", FIN_SECRETS="env", PLAID_ENV="production")
for k in ("ANTHROPIC_API_KEY", "AI_SERVICE", "AI_API_KEY", "AI_BASE_URL", "AI_MODEL", "AI_QUICK_MODEL",
          "AI_PRICE_INPUT", "AI_PRICE_OUTPUT", "AI_NAME", "AUTH_MODE", "ADMIN_EMAILS", "TOKEN_ENCRYPTION_KEY",
          "AI_CHAT_ROUTING", "NTFY_URL", "NTFY_TOPIC"):
    os.environ.pop(k, None)
sys.path.insert(0, str(ROOT))
import autokeys  # noqa: E402
autokeys.ensure()
import itsdangerous  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

import ai_provider  # noqa: E402
import chat  # noqa: E402
import chat_router  # noqa: E402
import db  # noqa: E402
import households  # noqa: E402
import jobs  # noqa: E402
import server  # noqa: E402
import settings  # noqa: E402
import websessions  # noqa: E402

ENV = "production"
KEY = "sk-good-key-for-tests-1234"
failures = []


def check(ok, what):
    print(("PASS " if ok else "FAIL ") + what)
    if not ok:
        failures.append(what)


# --- a fake OpenAI-compatible service ----------------------------------------------------------------------------
SEEN = []                      # every chat request's body
MODE = {"json_format": True,   # accepts response_format (else 400, like some local servers)
        "review_tokens": None}  # prompt_tokens to report for a review (None: about the real size)
REVIEW = "# Financial review: November 2026\n\n## Bottom line\n" + "You're doing fine. " * 40 + "\n"


class Fake(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, code, body):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _authed(self):
        if self.headers.get("Authorization") != f"Bearer {KEY}":
            self._json(401, {"error": {"message": "Incorrect API key provided", "type": "invalid_request_error"}})
            return False
        return True

    def do_GET(self):
        if self.path.startswith("/redirect"):
            self.send_response(302)
            self.send_header("Location", "https://elsewhere.example/v1/models")
            self.end_headers()
            return
        if self._authed() and self.path == "/v1/models":
            self._json(200, {"object": "list", "data": [{"id": "fake-big", "object": "model"},
                                                        {"id": "fake-small", "object": "model"}]})

    def do_POST(self):
        if self.path.startswith("/redirect"):
            self.send_response(307)
            self.send_header("Location", "https://elsewhere.example/v1/chat/completions")
            self.end_headers()
            return
        if not self._authed():
            return
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        SEEN.append(body)
        system = body["messages"][0]["content"] if body["messages"][0]["role"] == "system" else ""
        if "response_format" in body and not MODE["json_format"]:
            return self._json(400, {"error": {"message": "response_format is not supported"}})
        if not body.get("stream"):
            if "connection test" in system:
                text = "OK"
            elif "Monthly financial review" in system:
                text = "```markdown\n" + REVIEW + "```"
            elif "route questions" in system:
                text = json.dumps({"tier": "quick", "reason": "a lookup"})
            else:  # category suggestions; without response_format, wrapped in prose like a small model would
                real = body["messages"][1]["content"].split("Categories: ", 1)[1].split(", ", 1)[0]
                items = [{"merchant": "Bistro", "category": real, "confident": True},
                         {"merchant": "Nowhere", "category": "Not a category", "confident": True}]
                text = json.dumps({"items": items})
                if "response_format" not in body:
                    text = "Here you go:\n```json\n" + text + "\n```"
            size = sum(len(m.get("content") or "") for m in body["messages"])
            tokens = MODE["review_tokens"] if "Monthly financial review" in system and MODE["review_tokens"] else size // 4
            return self._json(200, {"id": "c1", "object": "chat.completion", "model": body["model"], "choices": [
                {"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": tokens, "completion_tokens": 50, "total_tokens": tokens + 50}})
        # Streaming (the Ask tab): first a tool call, then, once the tool's result is in, an answer.
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        had_result = any(m["role"] == "tool" for m in body["messages"])
        base = {"id": "s1", "object": "chat.completion.chunk", "model": body["model"]}

        def send(choices, usage=None):
            self.wfile.write(b"data: " + json.dumps({**base, "choices": choices, **({"usage": usage} if usage else {})}).encode() + b"\n\n")
        if had_result:
            for part in ("Here is ", "the answer."):
                send([{"index": 0, "delta": {"content": part}, "finish_reason": None}])
            send([{"index": 0, "delta": {}, "finish_reason": "stop"}])
        else:
            send([{"index": 0, "delta": {"tool_calls": [{"index": 0, "id": "call_1", "type": "function",
                                                       "function": {"name": "get_recurring_charges", "arguments": ""}}]},
                   "finish_reason": None}])
            for part in ("{", "}"):
                send([{"index": 0, "delta": {"tool_calls": [{"index": 0, "function": {"arguments": part}}]},
                       "finish_reason": None}])
            send([{"index": 0, "delta": {}, "finish_reason": "tool_calls"}])
        send([], {"prompt_tokens": 1000, "completion_tokens": 100, "total_tokens": 1100})
        self.wfile.write(b"data: [DONE]\n\n")


fake = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
threading.Thread(target=fake.serve_forever, daemon=True).start()
URL = f"http://127.0.0.1:{fake.server_address[1]}/v1"

# --- people ------------------------------------------------------------------------------------------------------
sconn = db.server(ENV)
H1 = households.ids(ENV)[0]
ADMIN = {"sub": "alex", "email": "alex@example.com", "name": "Alex"}
OTHER = {"sub": "blair", "email": "blair@example.com", "name": "Blair"}
for u in (ADMIN, OTHER):
    households.ensure_user(sconn, u["sub"], u["email"], u["name"])
    households.add_member(sconn, u["sub"], H1, "owner")
households.set_admin(sconn, "alex", True)
conn = db.connect(ENV)
settings.put(conn, setup_done=True)


def client_for(user):
    sid = websessions.create(ENV, user, "test", "127.0.0.1", household_id=H1)
    c = TestClient(server.app, base_url="https://finances.example")
    c.cookies.set("rexbank_session", itsdangerous.TimestampSigner("test-secret").sign(
        base64.b64encode(json.dumps({"sid": sid}).encode())).decode())
    return c, {"X-CSRF": websessions.get(ENV, sid)["csrf"], "Origin": "https://finances.example"}


alex, AH = client_for(ADMIN)
blair, BH = client_for(OTHER)
session = lambda c: json.loads(re.search(r"const SESSION = (\{.*?\});", c.get("/settings").text).group(1))  # noqa: E731
GOOD = {"service": "other", "name": "TestAI", "base_url": URL, "api_key": KEY, "model": "fake-big", "quick_model": "fake-small"}

# --- off by default ----------------------------------------------------------------------------------------------
v = alex.get("/api/admin").json()
check(v["ai"]["current"] is None and v["ai"]["editable"], "a new install: AI is off, and the admin can set it up")
st = alex.get("/api/setup").json()["ai"]
check(not st["configured"] and not st["ask"]["ready"] and "Server admin page" in st["ask"]["why"],
      "Settings says AI isn't set up and who turns it on")
check(session(alex)["chat"] is False and session(alex)["ai_name"] == "AI", "pages are told the Ask tab is off")
check(alex.post("/api/chat", json={"message": "hi"}, headers=AH).status_code == 503, "the Ask tab refuses questions")

# --- the admin sets it up ----------------------------------------------------------------------------------------
r = blair.post("/api/admin/ai", json=GOOD, headers=BH)
check(r.status_code == 403 and not SEEN, "someone who isn't an admin can't set it up")
r = alex.post("/api/admin/ai", json={**GOOD, "base_url": "http://8.8.8.8/v1"}, headers=AH)
check(r.status_code == 400 and "https" in r.json()["error"], "plain http to an internet address is refused")
for url, ok in (("http://localhost:11434/v1", True), ("http://10.1.2.5:1234/v1", True),
                ("http://host.docker.internal:11434/v1", True), ("http://ollama:11434/v1", True),
                ("http://nas.local/v1", True), ("http://100.101.102.103:11434/v1", True), ("https://api.example.com/v1", True), ("http://example.com/v1", False),
                ("https://user:pw@api.example.com/v1", False), ("ftp://example.com", False)):
    check((ai_provider.address_problem(url) is None) == ok, f"address {url}: {'allowed' if ok else 'refused'}")
r = alex.post("/api/admin/ai/models", json={"service": "other", "base_url": URL, "api_key": KEY}, headers=AH)
check(r.status_code == 200 and r.json()["models"] == ["fake-big", "fake-small"], "the admin can list the service's models")
r = alex.post("/api/admin/ai", json={**GOOD, "api_key": "sk-wrong-key-000000"}, headers=AH)
check(r.status_code == 400 and "didn't accept the key" in r.json()["error"] and ai_provider.config() is None,
      "a key the service refuses is not saved, and the admin is told so")
r = alex.post("/api/admin/ai", json={**GOOD, "base_url": URL.replace("/v1", "/redirect/v1")}, headers=AH)
check(r.status_code == 400 and "somewhere else" in r.json()["error"], "an address that redirects is refused (no data follows a redirect)")
r = alex.post("/api/admin/ai", json=GOOD, headers=AH)
check(r.status_code == 200 and r.json()["ai"]["current"]["label"] == "TestAI", "a working service is tried, then saved")
check(any("connection test" in b["messages"][0]["content"] and b["model"] == "fake-small" for b in SEEN),
      "both models were tried before saving")
raw = sconn.execute("SELECT value FROM server_settings WHERE key = 'ai:production'").fetchone()[0]
check(KEY not in raw, "the key is kept encrypted in the server database")
pages = [alex.get("/api/admin").text, alex.get("/settings").text, alex.get("/").text, alex.get("/api/me").text,
         alex.get("/api/setup").text, alex.get("/admin").text]
check(all(KEY not in p for p in pages) and alex.get("/api/admin").json()["ai"]["current"]["key_end"] == "1234",
      "the key never comes back to a page: only its last four characters")
check(session(alex)["chat"] is True and session(alex)["ai_name"] == "TestAI", "pages now offer the Ask tab, by the service's name")
check(alex.get("/api/me").json()["server"]["ai_name"] == "TestAI", "the apps get the name too")
events = [e["kind"] for e in alex.get("/api/admin").json()["events"]]
check("ai_settings_changed" in events, "the change is in the admin log")
r = alex.post("/api/admin/ai", json={**GOOD, "api_key": ""}, headers=AH)
check(r.status_code == 200 and ai_provider.config().api_key == KEY, "saving again with the key left empty keeps the saved key")

# --- the Ask tab through it --------------------------------------------------------------------------------------
SEEN.clear()
r = alex.post("/api/chat", json={"message": "What are my recurring charges?"}, headers=AH)
evs = [json.loads(line[6:]) for line in r.text.splitlines() if line.startswith("data: ")]
text = "".join(e["text"] for e in evs if e["type"] == "text")
check(any(e["type"] == "tool" for e in evs) and text == "Here is the answer." and evs[-1]["type"] == "done",
      "a question runs a lookup through the service, then streams the answer")
streamed = [b for b in SEEN if b.get("stream")]
check(len(streamed) == 2 and streamed[0]["tools"][0]["type"] == "function"
      and any(m["role"] == "tool" and m["tool_call_id"] == "call_1" for m in streamed[1]["messages"]),
      "tools and their results are sent in OpenAI's format")
check(any(b.get("response_format") and "route questions" in b["messages"][0]["content"] and b["model"] == "fake-small" for b in SEEN)
      and streamed[0]["model"] == "fake-small", "the quick model picks the setup and answers a lookup")
cid = next(e["id"] for e in evs if e["type"] == "conversation")
cconn = chat.connect()
stored = [json.loads(r[0]) for r in cconn.execute("SELECT content FROM chat_messages WHERE conversation_id = ? AND role = 'assistant'", (cid,))]
check(stored[0][0]["type"] == "tool_use" and stored[0][0]["input"] == {} and stored[1][0]["text"] == "Here is the answer.",
      "the conversation is stored in the one format every service reads")

# An older conversation answered by Claude (with its thinking) carries on with this service.
old = "c" * 32
with cconn:
    cconn.execute("INSERT INTO chat_conversations (id, user_sub, user_email, title, model, effort) VALUES (?, 'alex', 'alex@example.com', 'old', ?, 'medium')",
                  (old, chat_router.OPUS))
    for role, content in (("user", "[Alex · 2026-11-01]\nHow much on groceries?"),
                          ("assistant", [{"type": "thinking", "thinking": "secret reasoning", "signature": "sig"},
                                         {"type": "tool_use", "id": "toolu_1", "name": "get_recurring_charges", "input": {}}]),
                          ("user", [{"type": "tool_result", "tool_use_id": "toolu_1", "content": "[]"}]),
                          ("assistant", [{"type": "text", "text": "About $400."}])):
        cconn.execute("INSERT INTO chat_messages (conversation_id, role, content) VALUES (?, ?, ?)", (old, role, json.dumps(content)))
SEEN.clear()
r = alex.post("/api/chat", json={"message": "And in October?", "conversation_id": old}, headers=AH)
first = next(b for b in SEEN if b.get("stream"))
sent = json.dumps(first["messages"])
check('"done"' in r.text and "secret reasoning" not in sent and "toolu_1" in sent
      and [m["role"] for m in first["messages"][:5]] == ["system", "user", "assistant", "tool", "assistant"],
      "a conversation Claude answered carries on with another service (its thinking left out)")

# --- category suggestions ----------------------------------------------------------------------------------------
r = alex.post("/api/tidy/ai", json={"merchants": ["Bistro", "Nowhere"]}, headers=AH)
sug = r.json().get("suggestions", {})
check(r.status_code == 200 and list(sug) == ["Bistro"], "suggestions come back, and a made-up category is dropped")
MODE["json_format"] = False
r = alex.post("/api/tidy/ai", json={"merchants": ["Bistro"]}, headers=AH)
check(r.status_code == 200 and "Bistro" in r.json().get("suggestions", {}),
      "a service without strict JSON still works (asked by instruction, read out of its answer)")
MODE["json_format"] = True

# --- the monthly review ------------------------------------------------------------------------------------------
sent_alerts = []
jobs.notify.send = lambda title, msg, **k: sent_alerts.append((title, msg))
SEEN.clear()
with db.use_household(H1):
    ok = jobs.run_review()
reviews = list((db.household_dir(ENV, H1) / "reviews").glob("*.md"))
body = next((b for b in SEEN if "Monthly financial review" in b["messages"][0]["content"]), None)
check(ok and len(reviews) == 1 and reviews[0].read_text().strip() == REVIEW.strip(), "the review is written by the service and saved (code fence removed)")
check(body and body["model"] == "fake-big" and '"monthly"' in body["messages"][1]["content"] and "tools" not in body,
      "it goes to the main model, with the household's summary and no tools")
check(sent_alerts and "ready" in sent_alerts[-1][0], "the household is told it's ready")
used = cconn.execute("SELECT model FROM ai_usage WHERE purpose = 'monthly review'").fetchall()
check(len(used) == 1, "its use is counted")

def by_hand():
    """Press the button, then wait for the result as the page does."""
    r = alex.post("/api/review/run", json={}, headers=AH)
    for _ in range(200):
        s = alex.get("/api/status").json()
        if s["review_result"] and not s["running"]:
            break
        time.sleep(0.05)
    return r, s


sent_alerts.clear()
reviews[0].unlink()
r, s = by_hand()
check(r.json() == {"started": True} and s["review_result"]["ok"] and reviews[0].exists() and not sent_alerts,
      "a review can be written by hand, with no phone alert")
MODE["review_tokens"] = 300
r, s = by_hand()
check(not s["review_result"]["ok"] and "context length" in s["review_result"]["why"] and not sent_alerts,
      "one that fails by hand tells the page why")
jobs._lock.acquire()
r = alex.post("/api/review/run", json={}, headers=AH)
jobs._lock.release()
check(r.json()["started"] is False, "it doesn't start while another job runs")
reviews[0].unlink()
with db.use_household(H1):
    ok = jobs.run_review()
check(not ok and "context length" in sent_alerts[-1][1] and not reviews[0].exists(),
      "a model that read only part of the summary (too small a context) doesn't write a review, and says why")
MODE["review_tokens"] = None

# --- spending ----------------------------------------------------------------------------------------------------
spend = chat_router.budget_status(cconn)
check(spend["priced"] is False and spend["spent"] == 0, "a service without prices counts no dollars")
with cconn:
    cconn.execute("INSERT INTO ai_usage (purpose, model, usage, cost_usd) VALUES ('test', 'x', '{}', 25)")
check(not chat_router.budget_status(cconn)["exhausted"], "…so the monthly dollar limit doesn't stop it")
r = alex.post("/api/admin/ai", json={**GOOD, "price_input": "1", "price_output": "2"}, headers=AH)
spend = chat_router.budget_status(cconn)
check(r.status_code == 200 and spend["priced"] and spend["exhausted"], "with prices entered, the limit applies")
check(abs(ai_provider.cost(ai_provider.config(), "fake-big", {"input_tokens": 1_000_000, "output_tokens": 500_000}) - 2.0) < 1e-9,
      "and calls are priced at the admin's prices")
with cconn:
    cconn.execute("DELETE FROM ai_usage WHERE purpose = 'test'")

# --- Claude's own connection -------------------------------------------------------------------------------------
os.environ["ANTHROPIC_API_KEY"] = "test-claude-key-not-real"
ai_provider._cache.clear()
cfg = ai_provider.config()
check(cfg.service == "claude" and cfg.source == "env" and cfg.model == chat_router.OPUS and cfg.quick_model == chat_router.SONNET,
      "an install from before (a Claude key in .env) keeps working, with Opus and Sonnet")
r = alex.post("/api/admin/ai", json=GOOD, headers=AH)
check(r.status_code == 400 and ".env" in r.json()["error"], "settings in .env win, and the page says where to change them")
check(alex.get("/api/admin").json()["ai"]["current"]["source"] == "env", "the page shows it as set in .env")


class FakeStream:
    def __init__(self, final):
        self.final = final

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    def __aiter__(self):
        self.events = iter([SimpleNamespace(type="content_block_delta", delta=SimpleNamespace(type="text_delta", text="Hi"))])
        return self

    async def __anext__(self):
        try:
            return next(self.events)
        except StopIteration:
            raise StopAsyncIteration from None

    async def get_final_message(self):
        return self.final


block = SimpleNamespace(type="text", text="Hi", to_dict=lambda: {"type": "text", "text": "Hi"})
usage = {"input_tokens": 1_000_000, "output_tokens": 0}
final = SimpleNamespace(content=[block], usage=SimpleNamespace(to_dict=lambda: usage), stop_reason="end_turn",
                        model=chat_router.SONNET, id="msg_1")
claude_calls = []
adapter = ai_provider.adapter(cfg)
adapter.client = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(
    stream=lambda **kw: claude_calls.append(kw) or FakeStream(final))))


async def run_claude():
    return [x async for x in adapter.stream_turn(model=chat_router.SONNET, system="s", tools=chat.TOOL_DEFS[:1],
                                                 messages=[{"role": "user", "content": "q"}], effort="low")]
out = asyncio.run(run_claude())
check(out[0] == ("text", "Hi") and out[-1][1].text == "Hi" and claude_calls[0]["tools"][0]["eager_input_streaming"]
      and claude_calls[0]["cache_control"] == {"type": "ephemeral"}, "Claude's connection keeps its own extras (streamed tool input, caching)")
check(abs(ai_provider.cost(cfg, chat_router.SONNET, usage) - 2.0) < 1e-9, "and is priced at Claude's prices")
del os.environ["ANTHROPIC_API_KEY"]
ai_provider._cache.clear()

# --- turning it off ----------------------------------------------------------------------------------------------
r = alex.post("/api/admin/ai", json={"remove": True}, headers=AH)
check(r.status_code == 200 and ai_provider.config() is None and session(alex)["chat"] is False,
      "the admin can turn AI off for the whole server")
check(alex.get("/api/chat/conversations").status_code == 200, "past conversations are kept")

cconn.close()
conn.close()
fake.shutdown()
print("\nAll checks passed." if not failures else f"\n{len(failures)} check(s) failed.")
sys.exit(1 if failures else 0)
