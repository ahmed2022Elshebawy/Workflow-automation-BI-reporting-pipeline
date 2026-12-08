"""Offline deterministic 'LLM' used when no ANTHROPIC_API_KEY is configured.

It honours the same contract as the real client (strict Pydantic validation, CallMeta for the
audit log) so the whole pipeline — validation, audit rows, escalation — runs end-to-end.
Results are stored with triage_source='mock' so they are never mistaken for real LLM output.
"""

from __future__ import annotations

import re
import time
from datetime import UTC, datetime

from app.llm.base import CallMeta, LLMAPIError, StructuredRequest, StructuredResult, T, validate_payload
from app.llm.prompts import TicketContext
from app.schemas.triage import TriageResult

_TICKET_RE = re.compile(r"<ticket>\n?(.*?)\n?</ticket>", re.DOTALL)
_META_RE = re.compile(r"^(\w+):\s*(.*)$", re.MULTILINE)


class MockLLMClient:
    provider = "mock"
    model = "mock-rules-v1"

    def __init__(self) -> None:
        from app.services.rules_classifier import RulesClassifier  # local import: avoids a cycle

        self._rules = RulesClassifier()

    async def structured_call(self, request: StructuredRequest, schema: type[T]) -> StructuredResult[T]:
        started = time.monotonic()
        meta = CallMeta(model=self.model, input_tokens=0, output_tokens=0, stop_reason="tool_use")
        if schema is not TriageResult:
            raise LLMAPIError(f"Mock client does not support {schema.__name__} yet", meta=meta)

        ctx = request.metadata.get("ticket_context") or _context_from_prompt(request.user)
        raw = self._rules.classify(ctx).model_dump(mode="json")
        meta.latency_ms = int((time.monotonic() - started) * 1000)
        return validate_payload(schema, raw, meta)


def _context_from_prompt(user: str) -> TicketContext:
    """Fallback when no structured context is attached: parse our own prompt format."""
    m = _TICKET_RE.search(user)
    meta = dict(_META_RE.findall(user.split("</ticket_metadata>")[0]))
    branch = meta.get("branch", "unknown")
    return TicketContext(
        text=(m.group(1) if m else user).strip(),
        channel=meta.get("channel", "web"),
        received_at=datetime.now(UTC),
        branch_code=None if branch == "unknown" else branch.split(" ")[0],
        branch_currency=None
        if meta.get("branch_local_currency") in (None, "unknown")
        else meta["branch_local_currency"],
        customer_name=None if meta.get("customer_name") in (None, "unknown") else meta["customer_name"],
    )
