"""Prompt templates and rendering for LLM calls."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from pathlib import Path

from app.core.taxonomy import issue_vocabulary_markdown

PROMPT_DIR = Path(__file__).parent
TRIAGE_PROMPT_VERSION = "triage_v1"
TRIAGE_TOOL_NAME = "record_triage"
TRIAGE_TOOL_DESCRIPTION = (
    "Record the structured triage of one customer ticket: classification, priority, sentiment, "
    "verbatim entities, bilingual summaries and a suggested customer reply."
)

_TAG_RE = re.compile(r"<\s*/?\s*(ticket|ticket_metadata)\b[^>]*>", re.IGNORECASE)


@lru_cache
def _template(name: str) -> str:
    return (PROMPT_DIR / f"{name}.md").read_text(encoding="utf-8")


def triage_system_prompt() -> str:
    return _template(TRIAGE_PROMPT_VERSION).replace("{issue_vocabulary}", issue_vocabulary_markdown())


@dataclass(frozen=True)
class TicketContext:
    """Everything the triage step is allowed to see about an incoming ticket."""

    text: str
    channel: str
    received_at: datetime
    branch_code: str | None = None
    branch_name: str | None = None
    branch_city: str | None = None
    branch_country: str | None = None
    branch_currency: str | None = None
    customer_name: str | None = None


def neutralize_tags(text: str) -> str:
    """Stop ticket text from closing or forging our delimiter tags (prompt-injection guard)."""
    return _TAG_RE.sub(lambda m: m.group(0).replace("<", "[").replace(">", "]"), text)


def _meta_value(value: object | None) -> str:
    return neutralize_tags(str(value)).replace("\n", " ").strip() if value else "unknown"


def triage_user_message(ctx: TicketContext) -> str:
    branch = (
        f"{ctx.branch_code} ({ctx.branch_name}, {ctx.branch_city}, {ctx.branch_country})"
        if ctx.branch_code
        else "unknown"
    )
    return (
        "<ticket_metadata>\n"
        f"channel: {_meta_value(ctx.channel)}\n"
        f"received_at: {ctx.received_at.isoformat()}\n"
        f"branch: {_meta_value(branch)}\n"
        f"branch_local_currency: {_meta_value(ctx.branch_currency)}\n"
        f"customer_name: {_meta_value(ctx.customer_name)}\n"
        "</ticket_metadata>\n\n"
        "<ticket>\n"
        f"{neutralize_tags(ctx.text.strip())}\n"
        "</ticket>\n\n"
        f"Triage the ticket above by calling {TRIAGE_TOOL_NAME}."
    )


def repair_suffix(previous_output: object, errors: list[dict]) -> str:
    """Appended to the user message on the single repair retry."""
    import json

    err_lines = "\n".join(f"- {e.get('loc') or '(root)'}: {e.get('msg')}" for e in errors[:15])
    prev = json.dumps(previous_output, ensure_ascii=False)[:4000]
    return (
        "\n\n<previous_attempt_rejected>\n"
        "Your previous record_triage call failed schema validation. Errors:\n"
        f"{err_lines}\n"
        f"Previous output: {prev}\n"
        "Call record_triage again with every error fixed. Keep correct fields unchanged.\n"
        "</previous_attempt_rejected>"
    )


# ───────────────────────────── executive brief ─────────────────────────────
BRIEF_PROMPT_VERSION = "executive_brief_v1"
BRIEF_TOOL_NAME = "record_executive_brief"
BRIEF_TOOL_DESCRIPTION = (
    "Record the weekly C-suite executive brief synthesized strictly from the provided metrics snapshot. "
    "Every number must be copied from the snapshot; every claim must cite evidence_metric_keys."
)


def brief_system_prompt() -> str:
    return _template(BRIEF_PROMPT_VERSION)


def brief_user_message(snapshot: dict) -> str:
    import json

    body = neutralize_tags(json.dumps(snapshot, ensure_ascii=False, indent=1))
    body = body.replace("<metrics_snapshot", "[metrics_snapshot").replace(
        "</metrics_snapshot", "[/metrics_snapshot"
    )
    return (
        "<metrics_snapshot>\n"
        f"{body}\n"
        "</metrics_snapshot>\n\n"
        f"Write the executive brief by calling {BRIEF_TOOL_NAME}. Use only numbers that appear above."
    )


def brief_repair_suffix(previous_output: object, problems: list[dict]) -> str:
    """Exact schema/grounding violations sent back on the single retry."""
    import json

    lines = "\n".join(
        f"- [{p.get('type', 'schema')}] {p.get('field') or p.get('loc') or '(root)'}: "
        f"{p.get('value', '')} {p.get('detail') or p.get('msg') or ''}".rstrip()
        for p in problems[:25]
    )
    prev = json.dumps(previous_output, ensure_ascii=False)[:6000]
    return (
        "\n\n<previous_attempt_rejected>\n"
        "Your previous record_executive_brief call was rejected by the automated checker:\n"
        f"{lines}\n"
        "Fix every item. For an ungrounded number, either use the exact value from the snapshot or remove "
        "the number. For a misattributed number, rewrite the sentence so the number sits next to the "
        "metric it belongs to (or use that entity's own value). For an unknown key or tag, cite a key/tag "
        "that exists in the snapshot.\n"
        f"Previous output: {prev}\n"
        "</previous_attempt_rejected>"
    )
