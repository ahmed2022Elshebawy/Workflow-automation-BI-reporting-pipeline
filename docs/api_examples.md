# API examples (Phase 3)

The API listens on `http://localhost:8080` (change `API_HOST_PORT` in `.env` if needed).
Interactive docs (Swagger UI, best way to read Arabic responses): **http://localhost:8080/docs**

Request bodies live in [`examples/`](../examples) so Arabic text is sent as exact UTF-8 bytes.
Run the commands from the project root.

> **Windows PowerShell:** type `curl.exe` (not `curl`, which is an alias for `Invoke-WebRequest`).
> The commands are otherwise identical. If `API_KEY` is set in `.env`, add `-H "X-API-Key: <your key>"`.

---

## 1. Arabic (Egyptian dialect) complaint

```bash
curl.exe -s -X POST http://localhost:8080/api/tickets/ingest \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: demo-ar-001" \
  --data-binary "@examples/ticket_ar_egyptian.json"
```

What to look for in the response:
- `language: "ar"` and enum values still in English: `category: "Delivery/Logistics"`, `priority: "High"`
  (repeat contact + urgency), `sentiment: "Very Negative"`.
- `triage.short_summary` is English, while `short_summary_localized` and `suggested_reply` are Arabic.
- `triage.entities.order_or_reference_id: "ORD-551203"` is copied verbatim.
- `customer.phone: "+201001234567"` (normalized), and `sla.policy_resolution_hours: 8`.

Send the same command again and you get **409** with `error.details.existing_ticket_id` (the idempotency guard).

## 2. English Critical outage → escalation

```bash
curl.exe -s -X POST http://localhost:8080/api/tickets/ingest \
  -H "Content-Type: application/json" \
  --data-binary "@examples/ticket_en_critical.json"
```

What to look for:
- `triage.priority: "Critical"` (area-wide impact), with a 4-hour SLA deadline.
- `escalation: {"triggered": true, "notification_id": <id>, "target": "outbox"}`.
- The alert is delivered within a second. Check it:

```bash
curl.exe -s "http://localhost:8080/api/notifications?type=critical_escalation&limit=1"
docker compose logs api | findstr ALERT        # PowerShell   (bash: | grep ALERT)
```

## 3. Resolve the ticket

Use the `ticket_number` returned by step 2. On a freshly seeded database this is `TKT-001082`.

```bash
curl.exe -s -X PATCH http://localhost:8080/api/tickets/TKT-001082/status \
  -H "Content-Type: application/json" \
  --data-binary "@examples/status_resolved.json"
```

What to look for: `status: "resolved"`, and `sla.resolution_hours` and `sla.sla_met` computed by PostgreSQL.
Valid moves are open → in_progress → resolved → closed. A resolved ticket can be reopened (→ in_progress);
anything else returns **409** `INVALID_TRANSITION` listing the allowed targets.

## More

```bash
# Full detail + audit trail (events, LLM attempts) — by number or UUID
curl.exe -s http://localhost:8080/api/tickets/TKT-001082

# Live feed / critical feed
curl.exe -s "http://localhost:8080/api/tickets/recent?limit=10"
curl.exe -s "http://localhost:8080/api/tickets/recent?critical_only=true"

# Filtered list with cursor pagination (repeat ?priority= / ?status= for several values)
curl.exe -s "http://localhost:8080/api/tickets?branch_code=ALX-02&status=open&status=in_progress&limit=20"
curl.exe -s "http://localhost:8080/api/tickets?breached=true"
curl.exe -s "http://localhost:8080/api/tickets?requires_human_review=true"

# Re-run triage (e.g. after a rules_fallback, or after adding an API key)
curl.exe -s -X POST http://localhost:8080/api/tickets/TKT-001081/retriage
```

## Error envelope

Every error has the same shape:

```json
{"error": {"code": "INVALID_TRANSITION", "message": "...", "request_id": "3dae7d6e...", "details": {...}}}
```

| Code | HTTP | When |
|---|---|---|
| `VALIDATION_ERROR` | 422 | Bad body or query (unknown channel, text too short, extra fields) |
| `UNKNOWN_BRANCH` | 422 | `branch_code` not found (`details.valid_branch_codes`) |
| `INVALID_RECEIVED_AT` | 422 | `received_at` in the future or older than 30 days |
| `IDEMPOTENCY_CONFLICT` | 409 | `Idempotency-Key` already used (`details.existing_ticket_id`) |
| `INVALID_TRANSITION` | 409 | Status move not allowed (`details.allowed`) |
| `NOT_FOUND` | 404 | Unknown ticket id/number |
| `UNAUTHORIZED` | 401 | `API_KEY` is set and `X-API-Key` is missing or wrong |

LLM outages never return 5xx. Ingestion falls back to the rules engine
(`triage.source: "rules_fallback"`, `requires_human_review: true`).

---

# Phase 4: analytics and executive brief

Every number below is computed in PostgreSQL (`backend/app/analytics/sql/*.sql`). Definitions are in
[`metric_definitions.md`](metric_definitions.md).

> The seeded story is relative to the moment the database was seeded. To re-centre it on "now":
> `docker compose exec api python -m app.seed --force`

## 4. KPI overview (week over week)

```bash
curl.exe -s "http://localhost:8080/api/analytics/overview"
curl.exe -s "http://localhost:8080/api/analytics/overview?branch_code=ALX-02"          # Smouha only
curl.exe -s "http://localhost:8080/api/analytics/overview?window_days=14"
curl.exe -s "http://localhost:8080/api/analytics/overview?as_of=2026-11-29T12:00:00Z"  # reproducible past view
```

What to look for in the seeded data:
- `kpis.total_tickets`: volume up week over week (`assessment: "worsened"`).
- `kpis.sla_compliance_rate_pct`: a drop of roughly 20 percentage points (`wow_change_pp`).
- `by_category[0]`: **Delivery/Logistics** is the top category and more than doubled. **Billing** fell.
- `sla_risk.open_breached` / `due_next_4h`: live SLA exposure.

## 5. Recurring themes (Smouha surge, Nasr City outages)

```bash
curl.exe -s "http://localhost:8080/api/analytics/themes?limit=5"
curl.exe -s "http://localhost:8080/api/analytics/branches"
```

- `late_delivery` / `courier_unreachable`: top branch is **ALX-02 (Smouha)**.
- `fiber_outage`: top branch is **CAI-01 (Nasr City)**, from the Critical outage cluster about 2 days before seeding.
- Each theme includes English and Arabic sample summaries (`sample_summaries_localized`).

## 6. Grounded executive brief

```bash
# Generate (201) — or return the brief made for this window in the last hour (200, "cached": true)
curl.exe -s -X POST http://localhost:8080/api/reports/executive-brief -H "Content-Type: application/json" -d "{}"

# Force a fresh one
curl.exe -s -X POST http://localhost:8080/api/reports/executive-brief -H "Content-Type: application/json" --data-binary "@examples/brief_request.json"

curl.exe -s http://localhost:8080/api/reports/executive-brief/latest
curl.exe -s "http://localhost:8080/api/reports/executive-briefs?limit=5"
```

What to look for:
- `grounding.passed: true`: every number in the brief was found in `metrics_snapshot`.
- `source`: `"llm"` with an Anthropic key, `"template_fallback"` offline or when the LLM brief could not be
  grounded after one repair attempt.
- `brief.root_cause_patterns` / `recommended_actions` name **ALX-02 (Smouha)** and **CAI-01 (Nasr City)**, and each
  claim cites `evidence_metric_keys` such as `top_issues.late_delivery.top_branches.ALX-02`.
- `metrics_snapshot` is the exact data the LLM was given, kept for audit.
- A `brief_ready` alert appears in `GET /api/notifications?type=brief_ready`.

The brief is also generated automatically every Monday at 08:00 Africa/Cairo (`BRIEF_CRON`).
