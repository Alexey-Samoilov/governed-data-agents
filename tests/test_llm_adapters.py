"""Provider adapters: request shapes, tool-call parsing, append-only transcripts — no network."""

import json
from types import SimpleNamespace

import httpx
import pytest

from govagents.llm import (
    AnthropicModel,
    LlmSettings,
    ModelError,
    OpenAICompatibleModel,
    ToolDef,
    ToolResult,
    build_model,
)

TOOLS = [ToolDef("pg__whoami", "who am I", {"type": "object", "properties": {}})]


def test_unconfigured_provider_explains_what_to_set():
    with pytest.raises(ModelError, match="LLM_PROVIDER"):
        build_model(LlmSettings())


# -- OpenAI-compatible ---------------------------------------------------------------------------
def test_openai_compatible_tool_round_trip():
    sent = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        sent.append(body)
        assert request.url.path.endswith("/chat/completions")
        assert request.headers["Authorization"] == "Bearer key-123"
        if len(sent) == 1:
            msg = {"role": "assistant", "content": None, "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "pg__whoami", "arguments": "{}"}},
                {"id": "c2", "type": "function", "function": {"name": "pg__whoami", "arguments": "{not json"}}]}
            return httpx.Response(200, json={"choices": [{"message": msg, "finish_reason": "tool_calls"}],
                                             "usage": {"prompt_tokens": 10, "completion_tokens": 5}})
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "done"},
                                                      "finish_reason": "stop"}], "usage": {}})

    model = OpenAICompatibleModel(LlmSettings(provider="openai", base_url="http://llm/v1", api_key="key-123",
                                              model="m"), http=httpx.Client(transport=httpx.MockTransport(handler)))
    conv = model.start(agent_id="a", system="sys", user="hi", tools=TOOLS)
    turn = conv.next_turn()
    assert turn.stop == "tool_use" and [c.arguments for c in turn.tool_calls] == [{}, None]
    assert sent[0]["tools"][0]["function"]["name"] == "pg__whoami" and sent[0]["tool_choice"] == "auto"
    conv.add_tool_results([ToolResult("c1", "ok"), ToolResult("c2", "bad args", True)])
    final = conv.next_turn(allow_tools=False, nudge="report now")
    assert final.text == "done" and sent[1]["tool_choice"] == "none"
    roles = [m["role"] for m in sent[1]["messages"]]
    assert roles == ["system", "user", "assistant", "tool", "tool", "user"]
    assert sent[1]["messages"][4]["content"].startswith("[tool error]")
    assert conv.usage.input_tokens == 10 and conv.usage.calls == 2


# -- Anthropic (fake SDK client) -----------------------------------------------------------------
def block(**kw):
    return SimpleNamespace(**kw)


class FakeMessages:
    def __init__(self, responses):
        self.responses = responses
        self.requests = []

    def create(self, **kwargs):
        # snapshot, like the real SDK serialising the request at call time
        self.requests.append({**kwargs, "messages": [dict(m) for m in kwargs["messages"]]})
        return self.responses.pop(0)


def fake_client(responses):
    messages = FakeMessages(responses)
    return SimpleNamespace(messages=messages, beta=SimpleNamespace(messages=messages)), messages


def response(content, stop, **extra):
    return SimpleNamespace(content=content, stop_reason=stop, usage=SimpleNamespace(input_tokens=7, output_tokens=3),
                           **extra)


def test_anthropic_echoes_content_verbatim_and_batches_tool_results():
    thinking = block(type="thinking", thinking="", signature="sig")
    tool_use = block(type="tool_use", id="tu1", name="pg__whoami", input={})
    client, msgs = fake_client([response([thinking, tool_use], "tool_use"),
                                response([block(type="text", text="all done")], "end_turn")])
    model = AnthropicModel(LlmSettings(provider="anthropic", model="claude-opus-5-5", fallbacks="off"), client=client)
    conv = model.start(agent_id="a", system="sys", user="hi", tools=TOOLS)
    turn = conv.next_turn()
    assert turn.stop == "tool_use" and turn.tool_calls[0].id == "tu1"
    conv.add_tool_results([ToolResult("tu1", "data")])
    assert conv.next_turn().text == "all done"
    second = msgs.requests[1]["messages"]
    assert second[1] == {"role": "assistant", "content": [thinking, tool_use]}  # unchanged, thinking included
    assert second[2]["content"][0]["type"] == "tool_result" and second[2]["content"][0]["tool_use_id"] == "tu1"
    assert msgs.requests[0]["max_tokens"] == 16000 and "tool_choice" not in msgs.requests[0]


def test_anthropic_refusal_and_max_tokens_never_run_tools():
    details = SimpleNamespace(explanation="declined", category="cyber")
    client, _ = fake_client([response([], "refusal", stop_details=details),
                             response([block(type="tool_use", id="x", name="pg__whoami", input={})], "max_tokens")])
    model = AnthropicModel(LlmSettings(provider="anthropic", model="m"), client=client)
    assert model.start(agent_id="a", system="s", user="u", tools=TOOLS).next_turn().stop == "refusal"
    turn = model.start(agent_id="a", system="s", user="u", tools=TOOLS).next_turn()
    assert turn.stop == "max_tokens" and turn.tool_calls == ()


def test_anthropic_final_turn_disables_tools_and_nudges_after_tool_results():
    client, msgs = fake_client([response([block(type="tool_use", id="t", name="pg__whoami", input={})], "tool_use"),
                                response([block(type="text", text="report")], "end_turn")])
    conv = AnthropicModel(LlmSettings(provider="anthropic", model="m"), client=client).start(
        agent_id="a", system="s", user="u", tools=TOOLS)
    conv.next_turn()
    conv.add_tool_results([ToolResult("t", "r")])
    conv.next_turn(allow_tools=False, nudge="write the report")
    last = msgs.requests[1]
    assert last["tool_choice"] == {"type": "none"}
    assert last["messages"][-1]["content"][-1] == {"type": "text", "text": "write the report"}


@pytest.mark.parametrize("model, base_url, flag, expected", [
    ("claude-opus-5-5", "", "auto", True),
    ("claude-sonnet-5-5", "https://api.anthropic.com", "auto", True),
    ("claude-opus-5-5", "", "off", False),
    ("claude-opus-5-5", "https://my-proxy.internal", "auto", False),
    ("claude-haiku-5-5", "", "auto", False),
])
def test_server_side_fallback_gating(model, base_url, flag, expected):
    client, _ = fake_client([])
    m = AnthropicModel(LlmSettings(provider="anthropic", model=model, base_url=base_url, fallbacks=flag), client=client)
    assert m.uses_fallbacks is expected
