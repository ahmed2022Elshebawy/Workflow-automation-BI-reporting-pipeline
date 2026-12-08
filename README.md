# Ops Intel

**Bilingual AI ticket triage, SLA automation and grounded executive BI, for operations teams that can't afford an AI that makes up numbers.**

Ops Intel ingests customer complaints in English and Arabic (Egyptian and Gulf dialects included), classifies and routes them with an LLM under a strict schema, tracks SLA deadlines, escalates critical incidents, and produces a weekly C-suite brief. **Every number in that brief is computed in SQL and checked by a grounding guard before it reaches an executive.**

Works with **OpenAI** or **Anthropic Claude** (picked automatically from whichever key you set), or fully offline.

![Executive dashboard running live on OpenAI](docs/images/dashboard.png)

<table>
<tr>
<td width="38%" valign="top"><b>Franco-Arabic WhatsApp complaint → triaged by the LLM</b><br><sub><code>ana tlbt order w welmandob b2alo 5 ayam mgash</code> is understood as Arabic, summarised in EN + AR, answered in Arabic by name, with the priority explained.</sub><br><br><img src="docs/images/simulator.png" alt="Live triage of a Franco-Arabic complaint"></td>
<td width="62%" valign="top"><b>Executive brief written by the LLM, verified against SQL</b><br><sub>Every claim cites the snapshot keys it came from. <i>Verified grounded</i> means every number passed the numeric and attribution checks.</sub><br><br><img src="docs/images/brief_grounded.png" alt="Grounded executive brief"></td>
</tr>
</table>

---

## Why it exists

Most "AI for operations" demos paste raw tickets into a chatbot and ask for a summary. That fails exactly where executives look first, **the numbers**:

| Naive LLM reporting | Ops Intel |
|---|---|
| LLM counts tickets, averages hours, computes week-over-week changes, and quietly gets them wrong | **PostgreSQL computes every KPI and delta.** The LLM never does arithmetic |
| A hallucinated "SLA improved 12%" looks exactly like a real one | **Numeric grounding guard:** every number in the brief must exist in the SQL snapshot, or the brief is repaired or replaced |
| A real number pinned on the wrong thing ("Delivery rose to 46" when 46 is the company total) | **Attribution check:** numbers next to a category, issue or branch must belong to it. [Found in a live run](#what-live-testing-with-a-real-llm-found) |
| No audit trail for what the model saw | The exact `metrics_snapshot`, prompt version, tokens and latency are stored with every brief and LLM call |
| API outage = no triage, no report | **Graceful degradation:** a bilingual rules engine and a deterministic template brief take over. Ingestion never returns 5xx because of the LLM |
| Arabic treated as an afterthought | Enums are always canonical English for analytics. Summaries and replies come in the customer's language, and dialects are recognised |

**Business value:** faster routing (minutes → seconds), fewer SLA breaches (Critical incidents page the right team immediately), and a weekly brief executives can trust because every figure traces back to a query.

---

## Architecture

```mermaid
flowchart LR
    subgraph Channels
        EM[Email] --> N8N
        WA[WhatsApp] --> N8N
        WEB[Web / Dashboard simulator]
    end
    N8N[n8n · normalize + Idempotency-Key] --> ING
    WEB --> ING

    subgraph API["FastAPI · app/"]
        ING[POST /api/tickets/ingest] --> TRI[Triage service]
        TRI -->|forced tool call + &lt;ticket&gt; sandbox| LLM[(OpenAI / Claude)]
        TRI -->|timeout / error / 2× invalid| RULES[Bilingual rules engine]
        TRI --> SLA[SLA policy → deadline]
        SLA --> TX{{One transaction}}
        TX --> DB[(PostgreSQL)]
        TX -->|Critical| OUT[Notifications outbox]
        AN[SQL analytics · 7 .sql files] --> DB
        BR[Brief service] -->|metrics snapshot only| LLM
        BR --> GG[Grounding guard]
        GG -->|fail twice| TPL[Deterministic template]
        GG --> DB
        SCH[APScheduler + advisory locks] --> OUT
        SCH -->|SLA sweep · weekly brief| DB
    end

    OUT -->|webhook| ALERTS[n8n → Slack · Teams · Email]
    DASH[Executive dashboard /] --> AN
    DASH --> BR
```

### Architectural highlights

- **No-LLM-Math guarantee.** KPIs, rates and week-over-week deltas (`wow_change_pct`, `wow_change_pp`) are produced by parameterised SQL (`backend/app/analytics/sql/`). The brief LLM gets a read-only JSON snapshot and is told to copy numbers, never compute them. Definitions: [`docs/metric_definitions.md`](docs/metric_definitions.md).
- **Numeric grounding guard** (`app/llm/grounding.py`). It extracts every number from the brief's text and checks it against the snapshot (exact, absolute value, or integer rounding), and it checks every cited `evidence_metric_keys` path and `issue_tag`. **Attribution check:** when a clause names a category, issue theme or branch, its numbers must belong to that entity, which stops a model from pinning company totals on a single category. A violation triggers one repair round with the exact errors fed back to the model, then a template fallback.
- **Structured outputs with a repair loop.** Both LLM calls use forced `tool_choice` against a Pydantic-generated JSON schema (refs inlined), and the output is re-validated with Pydantic, including bilingual consistency validators.
- **Prompt-injection sandbox.** Ticket text is wrapped in `<ticket>` tags. Any attempt in the text to close or forge those tags is neutralised, and the system prompt treats the content as data. See [`docs/prompt_design.md`](docs/prompt_design.md).
- **Transactional outbox.** The ticket, its events, the LLM audit rows and the Critical alert commit in **one** transaction, so an alert is never lost and never sent for a change that rolled back. A dispatcher delivers it with retries and backoff, and `SKIP LOCKED` means two workers never send the same alert.
- **Idempotency.** An `Idempotency-Key` header plus a unique constraint mean retried webhooks (n8n, WhatsApp re-deliveries) return `409` with the existing ticket id instead of creating duplicates, even under a race.
- **Leader election via PostgreSQL advisory locks.** Run several API replicas: each scheduled job (SLA sweep, alert dispatch, weekly brief) runs exactly once per tick.
- **Point-in-time correctness.** `as_of` queries ignore facts recorded after `as_of`, so a past view is reproducible and the backlog is measured at each window's end.
- **Bilingual by design.** Canonical English enums for routing and analytics, localized summaries and replies, Arabic normalization (hamza forms, ta marbuta, Arabic-Indic digits), and Egyptian/Gulf dialect detection in the offline engine.
- **Graceful degradation everywhere.** No API key? The offline mock classifier and template brief run the whole product end to end, clearly labelled (`triage_source="mock"`, `source="template_fallback"`), so they are never mistaken for LLM output.

---

## Quickstart

Requirements: Docker Desktop (or Docker Engine + Compose v2). Nothing else.

```bash
cp .env.example .env            # optional: add ANTHROPIC_API_KEY or OPENAI_API_KEY for a live LLM
docker compose up --build -d    # or: make up   ·   Windows: .\scripts\ops.ps1 up
```

Open **http://localhost:8080** for the dashboard, or **http://localhost:8080/docs** for the interactive API.

On startup the API container waits for PostgreSQL, applies migrations, and seeds an **80-ticket bilingual story** covering the last 14 days, so every chart has data immediately:

- **Delivery/Logistics surge** concentrated at **ALX-02 (Smouha)**
- **A cluster of Critical fiber outages** at **CAI-01 (Nasr City)**
- Billing complaints **easing** after the previous week's double-charge wave

Re-centre the story on "now" at any time with `make reseed` (`.\scripts\ops.ps1 reseed`).

> **Ports.** The API is on host port **8080** and PostgreSQL on **5433**, so a locally installed Postgres on 5432 never conflicts. Change them with `API_HOST_PORT` / `POSTGRES_HOST_PORT`.

### Live LLM vs offline mode

| `.env` | Behaviour | Dashboard pill |
|---|---|---|
| no key | Deterministic bilingual rules engine + template brief | `Offline Mock` |
| `ANTHROPIC_API_KEY=sk-ant-…` | Claude triage + Claude-written grounded brief | `Anthropic Live` |
| `OPENAI_API_KEY=sk-…` | OpenAI triage + OpenAI-written grounded brief (same schemas, guards, fallbacks) | `OpenAI Live` |

Paste **one** key and it is picked automatically. If both are set, `LLM_PROVIDER` (`anthropic` / `openai`) chooses. Both providers use a forced function/tool call validated by the same Pydantic models, so the grounding guard, repair loop and rules fallback behave identically.

---

## Walkthrough (curl)

Request bodies live in [`examples/`](examples) so Arabic arrives as exact UTF-8. On Windows PowerShell use `curl.exe`.

```bash
# 1. Egyptian-dialect Arabic complaint → Delivery/Logistics · High · Arabic reply
curl -s -X POST http://localhost:8080/api/tickets/ingest -H "Content-Type: application/json" \
  -H "Idempotency-Key: demo-ar-001" --data-binary @examples/ticket_ar_egyptian.json

# 2. English area-wide outage → Critical · 4h SLA · escalation fired
curl -s -X POST http://localhost:8080/api/tickets/ingest -H "Content-Type: application/json" \
  --data-binary @examples/ticket_en_critical.json

# 3. Resolve it (PostgreSQL computes resolution_hours and sla_met)
curl -s -X PATCH http://localhost:8080/api/tickets/TKT-001082/status -H "Content-Type: application/json" \
  --data-binary @examples/status_resolved.json

# 4. KPIs with week-over-week deltas (all computed in SQL)
curl -s "http://localhost:8080/api/analytics/overview?window_days=7"

# 5. Recurring themes: Smouha logistics surge, Nasr City outages
curl -s "http://localhost:8080/api/analytics/themes?limit=5"

# 6. Grounded executive brief (201 new, 200 cached for an hour)
curl -s -X POST http://localhost:8080/api/reports/executive-brief -H "Content-Type: application/json" \
  -d '{"force_regenerate": true}'
```

More examples and the full error-code table: [`docs/api_examples.md`](docs/api_examples.md).

---

## API

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/` | Executive dashboard (offline: vendored Chart.js + prebuilt Tailwind) |
| `GET` | `/health`, `/ready`, `/api/meta` | Liveness · readiness (DB + schema revision) · LLM mode, SLA policies, branches |
| `POST` | `/api/tickets/ingest` | Triage → SLA → escalation (`Idempotency-Key`, optional `X-API-Key`) |
| `GET` | `/api/tickets` · `/recent` · `/{id or TKT-number}` | Filters + cursor pagination · live feed · detail with audit trail and LLM attempts |
| `PATCH` | `/api/tickets/{id}/status` | Lifecycle state machine (open → in_progress → resolved → closed, reopen) |
| `POST` | `/api/tickets/{id}/retriage` | Re-run AI triage (e.g. after a rules fallback) |
| `GET` | `/api/analytics/overview` · `/themes` · `/branches` | SQL KPIs + WoW · recurring themes · branch hotspots |
| `POST` | `/api/reports/executive-brief` | Generate or return the cached grounded brief |
| `GET` | `/api/reports/executive-brief/latest` · `/executive-briefs` · `/executive-briefs/{id}` | Latest · history · one brief |
| `GET` | `/api/notifications` | Outbox: queued, sent and failed alerts |

Every error uses one envelope: `{"error": {"code", "message", "request_id", "details"}}`. The `request_id` is also returned as the `X-Request-ID` header and appears in every log line.

---

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `ANTHROPIC_API_KEY` | *(empty)* | Claude key; empty + no OpenAI key = offline mock mode |
| `OPENAI_API_KEY` | *(empty)* | OpenAI key (used automatically if it is the only key) |
| `OPENAI_MODEL` | `gpt-5.4-mini` | Any OpenAI model with function calling. Slower reasoning models (e.g. `gpt-5.5`) may need a higher `LLM_TIMEOUT_S` |
| `ANTHROPIC_MODEL` | `claude-sonnet-5-5` | Model for triage and briefs |
| `LLM_TIMEOUT_S` / `LLM_MAX_RETRIES` | `60` / `2` | SDK timeout and retries (429/5xx/network) |
| `API_KEY` | *(empty)* | When set, write endpoints require `X-API-Key` |
| `API_HOST_PORT` / `POSTGRES_HOST_PORT` | `8080` / `5433` | Host ports |
| `SEED_ON_STARTUP` | `true` | Seed the demo story when the tickets table is empty |
| `ALERT_WEBHOOK_URL` | *(empty)* | Empty logs alerts. With n8n: `http://n8n:5678/webhook/ops-intel-alerts` |
| `REPORT_TZ` / `BRIEF_CRON` | `Africa/Cairo` / `0 8 * * mon` | Weekly brief schedule |
| `BRIEF_CACHE_TTL_MINUTES` | `60` | Reuse window for identical brief requests |
| `BRIEF_UNGROUNDED_POLICY` | `fallback` | `fallback` stores the template brief; `flag` stores the LLM brief marked `grounding_passed=false` |
| `SLA_SWEEP_INTERVAL_S` / `DISPATCH_INTERVAL_S` | `300` / `30` | Background job cadence |
| `LOG_FORMAT` / `LOG_LEVEL` | `json` / `INFO` | Structured logs |

The full list, with comments, is in [`.env.example`](.env.example). SLA hours live in the `sla_policies` table (Critical 4h · High 8h · Medium 24h · Low 72h).

---

## Automation (n8n)

```bash
docker compose --profile n8n up -d     # n8n on http://localhost:5678
make n8n-import                        # imports the three templates
```

| Workflow | What it does |
|---|---|
| `01_ingest_email_whatsapp` | IMAP email + Meta WhatsApp webhook → normalize → `POST /api/tickets/ingest` with `Idempotency-Key` (re-deliveries are ignored safely) |
| `02_critical_alert_fanout` | Receives `critical_escalation` / `sla_breach` / `brief_ready` from the outbox → Slack blocks, Teams card, HTML email |
| `03_weekly_brief_delivery` | Monday 08:05 → fetches the grounded brief → HTML digest email to the C-suite |

Setup, environment variables and testing: [`n8n/README.md`](n8n/README.md). The Code-node JavaScript is tested against a live API (`n8n/test_code_nodes.mjs`).

---

## Testing

```bash
make test          # full suite in Docker against a disposable database   (Windows: .\scripts\ops.ps1 test)
```

**135 tests**, every one run against a real PostgreSQL 16:

| Suite | Covers |
|---|---|
| `test_analytics_sql` | Hand-computed fixture: every KPI, WoW %, pp delta, breakdown and hotspot checked **exactly**; facts after `as_of` ignored; full seed cross-checked against an independent Python computation |
| `test_grounding` | Rejecting hallucinated numbers, accepting formatting variants, unknown keys/tags; misattributed numbers rejected and correctly attributed ones (incl. the live false positive) accepted; repair → success; double failure → template; `flag` policy; API outage; cache |
| `test_triage_schema` / `test_triage_service` | Contract validators, injection neutralisation, Egyptian/Gulf dialects, verbatim amounts (incl. Arabic-Indic digits); repair retry, timeout/API/unexpected-error fallbacks; Anthropic client wiring against a fake HTTP transport |
| `test_openai_client` | Forced function call body, temperature handling for reasoning models, HTTP errors → fallback, missing/invalid call → validation error, provider auto-selection from keys |
| `test_sla` | Deadline math, idempotent breach sweeper, outbox dispatcher retries → failure |
| `test_api` / `test_reports_api` / `test_dashboard_meta` | Ingest, idempotency, validation envelopes, lifecycle state machine, late-resolution breach, pagination, API-key auth, analytics/brief endpoints, offline dashboard assets |
| `test_seed_dataset` / `test_db_integration` | Determinism, bilingual invariants, the WoW story, constraints, generated columns |

---

## Project layout

```
ops-intel/
├── docker-compose.yml · .env.example · Makefile · scripts/ops.ps1
├── backend/
│   ├── app/
│   │   ├── analytics/sql/*.sql      ← every KPI lives here
│   │   ├── llm/                     ← client protocol, Anthropic + OpenAI + mock, prompts, grounding guard
│   │   ├── services/                ← triage, rules engine, SLA, outbox, dispatcher, analytics, briefs
│   │   ├── api/routes/              ← tickets, analytics, reports, notifications, meta, health
│   │   ├── scheduler/jobs.py        ← SLA sweep · dispatch · weekly brief (advisory-locked)
│   │   ├── models/ · schemas/       ← SQLAlchemy 2.0 models · Pydantic contracts
│   │   ├── resources/               ← issue taxonomy & branches (shared by prompt, rules, seed)
│   │   └── seed.py                  ← deterministic 80-ticket bilingual story
│   ├── alembic/versions/            ← 0001 schema · 0002 mock source · 0003 audit column fix
│   ├── dashboard/                   ← index.html · app.js · styles.css · vendor/chart.umd.min.js
│   └── tests/                       ← 135 tests
├── n8n/                             ← workflow templates, their generator and Code-node tests
├── examples/                        ← request bodies for the curl walkthrough
└── docs/                            ← metric definitions · prompt design · API examples · demo script
```

## What live testing with a real LLM found

Everything passed offline, so the system was then run against the OpenAI API with the seeded data. Three things only showed up live:

1. **Timeouts with a reasoning model.** `gpt-5.5` spent longer than the 30 s budget thinking, so triage fell back to the rules engine. It degraded as designed, with no lost tickets, but the AI path never ran. **Fix:** default to `gpt-5.4-mini` and a 60 s timeout. Triage now returns in seconds.
2. **A real number in the wrong place.** The model wrote *"Delivery/Logistics volume rose 35.3% to 46 tickets"*. Both numbers exist in the snapshot, so the original guard passed it, but they are the **company** totals (Delivery was 18). **Fix:** an attribution check. When a clause names a category, issue theme or branch, its numbers must come from that entity's part of the snapshot. The prompt got a wrong/right example of exactly this mistake.
3. **The new check was too strict.** It then rejected a correct headline, *"…driven by Delivery/Logistics and a drop in SLA compliance to 74.4%"*, because the KPI sat in the same clause as a category. The structured logs named the exact clause. **Fix:** a KPI named next to its number ("SLA compliance", "backlog", "breaches"…) makes that number legitimate. Plain "volume"/"tickets" doesn't count, so mistake 2 is still caught. Both sentences are now regression tests.

The result is the brief shown at the top: written by the LLM, every figure attached to the right metric, and *Verified grounded*.

<details>
<summary><b>More screenshots</b></summary>

**Root-cause patterns**, each tied to issue tags and branch evidence
![Root causes](docs/images/brief_root_causes.png)

**Week-over-week breakdowns** (current vs prior, computed in SQL)
![Charts](docs/images/charts.png)

**Recurring themes** with bilingual customer summaries
![Themes](docs/images/themes.png)

**Branch hotspots**
![Branch hotspots](docs/images/branch_hotspots.png)

</details>

## Limitations and next steps

- **Calendar-hour SLAs.** Business-hour calendars per branch would be the next refinement.
- **The attribution check binds numbers to named entities, not to every metric.** In a sentence that names no category, issue, branch or KPI ("resolution improved by 4 hours"), a real-but-unrelated number still passes. The required `evidence_metric_keys` make each claim auditable, and an LLM-as-judge pass could be added on top.
- **Status history isn't reconstructed** for past `as_of` views of the status snapshot. Backlog and SLA metrics are point-in-time correct.
- **Single-tenant.** Multi-tenant row-level security, SSO for the dashboard, and PII redaction before the LLM call are the natural production hardening steps.

## Documentation

- [`docs/metric_definitions.md`](docs/metric_definitions.md): exact SQL semantics of every KPI and window boundary
- [`docs/prompt_design.md`](docs/prompt_design.md): triage and brief prompts, injection sandbox, grounding mechanics
- [`docs/api_examples.md`](docs/api_examples.md): curl walkthrough and error codes
- [`docs/demo_script.md`](docs/demo_script.md): the 60-second live demo
- [`n8n/README.md`](n8n/README.md): automation setup
