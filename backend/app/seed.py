"""Demo data seeder.

Generates ~80 realistic, bilingual (EN/AR) operational tickets spread over the past 14 days,
relative to "now", so the dashboard and week-over-week comparisons work immediately.

Design:
  * ``build_dataset()`` is a pure, deterministic function (fixed RNG seed) — unit-testable
    without a database.
  * ``persist_dataset()`` writes it in one transaction guarded by a PostgreSQL advisory lock,
    so concurrent API replicas can't double-seed.
  * Seeded tickets are pre-classified (``triage_source='seed'``): no LLM calls at startup.

The data encodes a deliberate week-over-week story for the executive brief to find:
  * Current week: a delivery/logistics spike concentrated at ALX-02 (Smouha), plus a cluster
    of Critical fiber outages around CAI-01 (Nasr City) ~2 days ago.
  * Prior week: billing issues (double charges) dominated and have since dropped.

Usage:
    python -m app.seed            # seed only if the tickets table is empty
    python -m app.seed --force    # wipe ticket data and regenerate relative to now
    python -m app.seed --dry-run  # print the summary without touching the database
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import sys
import uuid
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.core.taxonomy import CURRENCY_AR, raw_branches, raw_issue_catalog
from app.db.session import dispose_engine, get_sessionmaker
from app.logging_config import configure_logging, get_logger
from app.models import Branch, Customer, Notification, Ticket, TicketEvent
from app.schemas.enums import (
    Category,
    Channel,
    Confidence,
    Department,
    NotificationStatus,
    NotificationTarget,
    NotificationType,
    Priority,
    Sentiment,
    TicketEventType,
    TicketStatus,
    TriageSource,
)

log = get_logger("seed")

FIXTURES = Path(__file__).parent / "seed_fixtures"
SEED_LOCK_KEY = 726_001  # arbitrary, stable advisory-lock key
TICKET_NUMBER_START = 1001

# Must mirror the sla_policies rows created by migration 0001.
SLA_RESOLUTION_HOURS = {"Critical": 4, "High": 8, "Medium": 24, "Low": 72}
SLA_FIRST_RESPONSE_MIN = {"Critical": 15, "High": 60, "Medium": 240, "Low": 480}

AMOUNT_RANGE = {"EGP": (150, 2400), "SAR": (45, 620), "AED": (45, 620)}
P_ARABIC = {"EG": 0.55, "SA": 0.5, "AE": 0.2}
P_REPEAT_CUSTOMER = 0.18

# How many tickets of each issue per week. Week 0 = last 7 days, week 1 = the 7 days before.
WEEK_PLAN: dict[int, dict[str, int]] = {
    1: {  # prior week — 34 tickets, billing-heavy
        "double_charge": 5,
        "incorrect_bill": 3,
        "recharge_not_applied": 3,
        "refund_delay": 2,
        "late_delivery": 3,
        "courier_unreachable": 1,
        "damaged_package": 1,
        "fiber_outage": 1,
        "slow_internet": 3,
        "sim_activation_failure": 2,
        "app_login_failure": 1,
        "long_branch_wait": 2,
        "staff_conduct": 1,
        "technician_no_show": 1,
        "pos_system_down": 1,
        "plan_inquiry": 2,
        "positive_feedback": 1,
        "contract_cancellation_request": 1,
    },
    0: {  # current week — 46 tickets, delivery spike + outage cluster
        "double_charge": 1,
        "incorrect_bill": 2,
        "recharge_not_applied": 1,
        "unexpected_roaming_charge": 1,
        "refund_delay": 1,
        "late_delivery": 8,
        "courier_unreachable": 4,
        "wrong_item_delivered": 2,
        "damaged_package": 2,
        "failed_delivery_attempt": 2,
        "fiber_outage": 4,
        "slow_internet": 3,
        "no_signal": 2,
        "router_fault": 1,
        "sim_activation_failure": 1,
        "long_branch_wait": 2,
        "technician_no_show": 2,
        "branch_closed_unexpectedly": 1,
        "staff_conduct": 1,
        "plan_inquiry": 2,
        "positive_feedback": 2,
        "contract_cancellation_request": 1,
    },
}

DELIVERY_HOTSPOT_BRANCH = "ALX-02"
OUTAGE_CLUSTER_BRANCH = "CAI-01"


# ───────────────────────────── data containers ─────────────────────────────
@dataclass
class SeedCustomer:
    id: uuid.UUID
    external_ref: str
    name: str
    email: str | None
    phone: str
    preferred_language: str
    country_code: str
    branch_code: str
    created_at: datetime


@dataclass
class SeedEvent:
    event_type: str
    created_at: datetime
    from_status: str | None = None
    to_status: str | None = None
    actor: str = "system"
    note: str | None = None


@dataclass
class SeedNotification:
    type: str
    created_at: datetime
    sent_at: datetime
    payload: dict[str, Any]
    target: str = NotificationTarget.LOG.value
    status: str = NotificationStatus.SENT.value
    attempts: int = 1


@dataclass
class SeedTicket:
    id: uuid.UUID
    ticket_number: str
    week: int
    channel: str
    branch_code: str
    customer: SeedCustomer
    raw_text: str
    language: str
    category: str
    priority: str
    sentiment: str
    issue_tag: str
    department_code: str
    short_summary_en: str
    short_summary_localized: str
    suggested_action: str
    suggested_reply: str
    entities: dict[str, Any]
    triage_confidence: str
    requires_human_review: bool
    status: str
    created_at: datetime
    first_response_at: datetime | None
    sla_deadline: datetime
    resolved_at: datetime | None
    sla_breached_at: datetime | None
    updated_at: datetime
    events: list[SeedEvent] = field(default_factory=list)
    notifications: list[SeedNotification] = field(default_factory=list)

    @property
    def breached(self) -> bool:
        return self.sla_breached_at is not None


@dataclass
class SeedDataset:
    now: datetime
    branches: list[dict[str, Any]]
    customers: list[SeedCustomer]
    tickets: list[SeedTicket]

    def summary(self) -> dict[str, Any]:
        def week_stats(week: int) -> dict[str, Any]:
            ts = [t for t in self.tickets if t.week == week]
            return {
                "tickets": len(ts),
                "by_category": dict(Counter(t.category for t in ts).most_common()),
                "by_priority": dict(Counter(t.priority for t in ts).most_common()),
                "arabic": sum(t.language == "ar" for t in ts),
                "open": sum(t.status in ("open", "in_progress") for t in ts),
                "sla_breached": sum(t.breached for t in ts),
            }

        return {
            "now": self.now.isoformat(),
            "total_tickets": len(self.tickets),
            "customers": len(self.customers),
            "arabic_share_pct": round(
                100 * sum(t.language == "ar" for t in self.tickets) / len(self.tickets), 1
            ),
            "by_status": dict(Counter(t.status for t in self.tickets)),
            "by_channel": dict(Counter(t.channel for t in self.tickets)),
            "by_branch": dict(Counter(t.branch_code for t in self.tickets).most_common()),
            "sla_breached_total": sum(t.breached for t in self.tickets),
            "current_week": week_stats(0),
            "prior_week": week_stats(1),
        }


# ───────────────────────────── fixture loading ─────────────────────────────
def _load(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class _SafeDict(dict):
    """str.format_map helper that leaves unknown placeholders intact instead of raising."""

    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


def _fmt(template: str, ctx: dict[str, Any]) -> str:
    return template.format_map(_SafeDict(ctx))


def _weighted(rng: random.Random, weights: dict[str, float]) -> str:
    keys = list(weights)
    return rng.choices(keys, weights=[weights[k] for k in keys], k=1)[0]


# ───────────────────────────── dataset builder ─────────────────────────────
class _Builder:
    def __init__(self, now: datetime, seed: int) -> None:
        self.now = now
        self.rng = random.Random(seed)
        self.branches: list[dict[str, Any]] = raw_branches()
        self.branch_by_code = {b["code"]: b for b in self.branches}
        self.catalog: dict[str, dict[str, Any]] = raw_issue_catalog()
        self.templates_en: list[dict[str, Any]] = _load("templates_en.json")
        self.templates_ar: list[dict[str, Any]] = _load("templates_ar.json")
        names = _load("customers.json")
        self.names: dict[str, list[list[str | None]]] = {
            k: v for k, v in names.items() if not k.startswith("_")
        }
        self.customers: list[SeedCustomer] = []
        self._used_refs: set[str] = set()
        self._validate_fixtures()

    # -- fixture integrity -------------------------------------------------
    def _validate_fixtures(self) -> None:
        cats, depts = {c.value for c in Category}, {d.value for d in Department}
        prios, sents = {p.value for p in Priority}, {s.value for s in Sentiment}
        for tag, item in self.catalog.items():
            assert item["category"] in cats, f"{tag}: bad category"
            assert item["department"] in depts, f"{tag}: bad department"
            assert set(item["priority_weights"]) <= prios, f"{tag}: bad priority"
        planned = {tag for plan in WEEK_PLAN.values() for tag in plan}
        for tag in planned:
            assert any(t["issue_tag"] == tag for t in self.templates_en), f"{tag}: no EN template"
            assert any(t["issue_tag"] == tag for t in self.templates_ar), f"{tag}: no AR template"
        for t in self.templates_en + self.templates_ar:
            assert t["issue_tag"] in self.catalog, f"unknown issue_tag {t['issue_tag']}"
            assert t["sentiment"] in sents, f"bad sentiment in {t['issue_tag']}"
        for week, plan in WEEK_PLAN.items():
            for tag in plan:
                assert tag in self.catalog, f"WEEK_PLAN[{week}] references unknown tag {tag}"

    # -- helpers -----------------------------------------------------------
    def _uuid(self) -> uuid.UUID:
        return uuid.UUID(int=self.rng.getrandbits(128), version=4)

    def _ref(self, prefix: str, digits: int) -> str:
        while True:
            ref = f"{prefix}{self.rng.randrange(10 ** (digits - 1), 10**digits)}"
            if ref not in self._used_refs:
                self._used_refs.add(ref)
                return ref

    def _phone(self, country: str) -> str:
        r = self.rng
        if country == "EG":
            return f"+201{r.choice('0125')}{r.randrange(10**7, 10**8)}"
        if country == "SA":
            return f"+9665{r.randrange(10**7, 10**8)}"
        return f"+9715{r.choice('02456')}{r.randrange(10**6, 10**7)}"

    def _pick_branch(self, week: int, tag: str) -> dict[str, Any]:
        category = self.catalog[tag]["category"]
        if week == 0 and tag == "fiber_outage":
            code = OUTAGE_CLUSTER_BRANCH if self.rng.random() < 0.75 else "GIZ-01"
            return self.branch_by_code[code]
        if week == 0 and category == Category.DELIVERY_LOGISTICS.value and self.rng.random() < 0.6:
            return self.branch_by_code[DELIVERY_HOTSPOT_BRANCH]
        weights = {"CAI-01": 1.4, "GIZ-01": 1.0, "ALX-02": 1.0, "RUH-01": 1.2, "JED-01": 0.9, "DXB-01": 0.9}
        return self.branch_by_code[_weighted(self.rng, weights)]

    def _pick_customer(self, branch: dict[str, Any], created_at: datetime, want_lang: str) -> SeedCustomer:
        existing = [c for c in self.customers if c.branch_code == branch["code"]]
        if existing and self.rng.random() < P_REPEAT_CUSTOMER:
            return self.rng.choice(existing)

        country = branch["country_code"]
        pool = self.names[country]
        if want_lang == "ar":
            pool = [n for n in pool if n[1]] or pool
        latin, arabic = self.rng.choice(pool)
        lang = want_lang if (want_lang == "en" or arabic) else "en"
        first, last = latin.split(" ", 1)  # type: ignore[union-attr]
        email_local = f"{first}.{last}".lower().replace("-", "").replace(" ", "")
        cust = SeedCustomer(
            id=self._uuid(),
            external_ref=self._ref("CUST-", 5),
            name=arabic if lang == "ar" and arabic else latin,  # type: ignore[arg-type]
            email=f"{email_local}{self.rng.randrange(10, 99)}@example.com"
            if self.rng.random() < 0.8
            else None,
            phone=self._phone(country),
            preferred_language=lang,
            country_code=country,
            branch_code=branch["code"],
            created_at=created_at - timedelta(days=self.rng.randrange(30, 900)),
        )
        self.customers.append(cust)
        return cust

    def _created_at(self, week: int, tag: str, branch: dict[str, Any]) -> datetime:
        if week == 0 and tag == "fiber_outage":
            # One incident ~2 days ago: reports arrive within a ~5-hour burst.
            incident_start = self.now - timedelta(days=2, hours=7)
            return incident_start + timedelta(minutes=self.rng.uniform(0, 300))

        tz = ZoneInfo(branch["tz"])
        for _ in range(50):
            day_offset = self.rng.uniform(week * 7, week * 7 + 7)
            day = (self.now - timedelta(days=day_offset)).astimezone(tz)
            local_hour = _weighted(self.rng, {str(h): w for h, w in _HOUR_WEIGHTS.items()})
            candidate = day.replace(
                hour=int(local_hour),
                minute=self.rng.randrange(60),
                second=self.rng.randrange(60),
                microsecond=0,
            ).astimezone(UTC)
            lo = self.now - timedelta(days=week * 7 + 7)
            hi = self.now - timedelta(days=week * 7) - (timedelta(minutes=20) if week == 0 else timedelta(0))
            if lo <= candidate < hi:
                return candidate
        return self.now - timedelta(
            days=week * 7 + 3.5
        )  # pragma: no cover - fallback, practically unreachable

    def _breach_probability(self, week: int, tag: str, branch_code: str) -> float:
        category = self.catalog[tag]["category"]
        if week == 0 and tag == "fiber_outage":
            return 0.6
        if (
            week == 0
            and category == Category.DELIVERY_LOGISTICS.value
            and branch_code == DELIVERY_HOTSPOT_BRANCH
        ):
            return 0.40
        return 0.17 if week == 0 else 0.10

    def _template(self, tag: str, lang: str, country: str) -> tuple[dict[str, Any], str]:
        if lang == "ar":
            options = [t for t in self.templates_ar if t["issue_tag"] == tag]
            # Egyptian-dialect templates only for Egyptian branches; Gulf branches get MSA.
            if country != "EG":
                options = [t for t in options if t.get("dialect") == "msa"]
            if options:
                return self.rng.choice(options), "ar"
        return self.rng.choice([t for t in self.templates_en if t["issue_tag"] == tag]), "en"

    # -- one ticket --------------------------------------------------------
    def _ticket(self, week: int, tag: str) -> SeedTicket:
        r = self.rng
        item = self.catalog[tag]
        branch = self._pick_branch(week, tag)
        country, currency = branch["country_code"], branch["currency"]
        created_at = self._created_at(week, tag, branch)

        want_lang = "ar" if r.random() < P_ARABIC[country] else "en"
        customer = self._pick_customer(branch, created_at, want_lang)
        template, lang = self._template(tag, customer.preferred_language, country)

        area_en, area_ar = r.choice(branch["areas"])
        amount = r.randrange(*AMOUNT_RANGE[currency]) // 5 * 5
        first_name = customer.name.split(" ")[0]
        ctx = {
            "area": area_en,
            "area_ar": area_ar,
            "store": branch["name"],
            "store_ar": branch["name_ar"],
            "currency": currency,
            "currency_ar": CURRENCY_AR[currency],
            "amount": amount,
            "order_id": f"ORD-{r.randrange(100000, 999999)}",
            "account": f"ACC-{r.randrange(1000000, 9999999)}",
            "days": r.randrange(3, 9),
            "hours": r.randrange(3, 10),
            "first_name": first_name,
        }
        raw_text = _fmt(template["text"], ctx)
        if lang == "ar":
            summary_en = _fmt(template["summary_en"], ctx)
            summary_loc = _fmt(template["summary_ar"], ctx)
            reply = _fmt(item["reply_ar"], ctx)
        else:
            summary_en = summary_loc = _fmt(template["summary"], ctx)
            reply = _fmt(item["reply_en"], ctx)

        # Priority (the outage cluster is unambiguously Critical).
        priority = (
            "Critical" if (week == 0 and tag == "fiber_outage") else _weighted(r, item["priority_weights"])
        )

        channel = template.get("channel") or _weighted(
            r,
            {"whatsapp": 0.55, "web": 0.25, "email": 0.2}
            if lang == "ar"
            else {"web": 0.4, "email": 0.35, "whatsapp": 0.25},
        )

        uses = template["text"] + template.get("summary", "") + template.get("summary_en", "")
        entities = {
            "account_or_customer_id": ctx["account"] if "{account}" in uses else customer.external_ref,
            "order_or_reference_id": ctx["order_id"] if "{order_id}" in uses else None,
            "location_mentioned": (
                area_en if "{area" in uses else branch["name"] if "{store" in uses else None
            ),
            "product_or_service": item.get("product"),
            "monetary_amounts_mentioned": [f"{currency} {amount}"] if "{amount}" in uses else [],
            "dates_mentioned": [],
        }

        confidence = _weighted(r, {"high": 0.8, "medium": 0.17, "low": 0.03})
        requires_review = bool(item.get("requires_human_review")) or confidence == Confidence.LOW.value

        ticket = SeedTicket(
            id=self._uuid(),
            ticket_number="",
            week=week,
            channel=channel,
            branch_code=branch["code"],
            customer=customer,
            raw_text=raw_text,
            language=lang,
            category=item["category"],
            priority=priority,
            sentiment=template["sentiment"],
            issue_tag=tag,
            department_code=item["department"],
            short_summary_en=summary_en,
            short_summary_localized=summary_loc,
            suggested_action=_fmt(item["suggested_action"], ctx),
            suggested_reply=reply,
            entities=entities,
            triage_confidence=confidence,
            requires_human_review=requires_review,
            status=TicketStatus.OPEN.value,
            created_at=created_at,
            first_response_at=None,
            sla_deadline=created_at + timedelta(hours=SLA_RESOLUTION_HOURS[priority]),
            resolved_at=None,
            sla_breached_at=None,
            updated_at=created_at,
        )
        self._simulate_lifecycle(ticket)
        return ticket

    # -- lifecycle simulation ---------------------------------------------
    def _simulate_lifecycle(self, t: SeedTicket) -> None:
        r, now = self.rng, self.now
        sla_h = SLA_RESOLUTION_HOURS[t.priority]
        breach_intent = r.random() < self._breach_probability(t.week, t.issue_tag, t.branch_code)
        res_hours = sla_h * (r.uniform(1.15, 2.6) if breach_intent else r.uniform(0.15, 0.9))
        planned_resolution = t.created_at + timedelta(hours=res_hours)

        fr_minutes = SLA_FIRST_RESPONSE_MIN[t.priority] * r.uniform(0.2, 1.4)
        first_response = t.created_at + timedelta(minutes=fr_minutes)

        if planned_resolution <= now:
            t.resolved_at = planned_resolution
            t.first_response_at = min(first_response, planned_resolution)
        elif first_response <= now:
            t.first_response_at = first_response

        # SLA breach: either resolved late, or still open past the deadline.
        if t.sla_deadline <= now and (t.resolved_at is None or t.resolved_at > t.sla_deadline):
            t.sla_breached_at = min(t.sla_deadline + timedelta(minutes=r.uniform(0.5, 5)), now)

        # Final status
        if t.resolved_at is not None:
            close_at = t.resolved_at + timedelta(hours=r.uniform(24, 72))
            t.status = (
                TicketStatus.CLOSED.value
                if (close_at <= now and r.random() < 0.5)
                else TicketStatus.RESOLVED.value
            )
        else:
            close_at = None
            t.status = (
                TicketStatus.IN_PROGRESS.value
                if t.first_response_at is not None and r.random() < 0.7
                else TicketStatus.OPEN.value
            )

        # Event history
        ev = t.events
        ev.append(
            SeedEvent(
                TicketEventType.CREATED.value, t.created_at, to_status="open", actor=f"channel:{t.channel}"
            )
        )
        ev.append(
            SeedEvent(
                TicketEventType.TRIAGED.value,
                t.created_at + timedelta(seconds=r.uniform(2, 6)),
                actor="ai-triage",
                note=f"{t.category} / {t.priority} / {t.issue_tag}",
            )
        )
        if t.priority == Priority.CRITICAL.value:
            esc_at = t.created_at + timedelta(seconds=r.uniform(6, 15))
            ev.append(
                SeedEvent(
                    TicketEventType.ESCALATED.value,
                    esc_at,
                    actor="escalation-service",
                    note=f"Critical alert sent to {t.department_code}",
                )
            )
            t.notifications.append(
                SeedNotification(
                    type=NotificationType.CRITICAL_ESCALATION.value,
                    created_at=esc_at,
                    sent_at=esc_at + timedelta(seconds=r.uniform(5, 30)),
                    payload=self._alert_payload(t, "critical_escalation"),
                )
            )

        prev = "open"
        moved_to_progress = t.first_response_at is not None and (
            t.status == TicketStatus.IN_PROGRESS.value or t.resolved_at is not None
        )
        if moved_to_progress:
            ev.append(
                SeedEvent(
                    TicketEventType.STATUS_CHANGED.value,
                    t.first_response_at,  # type: ignore[arg-type]
                    from_status="open",
                    to_status="in_progress",
                    actor="agent",
                )
            )
            prev = "in_progress"
        if t.sla_breached_at is not None:
            ev.append(
                SeedEvent(
                    TicketEventType.SLA_BREACHED.value,
                    t.sla_breached_at,
                    actor="sla-sweeper",
                    note=f"Exceeded {sla_h}h resolution SLA",
                )
            )
            t.notifications.append(
                SeedNotification(
                    type=NotificationType.SLA_BREACH.value,
                    created_at=t.sla_breached_at,
                    sent_at=t.sla_breached_at + timedelta(seconds=r.uniform(5, 30)),
                    payload=self._alert_payload(t, "sla_breach"),
                )
            )
        if t.resolved_at is not None:
            ev.append(
                SeedEvent(
                    TicketEventType.STATUS_CHANGED.value,
                    t.resolved_at,
                    from_status=prev,
                    to_status="resolved",
                    actor="agent",
                )
            )
            if t.status == TicketStatus.CLOSED.value and close_at is not None:
                ev.append(
                    SeedEvent(
                        TicketEventType.STATUS_CHANGED.value,
                        close_at,
                        from_status="resolved",
                        to_status="closed",
                        actor="system",
                        note="Auto-closed after customer confirmation window",
                    )
                )
        ev.sort(key=lambda e: e.created_at)
        t.updated_at = ev[-1].created_at

    @staticmethod
    def _alert_payload(t: SeedTicket, kind: str) -> dict[str, Any]:
        return {
            "kind": kind,
            "ticket_id": str(t.id),
            "priority": t.priority,
            "category": t.category,
            "issue_tag": t.issue_tag,
            "branch_code": t.branch_code,
            "department": t.department_code,
            "summary": t.short_summary_en,
            "sla_deadline": t.sla_deadline.isoformat(),
        }

    # -- whole dataset -----------------------------------------------------
    def build(self) -> SeedDataset:
        tickets: list[SeedTicket] = []
        for week in sorted(WEEK_PLAN, reverse=True):  # older week first → older customers first
            for tag, count in WEEK_PLAN[week].items():
                tickets.extend(self._ticket(week, tag) for _ in range(count))

        tickets.sort(key=lambda t: t.created_at)
        for i, t in enumerate(tickets):
            t.ticket_number = f"TKT-{TICKET_NUMBER_START + i:06d}"
            for n in t.notifications:
                n.payload["ticket_number"] = t.ticket_number
        return SeedDataset(now=self.now, branches=self.branches, customers=self.customers, tickets=tickets)


# Local-time hour weights for when complaints arrive (peaks late morning and evening).
_HOUR_WEIGHTS = {
    7: 0.3,
    8: 0.6,
    9: 1.0,
    10: 1.3,
    11: 1.4,
    12: 1.3,
    13: 1.1,
    14: 1.0,
    15: 1.0,
    16: 1.1,
    17: 1.2,
    18: 1.3,
    19: 1.4,
    20: 1.4,
    21: 1.2,
    22: 0.9,
    23: 0.5,
    0: 0.2,
}


def build_dataset(now: datetime | None = None, seed: int = 42) -> SeedDataset:
    now = (now or datetime.now(UTC)).astimezone(UTC).replace(microsecond=0)
    return _Builder(now, seed).build()


# ───────────────────────────── persistence ─────────────────────────────
async def _upsert_branches(session: AsyncSession, branches: list[dict[str, Any]]) -> dict[str, int]:
    rows = [
        {k: b[k] for k in ("code", "name", "name_ar", "city", "region", "country_code", "currency")}
        for b in branches
    ]
    stmt = pg_insert(Branch).values(rows)
    stmt = stmt.on_conflict_do_update(
        index_elements=[Branch.code],
        set_={c: stmt.excluded[c] for c in ("name", "name_ar", "city", "region", "country_code", "currency")},
    )
    await session.execute(stmt)
    result = await session.execute(select(Branch.code, Branch.id))
    return {code: bid for code, bid in result.all()}


async def _wipe_ticket_data(session: AsyncSession) -> None:
    await session.execute(
        text(
            "TRUNCATE ticket_events, notifications, llm_calls, executive_briefs, tickets, customers "
            "RESTART IDENTITY CASCADE"
        )
    )


async def persist_dataset(session: AsyncSession, ds: SeedDataset, *, force: bool = False) -> bool:
    """Write the dataset. Returns False if skipped because data already exists."""
    await session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": SEED_LOCK_KEY})

    branch_ids = await _upsert_branches(session, ds.branches)

    existing = (await session.execute(select(func.count()).select_from(Ticket))).scalar_one()
    if existing and not force:
        log.info("seed.skipped", reason="tickets table not empty", existing_tickets=existing)
        return False
    if force:
        await _wipe_ticket_data(session)

    session.add_all(
        Customer(
            id=c.id,
            external_ref=c.external_ref,
            name=c.name,
            email=c.email,
            phone=c.phone,
            preferred_language=c.preferred_language,
            created_at=c.created_at,
        )
        for c in ds.customers
    )
    await session.flush()

    for t in ds.tickets:
        session.add(
            Ticket(
                id=t.id,
                ticket_number=t.ticket_number,
                channel=t.channel,
                customer_id=t.customer.id,
                branch_id=branch_ids[t.branch_code],
                raw_text=t.raw_text,
                language=t.language,
                category=t.category,
                priority=t.priority,
                sentiment=t.sentiment,
                issue_tag=t.issue_tag,
                department_code=t.department_code,
                short_summary_en=t.short_summary_en,
                short_summary_localized=t.short_summary_localized,
                suggested_action=t.suggested_action,
                suggested_reply=t.suggested_reply,
                entities=t.entities,
                triage_source=TriageSource.SEED.value,
                triage_confidence=t.triage_confidence,
                requires_human_review=t.requires_human_review,
                status=t.status,
                created_at=t.created_at,
                first_response_at=t.first_response_at,
                sla_deadline=t.sla_deadline,
                resolved_at=t.resolved_at,
                sla_breached_at=t.sla_breached_at,
                updated_at=t.updated_at,
            )
        )
    await session.flush()

    session.add_all(
        TicketEvent(
            ticket_id=t.id,
            event_type=e.event_type,
            from_status=e.from_status,
            to_status=e.to_status,
            actor=e.actor,
            note=e.note,
            created_at=e.created_at,
        )
        for t in ds.tickets
        for e in t.events
    )
    session.add_all(
        Notification(
            type=n.type,
            ticket_id=t.id,
            target=n.target,
            payload=n.payload,
            status=n.status,
            attempts=n.attempts,
            created_at=n.created_at,
            sent_at=n.sent_at,
        )
        for t in ds.tickets
        for n in t.notifications
    )

    # Continue live ticket numbers after the seeded ones.
    last_number = TICKET_NUMBER_START + len(ds.tickets) - 1
    await session.execute(text("SELECT setval('ticket_number_seq', :n, true)"), {"n": last_number})
    return True


async def run(force: bool = False, dry_run: bool = False) -> int:
    settings = get_settings()
    ds = build_dataset(seed=settings.seed_random_seed)
    summary = ds.summary()
    if dry_run:
        print(json.dumps(summary, indent=2, ensure_ascii=False))
        return 0
    try:
        async with get_sessionmaker()() as session, session.begin():
            seeded = await persist_dataset(session, ds, force=force)
        if seeded:
            log.info("seed.completed", **{k: v for k, v in summary.items() if k != "now"})
        return 0
    except Exception:
        log.exception("seed.failed")
        return 1
    finally:
        await dispose_engine()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Seed demo operational tickets.")
    parser.add_argument("--force", action="store_true", help="wipe ticket data and reseed relative to now")
    parser.add_argument("--dry-run", action="store_true", help="print dataset summary only")
    args = parser.parse_args(argv)
    s = get_settings()
    configure_logging(s.log_level, s.log_format)
    return asyncio.run(run(force=args.force, dry_run=args.dry_run))


if __name__ == "__main__":
    sys.exit(main())

# Silence "unused" lint for enums referenced only for validation clarity.
_ = (Channel,)
