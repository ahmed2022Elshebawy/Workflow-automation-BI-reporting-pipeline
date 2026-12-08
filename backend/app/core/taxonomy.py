"""Shared operational taxonomy: issue tags, branches and currencies.

Single source of truth used by the LLM prompt (issue vocabulary), the offline rules engine,
and the demo seeder. Loaded once from ``app/resources``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

RESOURCES = Path(__file__).resolve().parents[1] / "resources"

CURRENCY_AR = {"EGP": "جنيه", "SAR": "ريال", "AED": "درهم"}


@dataclass(frozen=True)
class IssueType:
    tag: str
    label_en: str
    label_ar: str
    category: str
    department: str
    product: str | None
    priority_weights: dict[str, float]
    suggested_action: str
    reply_en: str
    reply_ar: str
    requires_human_review: bool = False

    @property
    def default_priority(self) -> str:
        return max(self.priority_weights.items(), key=lambda kv: kv[1])[0]


@dataclass(frozen=True)
class BranchInfo:
    code: str
    name: str
    name_ar: str
    city: str
    region: str
    country_code: str
    currency: str
    tz: str
    areas: tuple[tuple[str, str], ...]


def _read(name: str) -> Any:
    return json.loads((RESOURCES / name).read_text(encoding="utf-8"))


@lru_cache
def issue_catalog() -> dict[str, IssueType]:
    raw: dict[str, dict[str, Any]] = _read("issue_catalog.json")
    return {
        tag: IssueType(
            tag=tag,
            label_en=v["label_en"],
            label_ar=v["label_ar"],
            category=v["category"],
            department=v["department"],
            product=v.get("product"),
            priority_weights=v["priority_weights"],
            suggested_action=v["suggested_action"],
            reply_en=v["reply_en"],
            reply_ar=v["reply_ar"],
            requires_human_review=bool(v.get("requires_human_review", False)),
        )
        for tag, v in raw.items()
    }


@lru_cache
def branches() -> dict[str, BranchInfo]:
    return {
        b["code"]: BranchInfo(
            code=b["code"],
            name=b["name"],
            name_ar=b["name_ar"],
            city=b["city"],
            region=b["region"],
            country_code=b["country_code"],
            currency=b["currency"],
            tz=b["tz"],
            areas=tuple((a[0], a[1]) for a in b["areas"]),
        )
        for b in _read("branches.json")
    }


def raw_branches() -> list[dict[str, Any]]:
    return _read("branches.json")


def raw_issue_catalog() -> dict[str, dict[str, Any]]:
    return _read("issue_catalog.json")


def issue_vocabulary_markdown() -> str:
    """Compact vocabulary table injected into the triage prompt."""
    lines = ["| issue_tag | category | typical department |", "|---|---|---|"]
    for t in issue_catalog().values():
        lines.append(f"| {t.tag} | {t.category} | {t.department} |")
    return "\n".join(lines)
