"""Deterministic executive brief built only from the metrics snapshot.

Used in offline (mock) mode and as the fallback when the LLM brief cannot be grounded. Every
number it writes is copied from the snapshot (via `_n`), so it always passes the grounding guard.
Python here only selects and phrases; it performs no metric arithmetic.
"""

from __future__ import annotations

from typing import Any

from app.core.taxonomy import issue_catalog
from app.schemas.brief import ExecutiveBrief

KPI_LABELS = {
    "total_tickets": "Ticket volume",
    "open_backlog": "Open backlog",
    "resolved_tickets": "Resolved tickets",
    "avg_resolution_hours": "Average resolution time",
    "sla_compliance_rate_pct": "SLA compliance",
    "sla_breaches": "SLA breaches",
    "critical_tickets": "Critical tickets",
}
UNITS = {"avg_resolution_hours": "h", "sla_compliance_rate_pct": "%"}
WIN_ORDER = [
    "sla_compliance_rate_pct",
    "avg_resolution_hours",
    "open_backlog",
    "sla_breaches",
    "critical_tickets",
    "total_tickets",
    "resolved_tickets",
]
TREND_KPIS = ["total_tickets", "avg_resolution_hours", "sla_compliance_rate_pct", "open_backlog"]

ACTION_TEMPLATES = {
    "LOGISTICS": "Escalate {label} with the courier partners serving {where} and run a daily backlog review",
    "TECHNICAL_SUPPORT": (
        "Open a problem record for recurring {label} around {where} and send proactive status updates"
    ),
    "BILLING_FINANCE": "Audit the payment flow behind {label} and fast-track pending corrections",
    "BRANCH_OPERATIONS": "Review staffing and visit scheduling at {where} to address {label}",
    "CUSTOMER_CARE": "Brief the care team on {label} and add a proactive follow-up for affected customers",
}


def _n(v: Any) -> str:
    """Render a snapshot number exactly as stored (46 → '46', 35.3 → '35.3', -21.3 → '21.3' via abs)."""
    if isinstance(v, bool) or v is None:
        return "n/a"
    if isinstance(v, int) or (isinstance(v, float) and v.is_integer() and not isinstance(v, float)):
        return str(v)
    return repr(v) if isinstance(v, float) else str(v)


def _abs(v: float | int) -> str:
    return _n(abs(v))


def _move(k: dict[str, Any], unit: str = "") -> str:
    """'rose 35.3% (34 → 46)' — words + copied numbers only."""
    cur, pri, pct = k.get("current"), k.get("prior"), k.get("wow_change_pct")
    if cur is None or pri is None:
        return "has no comparable value yet"
    if k.get("direction") == "flat":
        return f"was unchanged at {_n(cur)}{unit}"
    verb = "rose" if k.get("direction") == "up" else "fell"
    if unit == "%" and k.get("wow_change_pp") is not None:
        return f"{verb} {_abs(k['wow_change_pp'])} pp to {_n(cur)}% (from {_n(pri)}%)"
    pct_txt = f" {_abs(pct)}%" if pct is not None else ""
    return f"{verb}{pct_txt} to {_n(cur)}{unit} (from {_n(pri)}{unit})"


def _issue_label(tag: str) -> str:
    it = issue_catalog().get(tag)
    return (it.label_en if it else tag.replace("_", " ")).lower()


def _branch_name(s: dict[str, Any], code: str) -> str:
    b = (s.get("branch_hotspots") or {}).get(code)
    return f"{code} ({b['branch_name']})" if b and b.get("branch_name") else code


def _top_branch(issue: dict[str, Any]) -> tuple[str | None, Any]:
    tb = issue.get("top_branches") or {}
    if not tb:
        return None, None
    code = next(iter(tb))
    return code, tb[code]


def build_template_brief(s: dict[str, Any]) -> ExecutiveBrief:
    k: dict[str, dict[str, Any]] = s["kpis"]
    issues: dict[str, dict[str, Any]] = s.get("top_issues") or {}
    cats: dict[str, dict[str, Any]] = s.get("by_category") or {}
    risk: dict[str, Any] = s.get("sla_risk") or {}

    # ── headline & trend ──
    vol, sla = k["total_tickets"], k["sla_compliance_rate_pct"]
    headline = f"Ticket volume {_move(vol)}"
    if sla.get("current") is not None:
        headline += f"; SLA compliance {_move(sla, '%')}"
    headline = (headline + ".")[:200]

    assessments = [k[m].get("assessment") for m in TREND_KPIS if m in k]
    improved, worsened = assessments.count("improved"), assessments.count("worsened")
    trend = (
        "Stable"
        if not improved and not worsened
        else "Improving"
        if not worsened
        else "Deteriorating"
        if not improved
        else "Mixed"
    )

    # ── wins ──
    wins: list[dict[str, Any]] = []
    for m in WIN_ORDER:
        if k.get(m, {}).get("assessment") == "improved" and len(wins) < 3:
            wins.append(
                {
                    "headline": f"{KPI_LABELS[m]} improved",
                    "detail": f"{KPI_LABELS[m]} {_move(k[m], UNITS.get(m, ''))} week over week.",
                    "evidence_metric_keys": [f"kpis.{m}"],
                }
            )
    falling = sorted((c for c in cats.items() if (c[1].get("change") or 0) < 0), key=lambda c: c[1]["change"])
    for name, c in falling[:1]:
        if len(wins) < 4:
            pct = f" {_abs(c['wow_change_pct'])}%" if c.get("wow_change_pct") is not None else ""
            wins.append(
                {
                    "headline": f"{name} complaints eased",
                    "detail": f"{name} tickets fell{pct} to {_n(c['current'])} (from {_n(c['prior'])}).",
                    "evidence_metric_keys": [f"by_category.{name}"],
                }
            )
    if not wins:
        wins.append(
            {
                "headline": "No KPI improved this week",
                "detail": "Every tracked KPI was flat or worse than last week; see the bottlenecks below.",
                "evidence_metric_keys": ["kpis"],
            }
        )

    # ── bottlenecks ──
    bottlenecks: list[dict[str, Any]] = []
    for m in [
        "sla_compliance_rate_pct",
        "avg_resolution_hours",
        "open_backlog",
        "critical_tickets",
        "total_tickets",
    ]:
        if k.get(m, {}).get("assessment") == "worsened" and len(bottlenecks) < 2:
            bottlenecks.append(
                {
                    "headline": f"{KPI_LABELS[m]} worsened",
                    "detail": f"{KPI_LABELS[m]} {_move(k[m], UNITS.get(m, ''))} week over week.",
                    "evidence_metric_keys": [f"kpis.{m}"],
                }
            )
    rising = sorted(
        ((t, i) for t, i in issues.items() if (i.get("change") or 0) > 0),
        key=lambda x: (-x[1]["change"], -x[1]["current"], x[0]),
    )
    for tag, it in rising[:2]:
        code, cnt = _top_branch(it)
        where = f"; {_branch_name(s, code)} accounts for {_n(cnt)} of them" if code else ""
        pct = f" {_abs(it['wow_change_pct'])}%" if it.get("wow_change_pct") is not None else ""
        bottlenecks.append(
            {
                "headline": f"Surge in {_issue_label(tag)}"[:120],
                "detail": f"{_issue_label(tag).capitalize()} tickets rose{pct} to {_n(it['current'])} "
                f"(from {_n(it['prior'])}){where}.",
                "evidence_metric_keys": [f"top_issues.{tag}"]
                + ([f"branch_hotspots.{code}"] if code in (s.get("branch_hotspots") or {}) else []),
            }
        )
    if risk.get("open_breached") and len(bottlenecks) < 4:
        bottlenecks.append(
            {
                "headline": "Open tickets already past SLA",
                "detail": f"{_n(risk['open_breached'])} open tickets are past their SLA deadline and "
                f"{_n(risk.get('due_next_4h', 0))} more are due within the next 4 hours.",
                "evidence_metric_keys": ["sla_risk.open_breached", "sla_risk.due_next_4h"],
            }
        )
    if not bottlenecks:
        bottlenecks.append(
            {
                "headline": "No material bottleneck",
                "detail": "No KPI worsened and no issue theme grew materially versus last week.",
                "evidence_metric_keys": ["kpis"],
            }
        )

    # ── root causes ──
    drivers = rising[:3] or sorted(issues.items(), key=lambda x: -x[1]["current"])[:1]
    causes = []
    for tag, it in drivers:
        code, cnt = _top_branch(it)
        loc = f" concentrated at {_branch_name(s, code)}" if code else ""
        causes.append(
            {
                "pattern": f"{_issue_label(tag).capitalize()}{loc}"[:160],
                "explanation": (
                    f"{_issue_label(tag).capitalize()} went from {_n(it['prior'])} to {_n(it['current'])} "
                    f"tickets"
                    + (f", with {_n(cnt)} at {code}" if code else "")
                    + ". Likely a local process or capacity gap rather than random noise; verify with the "
                    "owning team."
                ),
                "affected_categories": [it["category"]],
                "supporting_issue_tags": [tag],
                "evidence_metric_keys": [f"top_issues.{tag}"]
                + ([f"top_issues.{tag}.top_branches.{code}"] if code else []),
                "confidence": "high" if (it.get("current") or 0) >= 5 else "medium",
            }
        )

    # ── actions (exactly 3) ──
    actions = []
    used_depts: set[str] = set()
    candidates = rising + [
        x for x in sorted(issues.items(), key=lambda x: -x[1]["current"]) if x not in rising
    ]
    for tag, it in candidates:
        if len(actions) == 3:
            break
        it_type = issue_catalog().get(tag)
        dept = it_type.department if it_type else "CUSTOMER_CARE"
        if dept in used_depts:  # one action per owning department keeps the list actionable
            continue
        used_depts.add(dept)
        code, _ = _top_branch(it)
        where = _branch_name(s, code) if code else "the affected branches"
        actions.append(
            {
                "action": ACTION_TEMPLATES[dept].format(label=_issue_label(tag), where=where)[:200],
                "owner_department": dept,
                "rationale": f"{_issue_label(tag).capitalize()} is "
                f"{'among the fastest-growing themes' if (it.get('change') or 0) > 0 else 'a leading theme'} "
                f"({_n(it['current'])} tickets this week vs {_n(it['prior'])}).",
                "expected_impact": "Fewer repeat contacts and fewer SLA breaches for this theme.",
                "evidence_metric_keys": [f"top_issues.{tag}"],
            }
        )
    fillers = [
        {
            "action": "Clear the open backlog that is already past its SLA deadline",
            "owner_department": "CUSTOMER_CARE",
            "rationale": "Breached open tickets drive repeat contacts and pull down next week's compliance.",
            "expected_impact": "Lower breach count and fewer escalations.",
            "evidence_metric_keys": ["sla_risk.open_breached"],
        },
        {
            "action": "Review tickets flagged for human review and refine triage rules",
            "owner_department": "CUSTOMER_CARE",
            "rationale": "Ambiguous tickets slow routing and first response.",
            "expected_impact": "Faster routing and more accurate priorities.",
            "evidence_metric_keys": ["sla_risk.open_needing_review"],
        },
        {
            "action": "Run a weekly cross-team review of the top recurring issue themes",
            "owner_department": "CUSTOMER_CARE",
            "rationale": "Recurring themes signal process gaps that individual tickets do not reveal.",
            "expected_impact": "Earlier detection of systemic problems.",
            "evidence_metric_keys": ["top_issues"],
        },
    ]
    for f in fillers:
        if len(actions) < 3:
            actions.append(f)
    horizons = [
        "Immediate (this week)",
        "Immediate (this week)" if risk.get("open_breached") else "Short-term (30 days)",
        "Short-term (30 days)",
    ]
    for i, a in enumerate(actions):
        a["rank"], a["time_horizon"] = i + 1, horizons[i]

    caveats = [
        "The current week's SLA cohort is younger, so compliance can still move as open tickets reach "
        "their deadlines.",
        "Several themes have small counts; treat their percentage changes with caution.",
        "Generated by the deterministic template (no LLM narrative).",
    ]

    return ExecutiveBrief.model_validate(
        {
            "headline": headline,
            "overall_trend": trend,
            "key_wins": wins[:4],
            "operational_bottlenecks": bottlenecks[:4],
            "root_cause_patterns": causes[:3],
            "recommended_actions": actions,
            "data_caveats": caveats,
        }
    )
