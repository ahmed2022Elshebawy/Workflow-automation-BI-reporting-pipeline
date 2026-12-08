# Metric definitions

Every KPI, ratio and week-over-week delta is computed in **PostgreSQL** by the files in
`backend/app/analytics/sql/`. Python only reshapes rows. The LLM never computes anything: it
receives these numbers already calculated and may only quote them (see *Grounding* below).

## Windows

| Name | Interval | Notes |
|---|---|---|
| `as_of` | request parameter, default = now (UTC) | Must not be in the future. Facts after `as_of` are ignored, so a past `as_of` gives reproducible numbers. |
| `w` | `window_days` days (default 7, allowed 1–90) | `make_interval(days => :window_days)` |
| **current** | `[as_of − w, as_of)` | half-open: start inclusive, end exclusive |
| **prior** | `[as_of − 2w, as_of − w)` | same length, immediately before current |

Windows are **rolling** (the last 7×24 h), not calendar weeks, so the comparison is always between full,
equal-length periods. All timestamps are `timestamptz` and stored in UTC.

`branch_code` (optional) restricts every query to that branch's tickets.

"Resolved as known at `as_of`" means `resolved_at < as_of`. A resolution recorded after `as_of` is treated
as not yet happened.

## KPIs (`kpi_window.sql`)

| Metric | Definition (per window) | Better when |
|---|---|---|
| `total_tickets` | tickets with `created_at` in the window | down |
| `open_backlog` | **point-in-time** count at the window **end**: `created_at < end AND (resolved_at IS NULL OR resolved_at ≥ end)`. Current = backlog at `as_of`; prior = backlog at `as_of − w`. | down |
| `resolved_tickets` | tickets with `resolved_at` in the window | up |
| `avg_resolution_hours` | `ROUND(AVG(resolution_hours), 1)` over tickets **resolved** in the window. `resolution_hours` is a PostgreSQL generated column: `EXTRACT(EPOCH FROM resolved_at − created_at) / 3600`. | down |
| `sla_compliance_rate_pct` | Cohort = tickets **created** in the window. `met` = resolved with `resolved_at ≤ sla_deadline`. `breached` = resolved after the deadline, **or** unresolved with `sla_deadline < as_of`. Tickets still inside their SLA are excluded (outcome unknown). `ROUND(100 × met / NULLIF(met + breached, 0), 1)` | up |
| `sla_breaches` | `breached` from the line above | down |
| `critical_tickets` | tickets created in the window with `priority = 'Critical'` | down |

### Week-over-week deltas (computed in SQL)

| Field | Formula | Notes |
|---|---|---|
| `wow_change_pct` | `ROUND((current − prior) / NULLIF(prior, 0) × 100, 1)` | `null` when prior = 0 |
| `wow_change_pp` | `ROUND(current − prior, 1)` | only for rates (`sla_compliance_rate_pct`): percentage-point change |
| `direction` | `up` / `down` / `flat` | `null` if either side is `null` |
| `assessment` | `improved` / `worsened` / `unchanged` | `direction` compared with `better_when` |

Deltas are computed from the **rounded** values, so every number shown is consistent with the numbers it
is derived from (e.g. 18.8 h → 14.8 h is reported as −21.3 %).

> **Maturity caveat.** The current window's SLA cohort is younger: tickets created in the last hours are
> often still inside their SLA and excluded until their outcome is known. Compliance can therefore move
> slightly as the week matures.

## Breakdowns

| Query | Definition |
|---|---|
| `breakdown_category.sql` | Per category (all 5 always returned): `current` / `prior` creation counts, `change = current − prior`, `wow_change_pct`, `share_pct = ROUND(100 × current / total current, 1)`. Ordered by current volume. |
| `breakdown_priority.sql` | Same, per priority, ordered Critical → Low. |
| `top_issue_tags.sql` | Per `issue_tag`: current/prior counts, change, `wow_change_pct`, `share_pct` of current volume, `category` (most frequent), the top 3 branches by current-window count, and the 2 most recent summaries (English + Arabic localized). Ordered by current volume, then growth. |
| `branch_hotspots.sql` | Per active branch: current/prior volume, `wow_change_pct`, `critical_current`, SLA cohort `sla_breaches` and `sla_compliance_rate_pct` (same rules as above), live `open_backlog` and `open_breached` at `as_of`, and the branch's most frequent current-window `issue_tag`. |
| `sla_risk.sql` | On the open backlog at `as_of`: `open_tickets`, `open_breached` (`sla_deadline < as_of`), `due_next_4h` (`as_of ≤ sla_deadline < as_of + 4h`), `open_critical`, `open_critical_breached`, `open_needing_review`, `oldest_open_hours`. |
| `status_snapshot.sql` | Count by **current** status for tickets created before `as_of` (status history is not reconstructed), plus point-in-time `unresolved_at_as_of` / `resolved_by_as_of`. |

## SLA policy

Calendar hours from the `sla_policies` table (no business-hours calendar):

| Priority | Resolution SLA |
|---|---|
| Critical | 4 h |
| High | 8 h |
| Medium | 24 h |
| Low | 72 h |

`sla_deadline = created_at + resolution_hours`. It is computed at ingestion, and recomputed on re-triage
if the priority changes.

## Grounding of the executive brief

The brief LLM receives only the `metrics_snapshot` (the outputs above, keyed by name). After generation,
`app/llm/grounding.py` checks:

1. **Every number** in every text field appears in the snapshot. Accepted forms: the exact value, its
   absolute value (e.g. "fell 21.3 %" for −21.3), or the value rounded to an integer (35.3 → "35 %").
   Thousands separators and the `%` / `pp` / `h` suffixes are handled. Numbers inside identifiers
   (`ALX-02`, `TKT-001082`) are ignored.
2. **Every `evidence_metric_keys` entry** is a real dotted path in the snapshot (e.g.
   `kpis.sla_compliance_rate_pct`, `top_issues.late_delivery`, `branch_hotspots.ALX-02.open_breached`).
3. **Every `supporting_issue_tags` entry** is one of the snapshot's `top_issues`.
4. Recommended actions are ranked exactly 1, 2, 3.

On a violation the brief service retries once, sending the exact violations back to the model. If the
retry also fails, a deterministic template brief built only from the same snapshot is stored
(`source = "template_fallback"`), or the LLM brief is stored with `grounding_passed = false` when
`BRIEF_UNGROUNDED_POLICY=flag`.
