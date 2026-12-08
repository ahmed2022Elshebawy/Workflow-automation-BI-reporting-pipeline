# n8n workflow templates

Three importable workflows that connect Ops Intel to real channels. n8n is optional: the API's built-in
scheduler already runs the SLA sweep, alert dispatch and weekly brief.

| File | Trigger | Flow |
|---|---|---|
| `workflows/01_ingest_email_whatsapp.json` | IMAP inbox **and** Meta WhatsApp Cloud API webhook | Normalize → `POST /api/tickets/ingest` with `Idempotency-Key` → check result (409 duplicate = OK) |
| `workflows/02_critical_alert_fanout.json` | Webhook `POST /webhook/ops-intel-alerts` | Format → Slack blocks · Teams card · HTML email (in parallel; missing targets don't fail the run) |
| `workflows/03_weekly_brief_delivery.json` | Monday 08:05 (+ manual "Run now") | `POST /api/reports/executive-brief` → HTML digest → email to the C-suite |

## Setup

```bash
# 1. Start Ops Intel with the n8n profile
docker compose --profile n8n up -d          # n8n UI: http://localhost:5678

# 2. Import the templates (or use n8n's "Import from file")
docker compose exec n8n n8n import:workflow --separate --input=/workflows
```

3. In n8n, open each workflow and **select credentials**:
   - *Email (IMAP) trigger*: your support mailbox (IMAP)
   - *Email on-call* / *Email the C-suite*: your SMTP account
4. Set the targets in `.env` (passed to n8n by `docker-compose.yml`), then `docker compose --profile n8n up -d` again:

| Variable | Used by | Example |
|---|---|---|
| `SLACK_WEBHOOK_URL` | 02 | `https://hooks.slack.com/services/…` |
| `TEAMS_WEBHOOK_URL` | 02 | Teams incoming-webhook URL |
| `ALERT_EMAIL_TO` | 02 | `oncall@yourco.com` |
| `EXEC_DIGEST_TO` | 03 | `ceo@yourco.com, coo@yourco.com` |
| `ALERT_EMAIL_FROM` | 02, 03 | `ops-intel@yourco.com` |
| `DEFAULT_BRANCH_CODE` | 01 | `CAI-01` (if the inbox / number belongs to one branch) |
| `OPS_DASHBOARD_URL` | 02, 03 | Link target in alerts and emails |
| `OPS_API_KEY` | all | Comes from `API_KEY` automatically |

5. Route Ops Intel alerts into workflow 02. In `.env`:

```
ALERT_WEBHOOK_URL=http://n8n:5678/webhook/ops-intel-alerts
```

   Then `docker compose up -d api`. Every Critical escalation, SLA breach and `brief_ready` is now POSTed
   by the outbox dispatcher (with retries) to n8n.

6. **Activate** the workflows (toggle at the top right).

### WhatsApp (Meta Cloud API)

Point your Meta app's webhook to `https://<your-n8n-host>/webhook/ops-intel-whatsapp` (n8n must be
reachable over HTTPS, e.g. through a tunnel). Meta's one-time GET verification needs a separate webhook
node that answers `hub.challenge`; add it once when you register the app. Only `text` messages are
ingested. Media and status callbacks are ignored. The WhatsApp message id becomes the idempotency key,
so Meta's re-deliveries never create duplicate tickets.

### Avoiding a duplicate weekly brief

The API itself generates a brief every Monday at 08:00 (`BRIEF_CRON`). Workflow 03 runs at **08:05 with
`force_regenerate: false`**, so it picks up that cached brief (1-hour cache) instead of generating a
second one. You get one brief, delivered by email.

## How the templates are built and tested

- `build_workflows.py` generates the JSON (node ids are stable UUIDv5s) and validates structure: unique
  names and ids, every connection points to an existing node. The Code-node JavaScript lives in `code/*.js`.
- `test_code_nodes.mjs` runs each Code node exactly as n8n would (`$input`, `$env`) and chains it to a
  **live** Ops Intel API: a WhatsApp and an email message are normalized and ingested, re-delivered (they
  must come back as `duplicate_ignored`), a real outbox alert is formatted, and a real brief is turned
  into the digest email.

```bash
python n8n/build_workflows.py
OPS_API_URL=http://localhost:8080 node n8n/test_code_nodes.mjs
```

Node versions target n8n 1.x (`webhook` v2, `code` v2, `httpRequest` v4.2, `scheduleTrigger` v1.2,
`emailSend` v2.1, `emailReadImap` v2). Env access in nodes requires `N8N_BLOCK_ENV_ACCESS_IN_NODE=false`,
which the compose file sets.
