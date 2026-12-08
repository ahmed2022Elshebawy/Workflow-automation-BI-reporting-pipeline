"""Deterministic grounding guard for the executive brief.

Guarantees the "No LLM Math" rule at the output: every number written in the brief must already
exist in the metrics snapshot, and every cited evidence key / issue tag must be real.

Attribution check: a number can exist in the snapshot and still be pinned on the wrong thing
("Delivery/Logistics rose 35.3% to 46 tickets" when 46 / 35.3% are the company totals). So when a
clause names a category, issue theme or branch, its numbers must come from *that* entity's part of
the snapshot (or from the company KPIs when the clause explicitly says overall / total / company).
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any

from app.schemas.brief import ExecutiveBrief

# A number token that is NOT part of an identifier (ALX-02, TKT-001082, ORD-551203, 2026-11-22T…).
# Allowed trailing units: %, pp, h/hr/hrs/hours, x, and hyphenated '-hour'/'-day'/'-week'/'-point'.
# Any other trailing letter means the digits belong to a word or identifier, so they are ignored.
_NUM = re.compile(
    r"(?<![\w.\-/#])"  # not glued to a word, dot, dash, slash or '#'
    r"([-+−]?\d{1,3}(?:,\d{3})+(?:\.\d+)?|[-+−]?\d+(?:\.\d+)?)"
    r"(?=(?:\s?(?:%|pp|p\.p\.|hrs?|hours?|h|x)|-(?:hours?|hrs?|days?|weeks?|point))?(?![\w\-/]))",
    re.IGNORECASE,
)
_TOLERANCE = 0.051  # covers 1-decimal formatting of the same value

# Clause boundaries for the attribution check (a comma between digits is a thousands separator).
_CLAUSE_SPLIT = re.compile(
    r"[;:]|,(?!\d{3}\b)|(?<=[.!?])\s+|\s(?:while|whereas|but|versus|vs\.?|compared with|against)\s",
    re.IGNORECASE,
)
# Words that make a company-wide number legitimate inside a clause that also names an entity.
_OVERALL = re.compile(
    r"\b(overall|company|company-wide|total|all tickets|all branches|across the business"
    r"|organisation|organization)\b",
    re.IGNORECASE,
)
_ALWAYS_OK_SECTIONS = ("period", "sla_policy_hours")  # window length and SLA targets fit any clause

# Company KPIs named explicitly in a sentence ("...and SLA compliance fell to 74.4%"). Naming the KPI
# makes its numbers legitimate in that clause. Plain "volume"/"tickets" is deliberately NOT an alias:
# "Delivery/Logistics volume rose to 46" must still be caught when 46 is the company total.
_KPI_ALIASES: dict[str, tuple[str, ...]] = {
    "kpis.total_tickets": ("ticket volume", "total tickets", "total volume", "overall volume", "intake"),
    "kpis.open_backlog": ("open backlog", "backlog"),
    "kpis.resolved_tickets": ("resolved tickets", "resolutions", "resolved"),
    "kpis.avg_resolution_hours": ("resolution time", "time to resolve", "average resolution"),
    "kpis.sla_compliance_rate_pct": ("sla compliance", "compliance rate", "compliance"),
    "kpis.sla_breaches": ("sla breaches", "breaches", "breached"),
    "kpis.critical_tickets": ("critical tickets",),
    "sla_risk.open_breached": ("past sla", "past their sla", "open breached"),
    "sla_risk.due_next_4h": ("due within 4h", "due in the next 4 hours"),
    "sla_risk.oldest_open_hours": ("oldest open",),
    "sla_risk.open_needing_review": ("human review",),
}
_KPI_PREFIXES = ("kpis.", "sla_risk.")


@dataclass
class GroundingIssue:
    type: str  # ungrounded_number | misattributed_number | unknown_metric_key | unknown_issue_tag
    field: str
    value: str
    detail: str = ""

    def as_dict(self) -> dict[str, str]:
        return {"type": self.type, "field": self.field, "value": self.value, "detail": self.detail}


@dataclass
class GroundingResult:
    issues: list[GroundingIssue] = field(default_factory=list)
    numbers_checked: int = 0

    @property
    def passed(self) -> bool:
        return not self.issues

    def as_dicts(self) -> list[dict[str, str]]:
        return [i.as_dict() for i in self.issues]


def extract_numbers(text: str) -> list[float]:
    out = []
    for m in _NUM.finditer(text):
        raw = m.group(1).replace(",", "").replace("−", "-").lstrip("+")
        try:
            out.append(float(raw))
        except ValueError:  # pragma: no cover
            continue
    return out


def _walk(node: Any, path: str, keys: set[str], numbers: set[float]) -> None:
    if path:
        keys.add(path)
    if isinstance(node, dict):
        for k, v in node.items():
            _walk(v, f"{path}.{k}" if path else str(k), keys, numbers)
    elif isinstance(node, list):
        for v in node:
            _walk(v, path, keys, numbers)  # list items share the parent key
    elif isinstance(node, bool) or node is None:
        return
    elif isinstance(node, int | float):
        numbers.add(float(node))
    elif isinstance(node, str):
        numbers.update(extract_numbers(node))


def snapshot_index(snapshot: dict[str, Any]) -> tuple[set[str], set[float]]:
    """All dotted key paths (allowlist for evidence keys) and all numbers present in the snapshot."""
    keys: set[str] = set()
    numbers: set[float] = set()
    _walk(snapshot, "", keys, numbers)
    return keys, numbers


def _number_is_grounded(n: float, allowed: set[float]) -> bool:
    target = abs(n)
    for v in allowed:
        a = abs(v)
        if math.isclose(target, a, abs_tol=_TOLERANCE):
            return True
        # Integer rounding of a decimal value (35.3 → "35"), never the other way round.
        if target == int(target) and a != int(a) and round(a) == target:
            return True
    return False


def _text_fields(brief: ExecutiveBrief) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = [("headline", brief.headline)]
    for i, p in enumerate(brief.key_wins):
        out += [(f"key_wins[{i}].headline", p.headline), (f"key_wins[{i}].detail", p.detail)]
    for i, p in enumerate(brief.operational_bottlenecks):
        out += [
            (f"operational_bottlenecks[{i}].headline", p.headline),
            (f"operational_bottlenecks[{i}].detail", p.detail),
        ]
    for i, r in enumerate(brief.root_cause_patterns):
        out += [
            (f"root_cause_patterns[{i}].pattern", r.pattern),
            (f"root_cause_patterns[{i}].explanation", r.explanation),
        ]
    for i, a in enumerate(brief.recommended_actions):
        out += [
            (f"recommended_actions[{i}].action", a.action),
            (f"recommended_actions[{i}].rationale", a.rationale),
            (f"recommended_actions[{i}].expected_impact", a.expected_impact),
        ]
    for i, c in enumerate(brief.data_caveats):
        out.append((f"data_caveats[{i}]", c))
    return out


def _evidence(brief: ExecutiveBrief) -> list[tuple[str, list[str]]]:
    out = [
        (f"key_wins[{i}].evidence_metric_keys", p.evidence_metric_keys) for i, p in enumerate(brief.key_wins)
    ]
    out += [
        (f"operational_bottlenecks[{i}].evidence_metric_keys", p.evidence_metric_keys)
        for i, p in enumerate(brief.operational_bottlenecks)
    ]
    out += [
        (f"root_cause_patterns[{i}].evidence_metric_keys", r.evidence_metric_keys)
        for i, r in enumerate(brief.root_cause_patterns)
    ]
    out += [
        (f"recommended_actions[{i}].evidence_metric_keys", a.evidence_metric_keys)
        for i, a in enumerate(brief.recommended_actions)
    ]
    return out


# ───────────────────────────── attribution ─────────────────────────────
@dataclass
class _Entity:
    key: str  # e.g. "Delivery/Logistics", "late_delivery", "ALX-02"
    label: str  # how it reads in a sentence
    numbers: set[float]


def _numbers_of(node: Any) -> set[float]:
    nums: set[float] = set()
    _walk(node, "", set(), nums)
    return nums


def _nodes_named(node: Any, name: str, out: list[Any]) -> None:
    """Every value stored under a dict key equal to `name`, anywhere in the snapshot."""
    if isinstance(node, dict):
        for k, v in node.items():
            if k == name:
                out.append(v)
            _nodes_named(v, name, out)
    elif isinstance(node, list):
        for v in node:
            _nodes_named(v, name, out)


def _entities(snapshot: dict[str, Any]) -> list[tuple[re.Pattern[str], _Entity]]:
    """Patterns for every nameable entity, each mapped to the numbers that belong to it."""
    found: list[tuple[re.Pattern[str], _Entity]] = []

    def numbers_for(key: str) -> set[float]:
        nodes: list[Any] = []
        _nodes_named(snapshot, key, nodes)
        nums: set[float] = set()
        for n in nodes:
            nums |= _numbers_of(n)
        return nums

    def add(text: str, entity: _Entity, *, ignore_case: bool) -> None:
        if not text or len(text) < 3:
            return
        flags = re.IGNORECASE if ignore_case else 0
        found.append((re.compile(rf"(?<![\w/-]){re.escape(text)}(?![\w/-])", flags), entity))

    for cat in snapshot.get("by_category") or {}:
        # Case-sensitive: "General"/"Operations" as categories are capitalised names, not everyday words.
        add(cat, _Entity(cat, cat, numbers_for(cat)), ignore_case=False)
    for tag, row in (snapshot.get("top_issues") or {}).items():
        ent = _Entity(tag, (row or {}).get("label_en") or tag, numbers_for(tag))
        add(tag, ent, ignore_case=False)
        add((row or {}).get("label_en") or "", ent, ignore_case=True)
    for code, row in (snapshot.get("branch_hotspots") or {}).items():
        ent = _Entity(code, code, numbers_for(code))
        add(code, ent, ignore_case=False)
        add((row or {}).get("branch_name") or "", ent, ignore_case=False)
    for path, aliases in _KPI_ALIASES.items():
        section, _, key = path.partition(".")
        value = (snapshot.get(section) or {}).get(key)
        if value is None:
            continue
        ent = _Entity(path, aliases[0], _numbers_of(value))
        for alias in aliases:
            add(alias, ent, ignore_case=True)
    return found


def _mentions(clause: str, patterns: list[tuple[re.Pattern[str], _Entity]]) -> list[_Entity]:
    """Entities named in a clause; longest match wins where names overlap."""
    hits = []
    for pat, ent in patterns:
        hits += [(m.start(), m.end(), ent) for m in pat.finditer(clause)]
    hits.sort(key=lambda h: h[0] - h[1])  # longest first
    taken: list[tuple[int, int]] = []
    out: dict[str, _Entity] = {}
    for start, end, ent in hits:
        if any(start < e and end > s for s, e in taken):
            continue
        taken.append((start, end))
        out[ent.key] = ent
    return list(out.values())


def _check_attribution(
    path: str,
    text: str,
    patterns: list[tuple[re.Pattern[str], _Entity]],
    snapshot: dict[str, Any],
    global_numbers: set[float],
    result: GroundingResult,
) -> None:
    always_ok: set[float] = set()
    for section in _ALWAYS_OK_SECTIONS:
        always_ok |= _numbers_of(snapshot.get(section))
    kpi_numbers = _numbers_of(snapshot.get("kpis")) | _numbers_of(snapshot.get("sla_risk"))

    for clause in _CLAUSE_SPLIT.split(text):
        if not clause or not clause.strip():
            continue
        entities = _mentions(clause, patterns)
        if not any(not e.key.startswith(_KPI_PREFIXES) for e in entities):
            continue  # no category / issue / branch named: nothing to misattribute
        allowed = set(always_ok)
        for ent in entities:
            allowed |= ent.numbers
        if _OVERALL.search(clause):
            allowed |= kpi_numbers
        for n in extract_numbers(clause):
            if not _number_is_grounded(n, global_numbers):
                continue  # already reported as ungrounded
            if not _number_is_grounded(n, allowed):
                shown = str(int(n)) if n == int(n) else str(n)
                names = ", ".join(e.label for e in entities if not e.key.startswith(_KPI_PREFIXES))
                result.issues.append(
                    GroundingIssue(
                        "misattributed_number",
                        path,
                        shown,
                        f"in '{clause.strip()[:90]}' the number is not a value of {names}; it belongs to "
                        "another metric. Attach each number to the metric it comes from.",
                    )
                )


def check_grounding(brief: ExecutiveBrief, snapshot: dict[str, Any]) -> GroundingResult:
    keys, numbers = snapshot_index(snapshot)
    known_tags = set((snapshot.get("top_issues") or {}).keys())
    result = GroundingResult()

    patterns = _entities(snapshot)
    for path, text in _text_fields(brief):
        _check_attribution(path, text, patterns, snapshot, numbers, result)
        for n in extract_numbers(text):
            result.numbers_checked += 1
            if not _number_is_grounded(n, numbers):
                shown = str(int(n)) if n == int(n) else str(n)
                result.issues.append(
                    GroundingIssue(
                        "ungrounded_number", path, shown, "number does not appear in the metrics snapshot"
                    )
                )

    for path, cited in _evidence(brief):
        for key in cited:
            if key not in keys:
                result.issues.append(
                    GroundingIssue("unknown_metric_key", path, key, "not a key path in the metrics snapshot")
                )

    for i, r in enumerate(brief.root_cause_patterns):
        for tag in r.supporting_issue_tags:
            if tag not in known_tags:
                result.issues.append(
                    GroundingIssue(
                        "unknown_issue_tag",
                        f"root_cause_patterns[{i}]." "supporting_issue_tags",
                        tag,
                        "not one of top_issues",
                    )
                )
    return result
