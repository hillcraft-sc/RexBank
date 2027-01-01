"""A stand-in AI service (OpenAI-style) for the app tests. It looks one thing up, then answers with how many questions
it was sent, so a follow-up that lost its conversation answers "Question 1" again. start() gives the server's settings."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class _Fake(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()

        def send(delta, finish=None, **extra):
            chunk = {"id": "s1", "object": "chat.completion.chunk", "model": body["model"],
                     "choices": [{"index": 0, "delta": delta, "finish_reason": finish}], **extra}
            self.wfile.write(b"data: " + json.dumps(chunk).encode() + b"\n\n")
        if body["messages"][-1]["role"] == "tool":
            send({"content": f"Question {sum(m['role'] == 'user' for m in body['messages'])} of this chat."})
            send({}, "stop")
        else:
            send({"content": "Let me check."})
            send({"tool_calls": [{"index": 0, "id": "call_1", "type": "function",
                                  "function": {"name": "get_recurring_charges", "arguments": "{}"}}]})
            send({}, "tool_calls")
        self.wfile.write(b"data: [DONE]\n\n")


def start() -> dict:
    fake = ThreadingHTTPServer(("127.0.0.1", 0), _Fake)
    threading.Thread(target=fake.serve_forever, daemon=True).start()
    return {"AI_SERVICE": "other", "AI_NAME": "TestAI", "AI_BASE_URL": f"http://127.0.0.1:{fake.server_address[1]}/v1",
            "AI_API_KEY": "test-key", "AI_MODEL": "fake", "AI_QUICK_MODEL": "fake"}
