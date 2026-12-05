"""LLM agent loop.

The important property of this module is that it *iterates*. A single request
runs the model, executes whatever tools it asked for, feeds the results back,
and runs the model again — up to MAX_ITERATIONS times — until the model stops
asking for tools. That is what makes "open YouTube, search for lofi, and turn
the volume down" a single instruction instead of three.

Emitted events (each yielded as a JSON string):

    {"type": "token",       "data": str}
    {"type": "tool_start",  "name": str, "args": dict}
    {"type": "tool_result", "name": str, "status": str, "message": str}
    {"type": "confirm",     "id": str, "prompt": str, "name": str}
    {"type": "error",       "data": str}
"""
import asyncio
import json
import logging
import re
from typing import Any, AsyncGenerator, Dict, List, Optional

from openai import (
    APIConnectionError,
    APITimeoutError,
    AsyncOpenAI,
    AuthenticationError,
    BadRequestError,
    RateLimitError,
)

from config import settings
from services import confirm, personality
from services.tools import TOOLS_SCHEMA, handle_tool_call, needs_confirmation

logger = logging.getLogger(__name__)

# How many model->tools->model round trips one user turn may take. High enough
# for real multi-step tasks, low enough that a confused model can't spin.
MAX_ITERATIONS = 8

# Attached to every tool result: how to turn it into a spoken reply.
REPLY_STYLE = (
    "Spoken reply, in character: short and conversational, only what matters. "
    "No lists, numbering, markdown or links, and no offer of more help. "
    "If this result doesn't actually state what the user asked, say you couldn't "
    "confirm it; never fill the gap with a guess."
)


# --------------------------------------------------------------------------
# Rate-limit parsing
# --------------------------------------------------------------------------
# Groq reports which bucket was exhausted and when it frees up only inside the
# error *message*, not in a structured field. The distinction matters a lot:
# a per-minute cap is worth sleeping through, a per-day cap means the assistant
# is done until tomorrow and the user needs to hear that plainly.
_DAILY_RE = re.compile(r"per day|\bTPD\b|\bRPD\b", re.IGNORECASE)
_RETRY_RE = re.compile(r"try again in\s+(?:(\d+)m)?([\d.]+)s", re.IGNORECASE)
_USAGE_RE = re.compile(r"Limit (\d+), Used (\d+)", re.IGNORECASE)


def _is_daily_limit(e: Exception) -> bool:
    return bool(_DAILY_RE.search(str(e)))


def _retry_after_seconds(e: Exception, default: float = 8.0) -> float:
    match = _RETRY_RE.search(str(e))
    if not match:
        return default
    minutes = float(match.group(1) or 0)
    seconds = float(match.group(2) or 0)
    # Capped: holding an SSE stream open longer than this is worse for the user
    # than reporting the failure and letting them retry.
    return min(minutes * 60 + seconds + 0.5, 25.0)


_TOOL_TEXT = re.compile(r"^\s*([A-Za-z_ ]{3,30}):\s*[\"“]")


def _looks_like_fake_tool_call(reply: str) -> bool:
    """'Lookatscreen: "..."' -- a tool name written out instead of called."""
    m = _TOOL_TEXT.match(reply)
    if not m:
        return False
    from services.tools.registry import all_tools

    said = re.sub(r"[^a-z]", "", m.group(1).lower())
    return any(said == re.sub(r"[^a-z]", "", name.lower()) for name in all_tools())


# A question about what is on screen right now. The screen changes between
# turns, so these always get a fresh screenshot: left to itself, the model
# answers "summarise this" from its description of a screen that's gone.
_SCREEN = re.compile(
    r"\bscreen\b|\bwhat am i (?:looking at|watching|seeing|reading)\b"
    r"|\b(?:summari[sz]e|read|explain|translate|describe)\s+(?:this|that|it|what)\b"
    r"|\b(?:this|that)\s+(?:page|error|video|stream|game|tab|window|website|site|article|"
    r"message|email|post|guy|person|streamer|picture|image|photo|chart|code)\b",
    re.I,
)


_ACTION_FIRST = re.compile(r"^\W*(?:hey\s+tars\W*)?(?:play|open|close|search|find|send|email|"
                           r"remind|set|turn|switch|minimi[sz]e|maximi[sz]e)\b", re.I)


def _wants_screen(text: str) -> bool:
    return bool(_SCREEN.search(text or "")) and not _ACTION_FIRST.match(text or "")


_REMEMBER = [
    re.compile(r"^(?:hey\s+tars[,.]?\s*)?(?:please\s+)?remember(?:\s+that)?[,:]?\s+(?!to\b)(.{3,}?)[.!]?$", re.I),
    re.compile(r"^(?:hey\s+tars[,.]?\s*)?(.{3,}?)[,.]?\s+remember\s+that[.!]?$", re.I),
]


def _explicit_fact(text: str) -> Optional[str]:
    """The fact in 'remember that X' / 'X, remember that', else None."""
    for rx in _REMEMBER:
        m = rx.match((text or "").strip())
        if m:
            return m.group(1).strip()
    return None


class LLMEngine:
    _instance: Optional["LLMEngine"] = None

    # Per-session rolling history. Only user and final assistant turns are kept:
    # intermediate tool traffic is scoped to the request that produced it, so a
    # trimmed window can never leave an orphaned tool message referencing an
    # assistant turn that has already rolled off (which providers reject).
    _session_history: Dict[str, List[Dict[str, Any]]] = {}

    def __init__(self, provider: Optional[str] = None):
        active_provider = provider or settings.LLM_PROVIDER

        if active_provider == "groq":
            if not settings.GROQ_API_KEY:
                raise RuntimeError(
                    "LLM_PROVIDER=groq but GROQ_API_KEY is unset. "
                    "Copy Backend/.env.example to Backend/.env and set it."
                )
            self.client = AsyncOpenAI(
                base_url=settings.GROQ_BASE_URL, api_key=settings.GROQ_API_KEY
            )
        elif active_provider == "ollama":
            self.client = AsyncOpenAI(
                base_url=settings.OLLAMA_BASE_URL + "/v1",
                api_key="ollama",  # required by the SDK, ignored by Ollama
            )
        elif active_provider == "gemini":
            self.client = AsyncOpenAI(
                base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
                api_key=settings.GEMINI_API_KEY,
            )
        else:  # openai
            self.client = AsyncOpenAI(api_key=settings.OPENAI_API_KEY)

        self.provider = active_provider
        self.model = settings.LLM_MODEL
        self.temperature = settings.TEMPERATURE
        self.max_history_turns = 12
        # Local reasoning models (qwen3, deepseek-r1) think before answering by
        # default: tens of seconds of silence for a voice assistant, and the
        # thinking can use up MAX_TOKENS so the reply arrives empty. Ollama
        # turns thinking off with reasoning_effort="none".
        self.extra_args: Dict[str, Any] = (
            {"reasoning_effort": "none"} if active_provider == "ollama" else {}
        )

    @classmethod
    def _get_instance(cls, provider: Optional[str] = None) -> "LLMEngine":
        if cls._instance is None or (provider and provider != cls._instance.provider):
            cls._instance = cls(provider)
        return cls._instance

    # ------------------------------------------------------------------
    # History
    # ------------------------------------------------------------------
    def _trim(self, history: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Keep the system prompt plus the most recent N turns."""
        if len(history) <= self.max_history_turns:
            return history
        return [history[0]] + history[-(self.max_history_turns - 1):]

    def _build_messages(self, session_id: str, user_message: str) -> List[Dict[str, Any]]:
        history = self._session_history.setdefault(
            session_id, [{"role": "system", "content": ""}]
        )
        # Rebuild the system prompt every turn: the personality dials can change
        # mid-conversation via set_personality, and a stale system message would
        # keep the old settings until restart.
        history[0] = {"role": "system", "content": personality.build_system_prompt()}
        history.append({"role": "user", "content": user_message})
        history = self._trim(history)
        self._session_history[session_id] = history
        # Return a copy: the agent loop appends tool traffic to its working list,
        # and that must not leak into persisted history. The example turns go
        # right after the system prompt and are never stored.
        return [history[0], *personality.example_messages(), *history[1:]]

    def _remember(self, session_id: str, reply: str) -> None:
        reply = reply.strip()
        if not reply:
            return
        history = self._session_history.setdefault(session_id, [])
        # A small model copies its own earlier lines. Two kinds must not stay
        # in the history or they snowball: a tool call written out as text
        # ('Notify: "..."') instead of made, and a line it already said.
        if _looks_like_fake_tool_call(reply):
            logger.warning("Model wrote a tool call as text, not kept: %r", reply[:120])
            return
        if any(m.get("role") == "assistant" and m.get("content") == reply for m in history):
            return
        history.append({"role": "assistant", "content": reply})

    @classmethod
    def reset_session(cls, session_id: str) -> None:
        cls._session_history.pop(session_id, None)

    # ------------------------------------------------------------------
    # One streamed model call
    # ------------------------------------------------------------------
    async def _create_stream(self, messages: List[Dict[str, Any]], use_tools: bool = True):
        """Open a streamed completion, retrying once through a rate limit.

        Groq's free tier allows 12k tokens/minute, and one agent turn re-sends
        the tool schema on every iteration — so brushing the limit mid-task is
        routine rather than exceptional. The window is per-minute and the reset
        is usually seconds away, so a single wait recovers the turn instead of
        failing it in the user's face.
        """
        # Without tools on offer the model has to answer in words: used to
        # make it stop searching and reply (see stream_response).
        tool_args = {"tools": TOOLS_SCHEMA, "tool_choice": "auto"} if use_tools else {}
        for attempt in range(2):
            try:
                return await self.client.chat.completions.create(
                    model=self.model,
                    messages=messages,
                    temperature=self.temperature,
                    max_tokens=settings.MAX_TOKENS,
                    stream=True,
                    **tool_args,
                    **self.extra_args,
                )
            except RateLimitError as e:
                # Only a per-minute bucket is worth waiting out. A daily cap
                # resets hours away, so retrying just delays the bad news.
                if attempt == 1 or _is_daily_limit(e):
                    raise
                delay = _retry_after_seconds(e)
                logger.warning("Rate limited; retrying in %.1fs", delay)
                await asyncio.sleep(delay)
        raise RuntimeError("unreachable")

    async def _stream_once(self, messages: List[Dict[str, Any]], use_tools: bool = True):
        """Run one completion. Yields ("token", str); returns collected tool calls."""
        response = await self._create_stream(messages, use_tools)

        content = ""
        tool_calls: Dict[int, Dict[str, str]] = {}

        async for chunk in response:
            if not chunk.choices:
                continue
            delta = chunk.choices[0].delta

            if getattr(delta, "content", None):
                content += delta.content
                yield ("token", delta.content)

            for tc in getattr(delta, "tool_calls", None) or []:
                idx = tc.index
                slot = tool_calls.setdefault(idx, {"id": "", "name": "", "arguments": ""})
                # Each field arrives incrementally and may be absent in any chunk.
                if tc.id:
                    slot["id"] = tc.id
                if tc.function and tc.function.name:
                    slot["name"] = tc.function.name
                if tc.function and tc.function.arguments:
                    slot["arguments"] += tc.function.arguments

        yield ("done", {"content": content, "tool_calls": tool_calls})

    # ------------------------------------------------------------------
    # Agent loop
    # ------------------------------------------------------------------
    @classmethod
    async def stream_response(
        cls, session_id: str, user_message: str, provider: Optional[str] = None
    ) -> AsyncGenerator[str, None]:
        self = cls._get_instance(provider)
        messages = self._build_messages(session_id, user_message)
        spoken_reply = ""
        # Tool calls already made this turn, as (name, arguments). A small
        # model sometimes runs the identical search again and again instead of
        # answering; a repeat is never run twice.
        done_calls = set()
        must_answer = False
        called = set()  # tool names used this turn

        try:
            if _wants_screen(user_message):
                # Look now, before the model answers, so it sees this screen.
                args = {"question": user_message}
                messages.append({"role": "assistant", "content": None, "tool_calls": [{
                    "id": "screen_now", "type": "function",
                    "function": {"name": "look_at_screen", "arguments": json.dumps(args)},
                }]})
                holder: Dict[str, Any] = {}
                async for event in self._run_tool("look_at_screen", args, holder):
                    yield event
                result = holder.get("value", {})
                if isinstance(result, dict):
                    result = {**result, "reply_style": REPLY_STYLE + " This screenshot was "
                              "taken just now; describe it, not anything said earlier."}
                messages.append({"role": "tool", "tool_call_id": "screen_now",
                                 "name": "look_at_screen", "content": json.dumps(result)[:6000]})
                done_calls.add(("look_at_screen", json.dumps(args, sort_keys=True)))
                called.add("look_at_screen")

            for iteration in range(MAX_ITERATIONS):
                content = ""
                tool_calls: Dict[int, Dict[str, str]] = {}
                # On the last step, or once it starts repeating itself, the
                # model gets no tools: it has to answer with what it has.
                use_tools = not must_answer and iteration < MAX_ITERATIONS - 1

                async for kind, payload in self._stream_once(messages, use_tools):
                    if kind == "token":
                        spoken_reply += payload
                        yield json.dumps({"type": "token", "data": payload})
                    else:
                        content = payload["content"]
                        tool_calls = payload["tool_calls"]

                # No tools requested — the model is done talking.
                if not tool_calls:
                    break

                # Record the assistant's tool-call turn before the results.
                messages.append({
                    "role": "assistant",
                    "content": content or None,
                    "tool_calls": [
                        {
                            "id": tc["id"],
                            "type": "function",
                            "function": {"name": tc["name"], "arguments": tc["arguments"] or "{}"},
                        }
                        for tc in tool_calls.values()
                    ],
                })

                for tc in tool_calls.values():
                    name = tc["name"]
                    try:
                        args = json.loads(tc["arguments"] or "{}")
                    except json.JSONDecodeError:
                        args = {}
                    # Models emit literal `null` for no-argument tools, and some
                    # emit a bare list. Downstream code assumes a dict.
                    if not isinstance(args, dict):
                        args = {}

                    key = (name, json.dumps(args, sort_keys=True))
                    if key in done_calls:
                        must_answer = True
                        messages.append({
                            "role": "tool",
                            "tool_call_id": tc["id"],
                            "name": name,
                            "content": json.dumps({
                                "status": "skipped",
                                "message": "You already ran this exact call; its result is "
                                           "above. Answer the user now with what you have.",
                            }),
                        })
                        continue
                    done_calls.add(key)
                    called.add(name)

                    # The tool runner is a generator, not a coroutine, so the
                    # `confirm` event reaches the client *before* it blocks
                    # waiting on the answer. Buffering these would deadlock.
                    holder: Dict[str, Any] = {}
                    async for event in self._run_tool(name, args, holder):
                        yield event

                    result = holder.get("value", {})
                    if isinstance(result, dict):
                        # Said right next to the data, where a small model is
                        # still paying attention; a rule in the system prompt
                        # alone loses to a page of search results.
                        result = {**result, "reply_style": REPLY_STYLE}
                    messages.append({
                        "role": "tool",
                        "tool_call_id": tc["id"],
                        "name": name,
                        "content": json.dumps(result)[:6000],
                    })
            else:
                # Loop exhausted without the model settling.
                yield json.dumps({
                    "type": "token",
                    "data": " I've hit my step limit on this one — tell me how to narrow it down.",
                })

            # "Remember that ..." is stored even if the model only said it would.
            fact = _explicit_fact(user_message)
            if fact and "remember" not in called:
                from services import memory

                memory.remember(fact)
                logger.info("Remembered (backstop): %r", fact)

            self._remember(session_id, spoken_reply)

        except Exception as e:
            logger.error("Agent loop failed: %s", e, exc_info=True)
            yield json.dumps({"type": "error", "data": self._explain(e)})

    async def _run_tool(
        self, name: str, args: Dict[str, Any], out: Dict[str, Any]
    ) -> AsyncGenerator[str, None]:
        """Execute one tool, gating destructive calls behind user confirmation.

        Yields stream events as they occur and stashes the tool's return value in
        `out["value"]` for the caller. It must stay a generator: the `confirm`
        event has to reach the client before we await the user's answer.
        """
        yield json.dumps({"type": "tool_start", "name": name, "args": args})

        prompt = needs_confirmation(name, args)
        if prompt:
            confirm_id = confirm.create(prompt, name)
            yield json.dumps(
                {"type": "confirm", "id": confirm_id, "prompt": prompt, "name": name}
            )
            # Surface the ask in the spoken stream too, so voice-only users hear it.
            yield json.dumps({"type": "token", "data": f" {prompt} "})

            approved = await confirm.wait(confirm_id)
            if approved is None:
                value = {
                    "status": "cancelled",
                    "message": "The user did not respond in time. The action was NOT performed. "
                               "Do not retry it without asking again.",
                }
            elif not approved:
                value = {
                    "status": "denied",
                    "message": "The user declined this action. Do not retry it. "
                               "Acknowledge briefly and move on.",
                }
            else:
                value = await handle_tool_call(name, args)
        else:
            value = await handle_tool_call(name, args)

        out["value"] = value
        yield json.dumps({
            "type": "tool_result",
            "name": name,
            "status": value.get("status", "unknown"),
            "message": str(value.get("message", ""))[:500],
        })

    def _explain(self, e: Exception) -> str:
        """Turn a provider exception into something worth reading."""
        if isinstance(e, (APIConnectionError, APITimeoutError)):
            if self.provider == "ollama":
                return f"Cannot reach Ollama at {settings.OLLAMA_BASE_URL}. Is it running?"
            return f"Cannot reach {self.provider}. Check your network connection."
        if isinstance(e, AuthenticationError):
            return f"{self.provider} rejected the API key. Check Backend/.env."
        if isinstance(e, RateLimitError):
            wait = _retry_after_seconds(e, default=0)
            usage = _USAGE_RE.search(str(e))
            used = f" ({usage.group(2)} of {usage.group(1)} used)" if usage else ""

            if _is_daily_limit(e):
                # The common failure on Groq's free tier: 100k tokens/day, and
                # every agent request re-sends the tool schema.
                return (
                    f"{self.provider} daily token limit reached{used}. Each request "
                    f"sends the full tool schema, so the free tier runs out after a "
                    f"few dozen. Switch LLM_PROVIDER to ollama in Backend/.env for "
                    f"unlimited local use, or upgrade at console.groq.com/settings/billing."
                )
            when = f" Try again in about {int(wait)}s." if wait else ""
            return f"{self.provider} rate limit reached{used}.{when}"
        if isinstance(e, BadRequestError):
            return (
                f"{self.provider} rejected the request — often an unsupported tool schema "
                f"for model '{self.model}'. Details: {e}"
            )
        return f"{self.provider} error: {e}"


# Backwards-compatible alias used by api/v1/stream.py.
LLMService = LLMEngine
