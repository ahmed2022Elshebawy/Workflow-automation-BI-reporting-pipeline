"""OpenAI provider against a fake HTTP transport (no network, no key) + provider auto-selection."""

from __future__ import annotations

import json

import httpx
import pytest

from app.config import Settings
from app.llm.openai_client import OpenAILLMClient
from app.schemas.enums import TriageSource
from app.services.triage_service import TriageService
from tests.conftest import session_loop
from tests.test_triage_schema import VALID
from tests.test_triage_service import CTX

pytestmark = session_loop


def _client(handler, model: str = "gpt-5.5") -> OpenAILLMClient:
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return OpenAILLMClient(api_key="test-key", model=model, max_retries=0, http_client=http)


def _completion(arguments: str | None, *, finish: str = "tool_calls", name: str = "record_triage") -> dict:
    message: dict = {"role": "assistant", "content": None}
    if arguments is not None:
        message["tool_calls"] = [
            {"id": "call_1", "type": "function", "function": {"name": name, "arguments": arguments}}
        ]
    return {
        "id": "chatcmpl-1",
        "object": "chat.completion",
        "created": 0,
        "model": "gpt-5.5",
        "choices": [{"index": 0, "message": message, "finish_reason": finish}],
        "usage": {"prompt_tokens": 900, "completion_tokens": 210, "total_tokens": 1110},
    }


async def test_openai_forced_function_call_and_parsing():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json=_completion(json.dumps(VALID)))

    out = await TriageService(_client(handler)).triage(CTX)
    body = seen["body"]
    assert seen["url"].endswith("/chat/completions")
    assert body["tool_choice"] == {"type": "function", "function": {"name": "record_triage"}}
    assert body["tools"][0]["function"]["parameters"]["type"] == "object"
    assert "temperature" not in body  # gpt-5.x only accepts the default temperature
    assert body["messages"][0]["role"] == "system" and "untrusted" in body["messages"][0]["content"]
    assert "<ticket>" in body["messages"][1]["content"]
    assert out.source == TriageSource.LLM
    assert out.attempts[0].provider == "openai"
    assert (out.attempts[0].input_tokens, out.attempts[0].output_tokens) == (900, 210)


async def test_openai_sends_temperature_for_classic_models_and_drops_it_if_rejected():
    bodies = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        bodies.append(body)
        if "temperature" in body:
            return httpx.Response(
                400,
                json={"error": {"message": "Unsupported value: 'temperature'", "param": "temperature"}},
            )
        return httpx.Response(200, json=_completion(json.dumps(VALID)))

    out = await TriageService(_client(handler, model="gpt-4.1")).triage(CTX)
    assert out.source == TriageSource.LLM
    assert "temperature" in bodies[0] and "temperature" not in bodies[1]


async def test_openai_http_error_maps_to_fallback():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"error": {"message": "model not found"}})

    out = await TriageService(_client(handler)).triage(CTX)
    assert out.source == TriageSource.RULES_FALLBACK and out.attempts[0].status == "api_error"
    assert "404" in out.attempts[0].error and "OPENAI_MODEL" in out.attempts[0].error


@pytest.mark.parametrize("arguments", [None, "{not json"])
async def test_openai_missing_or_bad_call_is_validation_error(arguments):
    def handler(request: httpx.Request) -> httpx.Response:
        finish = "stop" if arguments is None else "tool_calls"
        return httpx.Response(200, json=_completion(arguments, finish=finish))

    out = await TriageService(_client(handler)).triage(CTX)
    assert out.source == TriageSource.RULES_FALLBACK
    assert all(a.status == "validation_error" for a in out.attempts)


@pytest.mark.parametrize(
    ("provider", "anthropic", "openai_key", "expected"),
    [
        ("anthropic", "sk-ant", None, "anthropic"),
        ("anthropic", None, "sk-oa", "openai"),  # only an OpenAI key pasted → picked automatically
        ("openai", "sk-ant", "sk-oa", "openai"),
        ("openai", "sk-ant", None, "anthropic"),
        ("anthropic", None, None, "mock"),
        ("mock", "sk-ant", "sk-oa", "mock"),
        ("anthropic", "  ", "", "mock"),
    ],
)
async def test_effective_provider_selection(provider, anthropic, openai_key, expected):
    s = Settings(llm_provider=provider, anthropic_api_key=anthropic, openai_api_key=openai_key)
    assert s.effective_llm_provider == expected
