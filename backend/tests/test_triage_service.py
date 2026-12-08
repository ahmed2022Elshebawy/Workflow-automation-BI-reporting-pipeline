"""Triage orchestration: success, repair-retry, fallback paths, and the Anthropic client wiring."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import httpx
import pytest

from app.llm.anthropic_client import AnthropicLLMClient
from app.llm.base import CallMeta, LLMAPIError, LLMTimeoutError, StructuredRequest, validate_payload
from app.llm.mock_client import MockLLMClient
from app.llm.prompts import TicketContext
from app.schemas.enums import TriageSource
from app.services.triage_service import TriageService
from tests.conftest import session_loop
from tests.test_triage_schema import VALID

pytestmark = session_loop

CTX = TicketContext(
    text="الطلب رقم ORD-77 متأخر ٥ أيام",
    channel="whatsapp",
    received_at=datetime.now(UTC),
    branch_code="ALX-02",
    branch_currency="EGP",
    customer_name="أحمد سمير",
)


class ScriptedClient:
    """Fake provider: each script item is a payload dict (validated) or an exception to raise."""

    provider = "anthropic"
    model = "fake-model"

    def __init__(self, *script):
        self.script = list(script)
        self.requests: list[StructuredRequest] = []

    async def structured_call(self, request, schema):
        self.requests.append(request)
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return validate_payload(
            schema, item, CallMeta(model=self.model, latency_ms=12, input_tokens=900, output_tokens=300)
        )


async def test_success_first_try():
    client = ScriptedClient(VALID)
    out = await TriageService(client).triage(CTX)
    assert out.source == TriageSource.LLM and out.fallback_reason is None
    assert [a.status for a in out.attempts] == ["success"]
    a = out.attempts[0]
    assert (a.input_tokens, a.output_tokens, a.latency_ms, a.prompt_version) == (900, 300, 12, "triage_v1")
    req = client.requests[0]
    assert req.temperature == 0 and req.tool_name == "record_triage" and "<ticket>" in req.user


async def test_repair_retry_then_success():
    bad = {**VALID, "category": "Shipping", "short_summary_localized": "late"}
    client = ScriptedClient(bad, VALID)
    out = await TriageService(client).triage(CTX)
    assert out.source == TriageSource.LLM
    assert [a.status for a in out.attempts] == ["validation_error", "success"]
    assert "category" in out.attempts[0].error
    repair_prompt = client.requests[1].user
    assert "previous_attempt_rejected" in repair_prompt and "Shipping" in repair_prompt


async def test_two_invalid_answers_fall_back_to_rules():
    bad = {**VALID, "priority": "P1"}
    out = await TriageService(ScriptedClient(bad, bad)).triage(CTX)
    assert out.source == TriageSource.RULES_FALLBACK
    assert out.fallback_reason == "validation_failed_after_repair"
    assert out.requires_human_review is True
    assert [a.status for a in out.attempts] == ["validation_error", "validation_error"]
    assert out.result.category.value == "Delivery/Logistics"  # rules still classify sensibly
    assert "Fallback triage" in out.result.priority_rationale


@pytest.mark.parametrize(
    "exc, status, reason",
    [
        (LLMTimeoutError("timed out", meta=CallMeta(latency_ms=30000)), "timeout", "llm_timeout"),
        (LLMAPIError("529 overloaded"), "api_error", "llm_api_error"),
        (RuntimeError("provider bug"), "api_error", "unexpected_error"),
    ],
)
async def test_provider_failures_fall_back_without_retry(exc, status, reason):
    client = ScriptedClient(exc)
    out = await TriageService(client).triage(CTX)
    assert out.source == TriageSource.RULES_FALLBACK and out.fallback_reason == reason
    assert [a.status for a in out.attempts] == [status]
    assert len(client.requests) == 1  # no repair retry for transport errors (SDK already retried)
    assert out.requires_human_review


async def test_hard_timeout_guard():
    import asyncio

    class Hanging(ScriptedClient):
        async def structured_call(self, request, schema):
            await asyncio.sleep(5)

    out = await TriageService(Hanging(), hard_timeout_s=0.05).triage(CTX)
    assert out.fallback_reason == "llm_timeout"


async def test_mock_provider_is_labelled_mock():
    out = await TriageService(MockLLMClient()).triage(CTX)
    assert out.source == TriageSource.MOCK
    assert out.attempts[0].provider == "mock" and out.attempts[0].status == "success"
    assert out.result.detected_language.value == "ar"


# ── Anthropic client against a fake HTTP transport (no network, no key) ──
def _anthropic_with(handler) -> AnthropicLLMClient:
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return AnthropicLLMClient(api_key="test-key", model="claude-sonnet-5-5", max_retries=0, http_client=http)


async def test_anthropic_forced_tool_call_and_parsing():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "model": "claude-sonnet-5-5",
                "content": [{"type": "tool_use", "id": "tu_1", "name": "record_triage", "input": VALID}],
                "stop_reason": "tool_use",
                "stop_sequence": None,
                "usage": {"input_tokens": 1234, "output_tokens": 321},
            },
        )

    svc = TriageService(_anthropic_with(handler))
    out = await svc.triage(CTX)
    body = seen["body"]
    assert body["tool_choice"] == {"type": "tool", "name": "record_triage"}
    assert body["temperature"] == 0 and body["model"] == "claude-sonnet-5-5"
    assert body["tools"][0]["input_schema"]["type"] == "object"
    assert "<ticket>" in body["messages"][0]["content"] and "untrusted" in body["system"]
    assert out.source == TriageSource.LLM
    assert (out.attempts[0].input_tokens, out.attempts[0].output_tokens) == (1234, 321)


async def test_anthropic_http_error_maps_to_fallback():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            529, json={"type": "error", "error": {"type": "overloaded_error", "message": "busy"}}
        )

    out = await TriageService(_anthropic_with(handler)).triage(CTX)
    assert out.source == TriageSource.RULES_FALLBACK and out.attempts[0].status == "api_error"
    assert "529" in out.attempts[0].error


async def test_anthropic_without_tool_call_is_validation_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "id": "m",
                "type": "message",
                "role": "assistant",
                "model": "x",
                "stop_reason": "end_turn",
                "stop_sequence": None,
                "content": [{"type": "text", "text": "I think it's billing."}],
                "usage": {"input_tokens": 10, "output_tokens": 5},
            },
        )

    out = await TriageService(_anthropic_with(handler)).triage(CTX)
    assert [a.status for a in out.attempts] == ["validation_error", "validation_error"]
    assert out.source == TriageSource.RULES_FALLBACK


async def test_fallback_survives_rules_engine_crash():
    class Boom:
        def classify(self, ctx):
            raise RuntimeError("bug in rules")

    out = await TriageService(ScriptedClient(LLMAPIError("down")), rules=Boom()).triage(CTX)
    assert out.source == TriageSource.RULES_FALLBACK
    assert out.result.issue_tag == "general_inquiry" and out.result.requires_human_review
    assert out.result.detected_language.value == "ar"
