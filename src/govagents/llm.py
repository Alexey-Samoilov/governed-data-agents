"""Bring-your-own model: a provider-neutral conversation interface and two adapters.

The runtime never touches a provider's wire format. It talks to a :class:`Conversation`:

* ``next_turn()`` -> a :class:`Turn` (text and/or tool calls, plus why the model stopped);
* ``add_tool_results(...)`` -> answers every tool call of the last turn, in one go.

Each adapter keeps the transcript in its provider's OWN format and only ever appends to it — the
assistant turn goes back exactly as the provider returned it (for Anthropic that includes thinking
and fallback blocks, which must be echoed unchanged).

Adapters (``LLM_PROVIDER``):

* ``openai`` — any OpenAI-compatible Chat Completions API (OpenAI, OpenRouter, Groq, Together,
  vLLM, Ollama, LM Studio ...), over httpx;
* ``anthropic`` — the Anthropic Messages API through the official ``anthropic`` SDK
  (``pip install '.[anthropic]'``).
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

import httpx


class ModelError(RuntimeError):
    """The provider failed or refused (never carries the API key)."""


@dataclass(frozen=True)
class ToolDef:
    name: str
    description: str
    input_schema: dict


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    #: ``None`` when the model produced arguments that are not a JSON object.
    arguments: dict | None


@dataclass(frozen=True)
class Turn:
    text: str
    tool_calls: tuple[ToolCall, ...] = ()
    #: "end" | "tool_use" | "max_tokens" | "refusal"
    stop: str = "end"


@dataclass(frozen=True)
class ToolResult:
    call_id: str
    content: str
    is_error: bool = False


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    calls: int = 0

    def add(self, other: Usage) -> None:
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens
        self.calls += other.calls


class Conversation(Protocol):
    usage: Usage

    def next_turn(self, *, allow_tools: bool = True, nudge: str | None = None) -> Turn: ...

    def add_tool_results(self, results: Sequence[ToolResult]) -> None: ...


class ChatModel(Protocol):
    label: str

    def start(self, *, agent_id: str, system: str, user: str, tools: Sequence[ToolDef]) -> Conversation: ...


@dataclass(frozen=True)
class LlmSettings:
    provider: str = ""
    base_url: str = ""
    api_key: str = ""
    model: str = ""
    max_tokens: int | None = None
    effort: str = ""
    fallbacks: str = "auto"

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> LlmSettings:
        env = os.environ if env is None else env
        raw_max = (env.get("LLM_MAX_TOKENS") or "").strip()
        return cls(
            provider=(env.get("LLM_PROVIDER") or "").strip().lower(),
            base_url=(env.get("LLM_BASE_URL") or "").strip(),
            api_key=(env.get("LLM_API_KEY") or "").strip(),
            model=(env.get("LLM_MODEL") or "").strip(),
            max_tokens=int(raw_max) if raw_max else None,
            effort=(env.get("LLM_EFFORT") or "").strip().lower(),
            fallbacks=(env.get("LLM_FALLBACKS") or "auto").strip().lower(),
        )

    def problems(self) -> list[str]:
        out = []
        if self.provider not in ("openai", "anthropic"):
            out.append("set LLM_PROVIDER to 'openai' (any OpenAI-compatible API) or 'anthropic'")
        if not self.model:
            out.append("set LLM_MODEL (a model that supports tool calling)")
        if self.provider == "openai" and not self.base_url:
            out.append("set LLM_BASE_URL for an OpenAI-compatible provider (e.g. https://api.openai.com/v1)")
        return out


def build_model(settings: LlmSettings) -> ChatModel:
    problems = settings.problems()
    if problems:
        raise ModelError("LLM provider is not configured: " + "; ".join(problems)
                         + ". Put your provider in .env, or run the scripted demo (make demo).")
    if settings.provider == "openai":
        return OpenAICompatibleModel(settings)
    return AnthropicModel(settings)


# ------------------------------------------------------------------------------------------------
# OpenAI-compatible Chat Completions
# ------------------------------------------------------------------------------------------------
class OpenAICompatibleModel:
    def __init__(self, settings: LlmSettings, *, http: httpx.Client | None = None) -> None:
        self.settings = settings
        self.label = f"openai-compatible:{settings.model}"
        self._http = http or httpx.Client(timeout=180.0)

    def start(self, *, agent_id: str, system: str, user: str, tools: Sequence[ToolDef]) -> Conversation:
        return _OpenAIConversation(self, system=system, user=user, tools=tools)


class _OpenAIConversation:
    def __init__(self, model: OpenAICompatibleModel, *, system: str, user: str, tools: Sequence[ToolDef]) -> None:
        self._m = model
        self.usage = Usage()
        self._messages: list[dict] = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        self._tools = [
            {"type": "function", "function": {"name": t.name, "description": t.description, "parameters": t.input_schema}}
            for t in tools
        ]

    def _post(self, body: dict) -> dict:
        s = self._m.settings
        url = s.base_url.rstrip("/") + "/chat/completions"
        headers = {"Content-Type": "application/json"}
        if s.api_key:
            headers["Authorization"] = f"Bearer {s.api_key}"
        delay = 2.0
        for attempt in range(4):
            try:
                resp = self._m._http.post(url, json=body, headers=headers)
            except httpx.HTTPError as exc:
                if attempt == 3:
                    raise ModelError(f"provider unreachable: {type(exc).__name__}") from None
                time.sleep(delay)
                delay *= 2
                continue
            if resp.status_code == 429 or resp.status_code >= 500:
                if attempt == 3:
                    raise ModelError(f"provider error: HTTP {resp.status_code}")
                time.sleep(float(resp.headers.get("retry-after") or delay))
                delay *= 2
                continue
            if resp.status_code != 200:
                detail = resp.text[:300].replace(s.api_key, "***") if s.api_key else resp.text[:300]
                raise ModelError(f"provider rejected the request: HTTP {resp.status_code}: {detail}")
            return resp.json()
        raise ModelError("provider error")  # pragma: no cover

    def next_turn(self, *, allow_tools: bool = True, nudge: str | None = None) -> Turn:
        if nudge:
            self._messages.append({"role": "user", "content": nudge})
        body: dict[str, Any] = {"model": self._m.settings.model, "messages": self._messages}
        if self._tools:
            body["tools"] = self._tools
            body["tool_choice"] = "auto" if allow_tools else "none"
        if self._m.settings.max_tokens:
            body["max_tokens"] = self._m.settings.max_tokens
        data = self._post(body)
        u = data.get("usage") or {}
        self.usage.add(Usage(int(u.get("prompt_tokens") or 0), int(u.get("completion_tokens") or 0), 1))
        choice = (data.get("choices") or [{}])[0]
        msg = choice.get("message") or {}
        finish = choice.get("finish_reason") or "stop"
        calls = []
        for c in msg.get("tool_calls") or []:
            fn = c.get("function") or {}
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except (TypeError, ValueError):
                args = None
            calls.append(ToolCall(id=str(c.get("id") or ""), name=str(fn.get("name") or ""),
                                  arguments=args if isinstance(args, dict) else None))
        assistant: dict[str, Any] = {"role": "assistant", "content": msg.get("content") or ""}
        if msg.get("tool_calls"):
            assistant["tool_calls"] = msg["tool_calls"]
        self._messages.append(assistant)
        text = str(msg.get("content") or "").strip()
        if finish == "length":
            return Turn(text, (), "max_tokens")
        if finish == "content_filter":
            return Turn(text, (), "refusal")
        if calls and allow_tools:
            return Turn(text, tuple(calls), "tool_use")
        return Turn(text, (), "end")

    def add_tool_results(self, results: Sequence[ToolResult]) -> None:
        for r in results:
            content = ("[tool error] " + r.content) if r.is_error else r.content
            self._messages.append({"role": "tool", "tool_call_id": r.call_id, "content": content})


# ------------------------------------------------------------------------------------------------
# Anthropic Messages API (official SDK)
# ------------------------------------------------------------------------------------------------
#: Models for which the server-side refusal fallback is enabled by default (LLM_FALLBACKS=off disables).
_FALLBACK_MODELS = ("claude-fable-5-2", "claude-fable-5-1", "claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5")
_FALLBACK_BETA = "server-side-fallback-2026-07-01"


class AnthropicModel:
    def __init__(self, settings: LlmSettings, *, client: Any = None) -> None:
        self.settings = settings
        self.label = f"anthropic:{settings.model}"
        if client is None:
            try:
                import anthropic
            except ImportError:
                raise ModelError("LLM_PROVIDER=anthropic needs the SDK: pip install '.[anthropic]'") from None
            client = anthropic.Anthropic(
                api_key=settings.api_key or None,
                base_url=settings.base_url or None,
                max_retries=3,
            )
        self._client = client

    @property
    def uses_fallbacks(self) -> bool:
        s = self.settings
        if s.fallbacks == "off":
            return False
        on_first_party = not s.base_url or "api.anthropic.com" in s.base_url
        return on_first_party and s.model in _FALLBACK_MODELS

    def start(self, *, agent_id: str, system: str, user: str, tools: Sequence[ToolDef]) -> Conversation:
        return _AnthropicConversation(self, system=system, user=user, tools=tools)


class _AnthropicConversation:
    def __init__(self, model: AnthropicModel, *, system: str, user: str, tools: Sequence[ToolDef]) -> None:
        self._m = model
        self.usage = Usage()
        self._system = system
        self._messages: list[dict] = [{"role": "user", "content": user}]
        self._tools = [{"name": t.name, "description": t.description, "input_schema": t.input_schema} for t in tools]

    def next_turn(self, *, allow_tools: bool = True, nudge: str | None = None) -> Turn:
        if nudge:
            last = self._messages[-1]
            if last["role"] == "user" and isinstance(last["content"], list):
                last["content"].append({"type": "text", "text": nudge})  # after the tool_result blocks
            else:
                self._messages.append({"role": "user", "content": nudge})
        s = self._m.settings
        kwargs: dict[str, Any] = {
            "model": s.model,
            "max_tokens": s.max_tokens or 16000,
            "system": self._system,
            "messages": self._messages,
        }
        if self._tools:
            kwargs["tools"] = self._tools
            if not allow_tools:
                kwargs["tool_choice"] = {"type": "none"}
        if s.effort:
            kwargs["output_config"] = {"effort": s.effort}
        try:
            if self._m.uses_fallbacks:
                resp = self._m._client.beta.messages.create(betas=[_FALLBACK_BETA], fallbacks="default", **kwargs)
            else:
                resp = self._m._client.messages.create(**kwargs)
        except Exception as exc:  # noqa: BLE001 - every SDK error becomes one ModelError (no key in it)
            raise ModelError(f"Anthropic API error: {type(exc).__name__}: {getattr(exc, 'message', '')}"[:400]) from None
        u = resp.usage
        self.usage.add(Usage(int(u.input_tokens or 0), int(u.output_tokens or 0), 1))
        # Append the assistant turn exactly as returned (thinking / fallback blocks included).
        self._messages.append({"role": "assistant", "content": resp.content})
        text = "\n".join(b.text for b in resp.content if b.type == "text").strip()
        if resp.stop_reason == "refusal":
            details = getattr(resp, "stop_details", None)
            why = getattr(details, "explanation", None) or "the model declined this request"
            return Turn(text or why, (), "refusal")
        if resp.stop_reason == "max_tokens":
            return Turn(text, (), "max_tokens")  # a tool_use cut by max_tokens is never executed
        calls = tuple(
            ToolCall(id=b.id, name=b.name, arguments=b.input if isinstance(b.input, dict) else None)
            for b in resp.content if b.type == "tool_use"
        )
        if calls and allow_tools:
            return Turn(text, calls, "tool_use")
        return Turn(text, (), "end")

    def add_tool_results(self, results: Sequence[ToolResult]) -> None:
        # All results of one assistant turn go back in ONE user message.
        self._messages.append({"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": r.call_id, "content": r.content, "is_error": r.is_error}
            for r in results
        ]})
