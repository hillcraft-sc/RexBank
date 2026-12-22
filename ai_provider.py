"""The one AI connection the app uses: the Ask tab, category suggestions and the monthly review all go through it.

AI is off until the server's admin sets it up (Server admin page), or the environment does:
  AI_SERVICE        claude | chatgpt | gemini | ollama | lmstudio | other
  AI_API_KEY        the service's key (not needed for local models); for claude, ANTHROPIC_API_KEY works too
  AI_BASE_URL       the service's address (filled in for every service but "other")
  AI_MODEL          the model that answers (for claude, Opus 5.5 unless set)
  AI_QUICK_MODEL    optional: a cheaper model for simple questions (for claude, Sonnet 5.5 unless set)
  AI_PRICE_INPUT, AI_PRICE_OUTPUT   optional: dollars per million tokens, for the spending count and budgets
  AI_NAME           optional: what the pages call it ("other" services)
A bare ANTHROPIC_API_KEY (no AI_SERVICE) means Claude, so installs from before this file keep working. The
environment wins over what the admin saved, as with Plaid's keys.

Two protocols cover every service: Claude's own (the anthropic package) and OpenAI's Chat Completions, which
ChatGPT, Gemini, Ollama, LM Studio and most others speak (the openai package with a base address).
Conversations are stored in Claude's message format (content blocks); OpenAIAdapter converts both ways, so a
conversation carries on if the admin switches services.
"""

import ipaddress
import json
import os
import re
import time
from dataclasses import dataclass, field
from urllib.parse import urlparse

SONNET, OPUS = "claude-sonnet-5-5", "claude-opus-5-5"

# Each service: its label, protocol, address, default models and whether it needs a key. Model lists for the
# others come from the service itself (list_models), so no model name here goes stale.
SERVICES = {
    "claude": {"label": "Claude", "protocol": "anthropic", "base_url": "", "model": OPUS, "quick_model": SONNET,
               "key": True, "where": "console.anthropic.com, API keys", "local": False},
    "chatgpt": {"label": "ChatGPT", "protocol": "openai", "base_url": "https://api.openai.com/v1", "model": "",
                "quick_model": "", "key": True, "where": "platform.openai.com, API keys", "local": False},
    "gemini": {"label": "Gemini", "protocol": "openai",
               "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/", "model": "", "quick_model": "",
               "key": True, "where": "aistudio.google.com, Get API key", "local": False},
    "ollama": {"label": "Ollama", "protocol": "openai", "base_url": "http://host.docker.internal:11434/v1",
               "model": "", "quick_model": "", "key": False, "where": "", "local": True},
    "lmstudio": {"label": "LM Studio", "protocol": "openai", "base_url": "http://host.docker.internal:1234/v1",
                 "model": "", "quick_model": "", "key": False, "where": "", "local": True},
    "other": {"label": "Other", "protocol": "openai", "base_url": "", "model": "", "quick_model": "",
              "key": False, "where": "", "local": False},
}

# Claude's prices, dollars per million tokens: input, output, cache write (5-minute), cache read.
# From platform.claude.com/docs/en/about-claude/pricing; update if prices change.
CLAUDE_PRICES = {
    OPUS: (4.00, 20.00, 5.00, 0.20),
    SONNET: (2.00, 10.00, 2.50, 0.20),
}
CLAUDE_LABELS = {SONNET: "Sonnet 5.5", OPUS: "Opus 5.5"}
TIMEOUT = 900  # seconds: a local model writing the review can take minutes


class AIError(Exception):
    """A problem talking to the AI service, with a message fit to show people. kind: auth, model, busy, context,
    unreachable, refused or error."""

    def __init__(self, message: str, kind: str = "error"):
        super().__init__(message)
        self.kind = kind


@dataclass
class Config:
    service: str
    api_key: str = ""
    base_url: str = ""
    model: str = ""
    quick_model: str = ""
    price_input: float | None = None
    price_output: float | None = None
    name: str = ""
    source: str = "saved"  # env or saved

    @property
    def protocol(self) -> str:
        return SERVICES[self.service]["protocol"]

    @property
    def label(self) -> str:
        """What the pages call it: "Claude", "ChatGPT", "Gemini", "your local AI" or the name the admin gave."""
        if self.name:
            return self.name
        if SERVICES[self.service]["local"]:
            return "your local AI"
        return "AI" if self.service == "other" else SERVICES[self.service]["label"]

    @property
    def priced(self) -> bool:
        """Whether the app can put a dollar figure on what it uses (Claude's own prices, the admin's prices, or a
        local model, which is free)."""
        return (self.service == "claude" or SERVICES[self.service]["local"]
                or (self.price_input is not None and self.price_output is not None))

    def public(self) -> dict:
        """What a page may see: never the key, only its last four characters."""
        return {"service": self.service, "label": self.label, "base_url": self.base_url, "model": self.model,
                "quick_model": self.quick_model, "price_input": self.price_input, "price_output": self.price_output,
                "name": self.name, "source": self.source, "priced": self.priced,
                "key_end": self.api_key[-4:] if len(self.api_key) >= 12 else ("set" if self.api_key else "")}


@dataclass
class Reply:
    """One answer from the model, in Claude's message format."""
    content: list = field(default_factory=list)   # [{"type": "text"|"tool_use"|"thinking"..., ...}]
    usage: dict = field(default_factory=dict)     # input_tokens, output_tokens (+ Claude's cache counts)
    stop_reason: str = "end_turn"                 # end_turn | tool_use | max_tokens | refusal
    model: str = ""
    id: str = ""

    @property
    def text(self) -> str:
        return "".join(b.get("text", "") for b in self.content if b.get("type") == "text")

    @property
    def tool_uses(self) -> list:
        return [b for b in self.content if b.get("type") == "tool_use"]


# --- configuration ----------------------------------------------------------------------------------------------

_SETTING = "ai:{env}"
_cache: dict = {}


def _env() -> str:
    return os.environ.get("PLAID_ENV", "production")


def _float(v):
    try:
        return None if v in (None, "") else float(v)
    except (TypeError, ValueError):
        return None


def env_config() -> Config | None:
    service = (os.environ.get("AI_SERVICE") or "").strip().lower()
    if not service and os.environ.get("ANTHROPIC_API_KEY"):
        service = "claude"
    if service not in SERVICES:
        if service:
            print(f"[ai] AI_SERVICE={service!r} isn't one of {', '.join(SERVICES)}; AI is off", flush=True)
        return None
    preset = SERVICES[service]
    key = os.environ.get("AI_API_KEY") or (os.environ.get("ANTHROPIC_API_KEY", "") if service == "claude" else "")
    cfg = Config(service=service, api_key=key, base_url=os.environ.get("AI_BASE_URL") or preset["base_url"],
                 model=os.environ.get("AI_MODEL") or preset["model"],
                 quick_model=os.environ.get("AI_QUICK_MODEL") or preset["quick_model"],
                 price_input=_float(os.environ.get("AI_PRICE_INPUT")), price_output=_float(os.environ.get("AI_PRICE_OUTPUT")),
                 name=os.environ.get("AI_NAME", "").strip()[:40], source="env")
    problem = incomplete(cfg)
    if problem:
        print(f"[ai] the AI settings in the environment are incomplete ({problem}); AI is off", flush=True)
        return None
    return cfg


def incomplete(cfg: Config) -> str | None:
    """What a configuration still lacks, in words, or None."""
    if SERVICES[cfg.service]["key"] and not cfg.api_key:
        return "the key"
    if cfg.protocol == "openai" and not cfg.base_url:
        return "the address"
    if not cfg.model:
        return "the model"
    return address_problem(cfg.base_url) if cfg.base_url else None


def saved_config(sconn=None) -> Config | None:
    import secretstore
    data = secretstore.saved_secret(_SETTING.format(env=_env()), sconn)
    if not data or data.get("service") not in SERVICES:
        return None
    return Config(service=data["service"], api_key=data.get("api_key", ""), base_url=data.get("base_url", ""),
                  model=data.get("model", ""), quick_model=data.get("quick_model", ""),
                  price_input=_float(data.get("price_input")), price_output=_float(data.get("price_output")),
                  name=data.get("name", ""), source="saved")


def config() -> Config | None:
    """The server's AI service, or None when AI isn't set up. Read at most every few seconds."""
    hit = _cache.get("cfg")
    if hit and hit[0] > time.monotonic():
        return hit[1]
    cfg = env_config() or saved_config()
    _cache["cfg"] = (time.monotonic() + 5, cfg)
    return cfg


def save(cfg: Config, sconn) -> None:
    import secretstore
    data = {k: getattr(cfg, k) for k in ("service", "api_key", "base_url", "model", "quick_model",
                                          "price_input", "price_output", "name")}
    secretstore.save_secret(_SETTING.format(env=_env()), data, sconn)
    _cache.clear()


def forget(sconn) -> None:
    import secretstore
    secretstore.forget_secret(_SETTING.format(env=_env()), sconn)
    _cache.clear()


def label() -> str:
    cfg = config()
    return cfg.label if cfg else "AI"


# --- addresses -------------------------------------------------------------------------------------------------

_LOCAL_SUFFIXES = (".local", ".lan", ".internal", ".home.arpa", ".localhost")


def address_problem(url: str) -> str | None:
    """Why an address can't be used, or None. https anywhere; plain http only on this machine or the local
    network (a model on your own computer), never across the internet, where the household's data would travel
    unencrypted."""
    try:
        u = urlparse(url.strip())
    except ValueError:
        return "That isn't a web address."
    if u.scheme not in ("http", "https") or not u.hostname:
        return "The address must start with https:// (or http:// for a model on your own network)."
    if u.username or u.password or u.query or u.fragment:
        return "Leave names, passwords and anything after ? or # out of the address."
    if u.scheme == "https":
        return None
    host = u.hostname.lower()
    try:
        ip = ipaddress.ip_address(host)
        # 100.64.0.0/10 is the shared range private networks such as Tailscale use
        if ip.is_loopback or ip.is_private or ip.is_link_local or ip in ipaddress.ip_network("100.64.0.0/10"):
            return None
    except ValueError:
        if host == "localhost" or "." not in host or host.endswith(_LOCAL_SUFFIXES):
            return None
    return "Use https:// for a service on the internet: http:// is only for a model on your own network."


# --- the adapters ----------------------------------------------------------------------------------------------

def adapter(cfg: Config | None = None):
    cfg = cfg or config()
    if not cfg:
        raise AIError("AI isn't set up on this server.", "off")
    return AnthropicAdapter(cfg) if cfg.protocol == "anthropic" else OpenAIAdapter(cfg)


def cost(cfg: Config | None, model: str, usage: dict | None) -> float:
    """Dollar cost of one call from its usage. Unpriced services count as 0 (their tokens are still kept)."""
    if not usage or not cfg:
        return 0.0
    tokens = lambda k: usage.get(k) or 0  # noqa: E731
    if cfg.service == "claude":
        p_in, p_out, p_write, p_read = CLAUDE_PRICES.get(model, CLAUDE_PRICES[OPUS])
        return (tokens("input_tokens") * p_in + tokens("output_tokens") * p_out
                + tokens("cache_creation_input_tokens") * p_write + tokens("cache_read_input_tokens") * p_read) / 1e6
    if cfg.price_input is None or cfg.price_output is None:
        return 0.0
    return (tokens("input_tokens") * cfg.price_input + tokens("output_tokens") * cfg.price_output) / 1e6


def model_label(model: str | None) -> str:
    return CLAUDE_LABELS.get(model or "", model or "")


def _json_from(text: str):
    """The JSON object in a model's answer, also when it wrapped it in a code fence or a sentence."""
    text = text.strip()
    try:
        return json.loads(text)
    except ValueError:
        pass
    m = re.search(r"\{.*\}", text, re.S)
    if m:
        return json.loads(m.group(0))
    raise ValueError("no JSON in the answer")


class AnthropicAdapter:
    """Claude's own API, with its extras: effort, adaptive thinking, prompt caching and server-side fallback."""
    BETAS = ["server-side-fallback-2026-07-01", "mid-conversation-output-config-2026-07-01",
             "thinking-binding-controls-2026-08-01"]
    # Thinking blocks are tied to the system prompt and tools they were made with. After a deploy changes either,
    # an older conversation's blocks no longer match; drop them instead of failing the request.
    THINKING = {"type": "adaptive", "block_binding": {"prefix_mismatch_behavior": "drop_block"}}

    def __init__(self, cfg: Config):
        import anthropic
        self.cfg, self.sdk = cfg, anthropic
        kw = {"api_key": cfg.api_key or None, "timeout": TIMEOUT}
        if cfg.base_url:
            kw["base_url"] = cfg.base_url
        self.client = anthropic.AsyncAnthropic(**kw)

    def _error(self, e) -> AIError:
        a = self.sdk
        if isinstance(e, a.AuthenticationError):
            return AIError("Claude didn't accept the key. The server's admin can check it on the Server admin page.", "auth")
        if isinstance(e, (a.PermissionDeniedError, a.NotFoundError)):
            return AIError("The key doesn't have access to this model.", "model")
        if isinstance(e, a.RateLimitError):
            return AIError("Claude is busy or the key's spend limit was reached. Try again shortly.", "busy")
        if isinstance(e, a.APIStatusError):
            print(f"[ai] Claude error {e.status_code} request_id={e.response.headers.get('request-id')}: {e.message}", flush=True)
            if e.status_code == 400 and "too long" in str(e.message).lower():
                return AIError("That's more than the model can read at once.", "context")
            return AIError("Claude returned an error. Please try again.")
        if isinstance(e, a.APIConnectionError):
            return AIError("Couldn't reach Claude. Check the server's internet connection.", "unreachable")
        return AIError(f"{type(e).__name__}: {e}")

    async def stream_turn(self, *, model, system, tools, messages, max_tokens=64000, effort="medium",
                          top_effort=None):
        """Yields ("text", str) and ("tool", name) while the model answers, then ("done", Reply)."""
        try:
            async with self.client.beta.messages.stream(
                model=model, max_tokens=max_tokens, system=system,
                tools=[{**t, "eager_input_streaming": True} for t in tools], messages=messages,
                thinking=self.THINKING, output_config={"effort": top_effort or effort},
                cache_control={"type": "ephemeral"}, betas=self.BETAS, fallbacks="default",
            ) as stream:
                async for event in stream:
                    if event.type == "content_block_delta" and event.delta.type == "text_delta":
                        yield "text", event.delta.text
                    elif event.type == "content_block_start" and event.content_block.type == "tool_use":
                        yield "tool", event.content_block.name
                r = await stream.get_final_message()
        except ValueError:
            raise  # tool input JSON the SDK couldn't parse: the caller re-asks
        except Exception as e:
            raise self._error(e) from e
        yield "done", Reply(content=[b.to_dict() for b in r.content], usage=r.usage.to_dict() if r.usage else {},
                            stop_reason=r.stop_reason or "end_turn", model=r.model, id=r.id)

    async def complete_json(self, *, model, system, user, schema, max_tokens=16000) -> Reply:
        try:
            r = await self.client.beta.messages.create(
                model=model, max_tokens=max_tokens, system=system, messages=[{"role": "user", "content": user}],
                thinking={"type": "between_tools"},
                output_config={"effort": "low", "format": {"type": "json_schema", "schema": schema}})
        except Exception as e:
            raise self._error(e) from e
        return Reply(content=[b.to_dict() for b in r.content], usage=r.usage.to_dict() if r.usage else {},
                     stop_reason=r.stop_reason or "end_turn", model=r.model, id=r.id)

    async def complete_text(self, *, model, system, user, max_tokens=32000) -> Reply:
        try:
            async with self.client.beta.messages.stream(
                model=model, max_tokens=max_tokens, system=system, messages=[{"role": "user", "content": user}],
                thinking={"type": "adaptive"}, output_config={"effort": "medium"},
            ) as stream:
                r = await stream.get_final_message()
        except Exception as e:
            raise self._error(e) from e
        return Reply(content=[b.to_dict() for b in r.content], usage=r.usage.to_dict() if r.usage else {},
                     stop_reason=r.stop_reason or "end_turn", model=r.model, id=r.id)

    async def list_models(self) -> list[str]:
        try:
            page = await self.client.models.list(limit=100)
            return [m.id for m in page.data]
        except Exception as e:
            raise self._error(e) from e


class OpenAIAdapter:
    """OpenAI's Chat Completions protocol: ChatGPT, Gemini, Ollama, LM Studio and most other services."""

    def __init__(self, cfg: Config):
        import openai
        self.cfg, self.sdk = cfg, openai
        self.client = openai.AsyncOpenAI(
            api_key=cfg.api_key or "not-needed", base_url=cfg.base_url, timeout=TIMEOUT, max_retries=2,
            # never follow a redirect: the address the admin typed is the only place the data goes
            http_client=openai.DefaultAsyncHttpxClient(follow_redirects=False, timeout=TIMEOUT))

    @property
    def name(self) -> str:
        return self.cfg.label[0].upper() + self.cfg.label[1:]

    def _error(self, e) -> AIError:
        o, who = self.sdk, self.name
        if isinstance(e, o.AuthenticationError):
            return AIError(f"{who} didn't accept the key. The server's admin can check it on the Server admin page.", "auth")
        if isinstance(e, (o.PermissionDeniedError, o.NotFoundError)):
            return AIError(f"{who} doesn't offer that model to this key, or the address is wrong.", "model")
        if isinstance(e, o.RateLimitError):
            return AIError(f"{who} is busy or the key's limit was reached. Try again shortly.", "busy")
        if isinstance(e, o.APIStatusError):
            text = str(getattr(e, "message", "")).lower()
            print(f"[ai] {self.cfg.service} error {e.status_code}: {getattr(e, 'message', '')}", flush=True)
            if "context" in text and ("length" in text or "window" in text or "exceed" in text) or "too long" in text:
                return AIError("That's more than the model can read at once. With a local model, give it a "
                               "larger context length (see Help).", "context")
            if 300 <= e.status_code < 400:
                return AIError(f"{who}'s address sends the app somewhere else. Check the address.", "unreachable")
            return AIError(f"{who} returned an error. Please try again.")
        if isinstance(e, o.APITimeoutError):
            return AIError(f"{who} took too long to answer.", "unreachable")
        if isinstance(e, o.APIConnectionError):
            return AIError(f"Couldn't reach {who} at its address. Check that it's running and that the server "
                           "can reach it.", "unreachable")
        return AIError(f"{type(e).__name__}: {e}")

    @staticmethod
    def to_messages(system: str | None, messages: list[dict]) -> list[dict]:
        """Claude-format history to Chat Completions messages."""
        out = [{"role": "system", "content": system}] if system else []
        for m in messages:
            role, content = m["role"], m["content"]
            if role == "system":
                continue  # Claude-only effort changes
            if isinstance(content, str):
                out.append({"role": role, "content": content})
                continue
            if role == "assistant":
                text = "".join(b.get("text", "") for b in content if b.get("type") == "text")
                calls = [{"id": b["id"], "type": "function",
                          "function": {"name": b["name"], "arguments": json.dumps(b.get("input") or {})}}
                         for b in content if b.get("type") == "tool_use"]
                msg = {"role": "assistant", "content": text or None}
                if calls:
                    msg["tool_calls"] = calls
                elif not text:
                    msg["content"] = ""
                out.append(msg)
                continue
            texts = []
            for b in content:
                if b.get("type") == "tool_result":
                    c = b.get("content")
                    if isinstance(c, list):
                        c = "".join(x.get("text", "") for x in c if isinstance(x, dict))
                    out.append({"role": "tool", "tool_call_id": b["tool_use_id"], "content": c or ""})
                elif b.get("type") == "text":
                    texts.append(b.get("text", ""))
            if texts:
                out.append({"role": "user", "content": "".join(texts)})
        return out

    @staticmethod
    def to_tools(tools: list[dict]) -> list[dict]:
        return [{"type": "function", "function": {"name": t["name"], "description": t["description"],
                                                  "parameters": t["input_schema"]}} for t in tools]

    @staticmethod
    def _usage(u) -> dict:
        if not u:
            return {}
        out = {"input_tokens": getattr(u, "prompt_tokens", 0) or 0, "output_tokens": getattr(u, "completion_tokens", 0) or 0}
        cached = getattr(getattr(u, "prompt_tokens_details", None), "cached_tokens", None)
        if cached:
            out["cached_input_tokens"] = cached
        return out

    STOP = {"stop": "end_turn", "tool_calls": "tool_use", "function_call": "tool_use", "length": "max_tokens",
            "content_filter": "refusal"}

    async def _create(self, **kw):
        """create(), retrying once without stream_options for servers that don't know it."""
        try:
            return await self.client.chat.completions.create(**kw)
        except self.sdk.BadRequestError as e:
            if "stream_options" in kw and "stream_options" in str(e):
                kw.pop("stream_options")
                return await self.client.chat.completions.create(**kw)
            raise

    async def stream_turn(self, *, model, system, tools, messages, max_tokens=None, effort=None, top_effort=None):
        text, calls, usage, finish, rid, rmodel = [], {}, {}, None, "", model
        try:
            stream = await self._create(model=model, messages=self.to_messages(system, messages),
                                        tools=self.to_tools(tools), stream=True, stream_options={"include_usage": True})
            async for chunk in stream:
                rid, rmodel = chunk.id or rid, chunk.model or rmodel
                if chunk.usage:
                    usage = self._usage(chunk.usage)
                for choice in chunk.choices or []:
                    d = choice.delta
                    if d and d.content:
                        text.append(d.content)
                        yield "text", d.content
                    for tc in (d.tool_calls or []) if d else []:
                        slot = calls.setdefault(tc.index if tc.index is not None else len(calls),
                                                {"id": "", "name": "", "args": []})
                        if tc.id:
                            slot["id"] = tc.id
                        if tc.function and tc.function.name:
                            if not slot["name"]:
                                yield "tool", tc.function.name
                            slot["name"] += tc.function.name
                        if tc.function and tc.function.arguments:
                            slot["args"].append(tc.function.arguments)
                    finish = choice.finish_reason or finish
        except Exception as e:
            raise self._error(e) from e
        content = [{"type": "text", "text": "".join(text)}] if text else []
        for i, c in sorted(calls.items()):
            raw = "".join(c["args"]).strip()
            try:
                args = json.loads(raw) if raw else {}
            except ValueError:
                raise ValueError("unreadable tool input") from None
            content.append({"type": "tool_use", "id": c["id"] or f"call_{rid or 'x'}_{i}", "name": c["name"],
                            "input": args})
        stop = "tool_use" if calls else self.STOP.get(finish or "stop", "end_turn")
        yield "done", Reply(content=content, usage=usage, stop_reason=stop, model=rmodel, id=rid)

    async def _complete(self, **kw) -> Reply:
        r = await self.client.chat.completions.create(**kw)
        choice = r.choices[0] if r.choices else None
        text = (choice.message.content or "") if choice else ""
        return Reply(content=[{"type": "text", "text": text}], usage=self._usage(r.usage),
                     stop_reason=self.STOP.get((choice.finish_reason if choice else None) or "stop", "end_turn"),
                     model=r.model or kw["model"], id=r.id or "")

    async def complete_json(self, *, model, system, user, schema, max_tokens=None) -> Reply:
        """JSON matching `schema`: asked for strictly where the service supports it, else by instruction."""
        msgs = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        fmt = {"type": "json_schema", "json_schema": {"name": "answer", "schema": schema, "strict": True}}
        try:
            try:
                r = await self._complete(model=model, messages=msgs, response_format=fmt)
            except self.sdk.BadRequestError:
                msgs[0]["content"] = (system + "\n\nReply with one JSON object only, no other text, matching this "
                                      "JSON schema:\n" + json.dumps(schema))
                r = await self._complete(model=model, messages=msgs)
        except Exception as e:
            raise self._error(e) from e
        r.content = [{"type": "text", "text": json.dumps(_json_from(r.text))}]  # raises ValueError if none
        return r

    async def complete_text(self, *, model, system, user, max_tokens=None) -> Reply:
        try:
            return await self._complete(model=model, messages=[{"role": "system", "content": system},
                                                               {"role": "user", "content": user}])
        except Exception as e:
            raise self._error(e) from e

    async def list_models(self) -> list[str]:
        try:
            page = await self.client.models.list()
            return sorted({m.id for m in page.data})
        except Exception as e:
            raise self._error(e) from e


async def check(cfg: Config) -> str | None:
    """Try the configuration with a one-word question to its model. None when it works, else a plain message."""
    problem = incomplete(cfg)
    if problem:
        return f"Enter {problem}." if not problem.endswith(".") else problem
    model = cfg.model
    try:
        a = adapter(cfg)
        for model in dict.fromkeys(m for m in (cfg.model, cfg.quick_model) if m):
            r = await a.complete_text(model=model, system="You are a connection test.",
                                      user="Reply with the single word OK.", max_tokens=200)
            if not r.text.strip():
                return f"{model} answered with nothing. Pick another model."
    except AIError as e:
        return f"{e} (model {model})" if e.kind == "model" else str(e)
    except Exception as e:
        return f"That didn't work: {type(e).__name__}."
    return None
