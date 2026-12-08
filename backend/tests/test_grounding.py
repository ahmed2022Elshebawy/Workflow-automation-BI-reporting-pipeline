"""Grounding guard (pure) + brief service retry / fallback paths (PostgreSQL)."""

from __future__ import annotations

import copy

import pytest
import pytest_asyncio
from sqlalchemy import func, select

from app.llm.base import CallMeta, LLMAPIError, validate_payload
from app.llm.grounding import check_grounding, extract_numbers, snapshot_index
from app.schemas.brief import ExecutiveBrief
from tests.conftest import requires_db, reset_database, session_loop

SNAP = {
    "period": {
        "window_days": 7,
        "current_label": "22 Nov 2026 – 28 Nov 2026",
        "prior_label": "15 Nov 2026 – 21 Nov 2026",
    },
    "kpis": {
        "total_tickets": {"current": 46, "prior": 34, "wow_change_pct": 35.3, "assessment": "worsened"},
        "avg_resolution_hours": {
            "current": 14.8,
            "prior": 18.8,
            "wow_change_pct": -21.3,
            "assessment": "improved",
        },
        "sla_compliance_rate_pct": {
            "current": 73.8,
            "prior": 94.1,
            "wow_change_pct": -21.6,
            "wow_change_pp": -20.3,
        },
    },
    "top_issues": {
        "late_delivery": {"current": 8, "prior": 3, "change": 5, "top_branches": {"ALX-02": 5}},
        "fiber_outage": {"current": 4, "prior": 1, "change": 3, "top_branches": {"CAI-01": 3}},
    },
    "branch_hotspots": {"ALX-02": {"branch_name": "Smouha", "open_breached": 2}},
    "sla_policy_hours": {"Critical": 4, "High": 8},
}


def brief(**overrides) -> ExecutiveBrief:
    base = {
        "headline": "Ticket volume rose 35.3% (46 vs 34) as SLA compliance fell 20.3 pp to 73.8%.",
        "overall_trend": "Mixed",
        "key_wins": [
            {
                "headline": "Faster resolution",
                "detail": "Average resolution fell 21.3% to 14.8h from 18.8h.",
                "evidence_metric_keys": ["kpis.avg_resolution_hours"],
            }
        ],
        "operational_bottlenecks": [
            {
                "headline": "Delivery surge at ALX-02",
                "detail": "Late deliveries rose to 8 from 3; ALX-02 (Smouha) accounts for 5 of them.",
                "evidence_metric_keys": ["top_issues.late_delivery", "branch_hotspots.ALX-02"],
            }
        ],
        "root_cause_patterns": [
            {
                "pattern": "Courier capacity at ALX-02",
                "explanation": "Late delivery is concentrated at ALX-02.",
                "affected_categories": ["Delivery/Logistics"],
                "supporting_issue_tags": ["late_delivery"],
                "evidence_metric_keys": ["top_issues.late_delivery.top_branches.ALX-02"],
                "confidence": "medium",
            }
        ],
        "recommended_actions": [
            {
                "rank": r,
                "action": f"Action number {r}",
                "owner_department": "LOGISTICS",
                "rationale": "Late delivery grew the most this week.",
                "expected_impact": "Fewer repeat contacts.",
                "time_horizon": "Immediate (this week)",
                "evidence_metric_keys": ["top_issues.late_delivery"],
            }
            for r in (1, 2, 3)
        ],
        "data_caveats": ["Critical tickets carry a 4-hour SLA."],
    }
    for path, value in overrides.items():
        node, keys = base, path.split("__")
        for k in keys[:-1]:
            node = node[int(k)] if k.isdigit() else node[k]
        node[keys[-1]] = value
    return ExecutiveBrief.model_validate(base)


# ───────────────────────────── pure grounding ─────────────────────────────
def test_grounded_brief_passes():
    g = check_grounding(brief(), SNAP)
    assert g.passed, g.as_dicts()
    assert g.numbers_checked >= 12


@pytest.mark.parametrize(
    "path, text, bad",
    [
        ("headline", "Ticket volume rose 37% (46 vs 34).", "37"),  # invented percentage
        (
            "key_wins__0__detail",
            "We received 12 more tickets than last week.",
            "12",
        ),  # 46 - 34 computed by LLM
        (
            "operational_bottlenecks__0__detail",
            "Late deliveries rose 166.7%.",
            "166.7",
        ),  # pct not in snapshot
        ("data_caveats", ["About 60% of tickets are delivery-related."], "60"),
        ("recommended_actions__0__expected_impact", "Cut breaches by 50%.", "50"),  # predicted number
    ],
)
def test_hallucinated_numbers_are_rejected(path, text, bad):
    g = check_grounding(brief(**{path: text}), SNAP)
    assert not g.passed
    assert any(i.type == "ungrounded_number" and i.value == bad for i in g.issues), g.as_dicts()


def test_formatting_variants_are_accepted():
    text = "Volume up 35% (rounded), resolution down 21.3 percent (i.e. −21.3%), a 4-hour SLA, 1 week window."
    g = check_grounding(brief(headline=text[:200].replace(", 1 week window", "")), SNAP)
    assert g.passed, g.as_dicts()


def test_identifiers_and_ordinals_are_not_numbers():
    assert extract_numbers("ALX-02 and CAI-01 handled TKT-001082 / ORD-551203; 3rd week; 24/7") == []
    assert extract_numbers("SLA fell 20.3 pp to 73.8% over 14.8h; 1,250 total") == [20.3, 73.8, 14.8, 1250.0]


def test_unknown_evidence_keys_and_tags_are_rejected():
    b = brief(
        key_wins__0__evidence_metric_keys=["kpis.first_contact_resolution"],
        root_cause_patterns__0__supporting_issue_tags=["router_fault"],
    )
    types = {(i.type, i.value) for i in check_grounding(b, SNAP).issues}
    assert ("unknown_metric_key", "kpis.first_contact_resolution") in types
    assert ("unknown_issue_tag", "router_fault") in types


def test_snapshot_index_paths():
    keys, numbers = snapshot_index(SNAP)
    assert {
        "kpis",
        "kpis.total_tickets",
        "kpis.total_tickets.current",
        "top_issues.late_delivery.top_branches.ALX-02",
    } <= keys
    assert {46.0, 35.3, -21.3, 5.0, 2026.0, 22.0} <= numbers  # label digits are part of the snapshot


def test_schema_requires_three_ranked_actions():
    with pytest.raises(ValueError):
        brief(recommended_actions__2__rank=2)


# ───────────────────────────── brief service (DB) ─────────────────────────────
class ScriptedClient:
    provider, model = "anthropic", "claude-test"

    def __init__(self, *script):
        self.script, self.requests = list(script), []

    async def structured_call(self, request, schema):
        self.requests.append(request)
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return validate_payload(
            schema, item, CallMeta(model=self.model, latency_ms=40, input_tokens=2500, output_tokens=900)
        )


@pytest_asyncio.fixture(scope="module", loop_scope="session")
async def seeded():
    reset_database()
    from app.db.session import get_sessionmaker
    from app.seed import build_dataset, persist_dataset
    from app.services.analytics_service import metrics_snapshot, resolve_window
    from app.services.brief_template import build_template_brief

    async with get_sessionmaker()() as s, s.begin():
        await persist_dataset(s, build_dataset(seed=42))
    async with get_sessionmaker()() as s:
        snap = await metrics_snapshot(s, resolve_window(None, 7))
    good = build_template_brief(snap).model_dump(mode="json")
    good["headline"] = good["headline"].replace("Ticket volume", "Overall ticket volume")
    good["data_caveats"] = ["Narrative written by the LLM from the SQL snapshot."]
    bad = copy.deepcopy(good)
    bad["headline"] = "Volume exploded by 999.9% and SLA compliance collapsed to 12.5%."
    return {"good": good, "bad": bad}


async def generate(client, **kw):
    from app.db.session import get_sessionmaker
    from app.services.brief_service import BriefService

    async with get_sessionmaker()() as s:
        return await BriefService(client).generate(s, force_regenerate=kw.pop("force", True), **kw)


async def llm_rows(brief_id):
    from app.db.session import get_sessionmaker
    from app.models import LlmCall, Notification

    async with get_sessionmaker()() as s:
        calls = (
            (await s.execute(select(LlmCall).where(LlmCall.brief_id == brief_id).order_by(LlmCall.attempt)))
            .scalars()
            .all()
        )
        ready = (
            await s.execute(
                select(func.count())
                .select_from(Notification)
                .where(Notification.brief_id == brief_id, Notification.type == "brief_ready")
            )
        ).scalar_one()
    return [c.status for c in calls], ready


@requires_db
@session_loop
async def test_grounded_llm_brief_is_stored(seeded):
    client = ScriptedClient(seeded["good"])
    out = await generate(client)
    r = out.record
    assert (r.source, r.grounding_passed, r.model, out.cached) == ("llm", True, "claude-test", False)
    assert r.brief["headline"].startswith("Overall ticket volume")
    assert r.metrics_snapshot["kpis"]["total_tickets"]["current"] is not None
    assert await llm_rows(r.id) == (["success"], 1)
    req = client.requests[0]
    assert req.tool_name == "record_executive_brief" and "<metrics_snapshot>" in req.user
    assert "No-Math" in req.system


@requires_db
@session_loop
async def test_hallucination_triggers_repair_then_passes(seeded):
    client = ScriptedClient(seeded["bad"], seeded["good"])
    out = await generate(client)
    assert (out.record.source, out.record.grounding_passed) == ("llm", True)
    assert (await llm_rows(out.record.id))[0] == ["validation_error", "success"]
    repair = client.requests[1].user
    assert "previous_attempt_rejected" in repair and "ungrounded_number" in repair and "999.9" in repair


@requires_db
@session_loop
async def test_two_hallucinations_fall_back_to_template(seeded):
    out = await generate(ScriptedClient(seeded["bad"], seeded["bad"]))
    r = out.record
    assert (r.source, r.grounding_passed, r.model) == ("template_fallback", True, "deterministic-template-v1")
    assert out.fallback_reason == "ungrounded_after_repair"
    assert (await llm_rows(r.id))[0] == ["validation_error", "validation_error"]
    assert check_grounding(ExecutiveBrief.model_validate(r.brief), r.metrics_snapshot).passed


@requires_db
@session_loop
async def test_flag_policy_stores_ungrounded_llm_brief(seeded):
    from app.config import get_settings
    from app.db.session import get_sessionmaker
    from app.services.brief_service import BriefService

    settings = get_settings().model_copy(update={"brief_ungrounded_policy": "flag"})
    async with get_sessionmaker()() as s:
        out = await BriefService(ScriptedClient(seeded["bad"], seeded["bad"]), settings).generate(
            s, force_regenerate=True
        )
    r = out.record
    assert (r.source, r.grounding_passed) == ("llm", False)
    assert {i["value"] for i in r.grounding_issues} >= {"999.9", "12.5"}


@requires_db
@session_loop
async def test_schema_error_then_api_outage(seeded):
    broken = dict(
        seeded["good"], recommended_actions=seeded["good"]["recommended_actions"][:2]
    )  # only 2 actions
    out = await generate(ScriptedClient(broken, seeded["good"]))
    assert out.record.source == "llm" and (await llm_rows(out.record.id))[0] == [
        "validation_error",
        "success",
    ]

    out = await generate(ScriptedClient(LLMAPIError("529 overloaded")))
    assert out.record.source == "template_fallback" and out.fallback_reason == "llm_api_error"
    assert (await llm_rows(out.record.id))[0] == ["api_error"]


@requires_db
@session_loop
async def test_mock_mode_uses_template_and_cache(seeded):
    from app.llm.mock_client import MockLLMClient

    first = await generate(MockLLMClient())
    assert first.record.source == "template_fallback" and first.record.grounding_passed
    assert first.fallback_reason == "offline_mode" and (await llm_rows(first.record.id)) == ([], 1)
    cached = await generate(MockLLMClient(), force=False)
    assert cached.cached and cached.record.id == first.record.id
    fresh = await generate(MockLLMClient(), force=True)
    assert not fresh.cached and fresh.record.id != first.record.id


# ── attribution: numbers must sit next to the metric they belong to ──
ATTR_SNAP = copy.deepcopy(SNAP)
ATTR_SNAP["by_category"] = {
    "Delivery/Logistics": {"current": 18, "prior": 5, "wow_change_pct": 260.0, "share_pct": 39.1}
}
ATTR_SNAP["top_issues"]["late_delivery"]["label_en"] = "Late delivery"


def _attr_issues(headline: str) -> list[dict]:
    return [
        i for i in check_grounding(brief(headline=headline), ATTR_SNAP).as_dicts() if i["field"] == "headline"
    ]


@pytest.mark.parametrize(
    ("headline", "bad"),
    [
        # The real-world miss: company totals (35.3%, 46) pinned on one category.
        (
            "Delivery/Logistics volume rose 35.3% to 46 tickets, and SLA compliance fell to 73.8%.",
            {"35.3", "46"},
        ),
        ("ALX-02 (Smouha) handled 46 tickets this week.", {"46"}),
        ("Late delivery rose to 46 tickets.", {"46"}),
    ],
)
def test_company_numbers_pinned_on_an_entity_are_rejected(headline, bad):
    issues = _attr_issues(headline)
    assert {i["value"] for i in issues} == bad
    assert all(i["type"] == "misattributed_number" for i in issues)


@pytest.mark.parametrize(
    "headline",
    [
        "Ticket volume rose 35.3% to 46, driven by Delivery/Logistics, which rose 260.0% to 18.",
        "Delivery/Logistics rose to 18 from 5 and is 39.1% of volume, led by late delivery at 8.",
        "Late delivery went from 3 to 8 tickets, with 5 at ALX-02 (Smouha).",
        "ALX-02 (Smouha) has 2 breached tickets against 46 tickets company-wide.",
        "Late delivery rose to 8 tickets this week vs 3 last week over the 7-day window.",
        # Live false positive in v1.2.0: the KPI is named right next to its number.
        "Ticket volume rose 35.3% to 46, driven by Delivery/Logistics and a drop in SLA compliance to 73.8%.",
        "Delivery/Logistics drove the rise while resolution time improved to 14.8h.",
    ],
)
def test_correctly_attributed_numbers_pass(headline):
    assert _attr_issues(headline) == []


def test_misattribution_is_sent_back_in_the_repair_prompt():
    from app.llm.prompts import brief_repair_suffix

    issues = _attr_issues("Delivery/Logistics volume rose 35.3% to 46 tickets.")
    suffix = brief_repair_suffix({"headline": "x"}, issues)
    assert "misattributed_number" in suffix and "Delivery/Logistics" in suffix
