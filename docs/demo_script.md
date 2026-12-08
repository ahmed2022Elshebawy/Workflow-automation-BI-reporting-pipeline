# 60-second live demo

**Before the interview (5 minutes earlier):**

```powershell
docker compose up -d            # or: .\scripts\ops.ps1 up
.\scripts\ops.ps1 reseed        # re-centre the 80-ticket story on today
```

Open **http://localhost:8080** in a full-screen browser at 100% zoom. Click **Generate executive brief**
once, so the brief panel is filled. Keep a second tab on **/docs** as a backup.

---

## The script

| Time | Do | Say |
|---|---|---|
| **0:00** | Dashboard, top of page | "This is Ops Intel. It triages customer complaints in English and Arabic, tracks SLAs and writes the weekly executive brief. The rule I designed it around: **the AI never does math.** Every number on this page comes from SQL." |
| **0:10** | Point at the 4 KPI cards and the red badges | "Volume is up week over week, SLA compliance dropped sharply (read the pp badge), and some open tickets are already past SLA. These deltas are computed in PostgreSQL, not by a model." |
| **0:18** | Scroll to **Tickets by category** → **Top recurring themes** | "The driver is logistics: late deliveries concentrated at **Smouha, ALX-02**, plus a cluster of **Critical fiber outages in Nasr City, CAI-01**." |
| **0:25** | Scroll up to the **AI Executive Brief**, point at the green **Verified grounded** badge | "Claude writes the brief, but only from a SQL snapshot. Then a grounding guard checks **every number** in the text against that snapshot. If one is made up, the model gets one repair attempt, then we fall back to a deterministic template. A hallucinated KPI never reaches the CEO." |
| **0:33** | Click an evidence chip, e.g. `top_issues.late_delivery` | "Every claim cites its source metric. Click it and you land on the evidence." |
| **0:38** | **Test live ingestion** → *Egyptian Arabic* sample → **Submit** | "Now a real complaint in Egyptian dialect…" (result appears) "…classified as Logistics, High, because it's a third contact, routed to the right team, an 8-hour SLA set, and a polite reply drafted **in Arabic**." |
| **0:47** | *English · area outage* sample → **Submit** | "An area-wide outage comes in as **Critical**. The escalation fired in the same database transaction as the ticket, so the alert can't be lost." |
| **0:53** | Close the drawer (Esc), click **Mark resolved** on that ticket in **Live tickets** | "Resolve it, and PostgreSQL computes the resolution time and whether SLA was met. The KPIs update live." |
| **0:58** | Pause | "No API key? The same pipeline runs offline with a bilingual rules engine. Ingestion never fails because of the AI. Happy to go into any layer." |

---

## Likely follow-up questions (one-line answers)

- **"How do you stop prompt injection?"** The ticket sits in `<ticket>` tags, forged tags are neutralised, the output is a forced schema, and every side-effecting decision (SLA, escalation) is deterministic code. → `docs/prompt_design.md` §3
- **"What if Claude is down?"** The SDK retries, then a rules engine takes over and marks the ticket for human review. There's a retriage endpoint once Claude is back.
- **"Why is the number check not enough?"** It proves a number exists, not that it's used correctly. That's why every claim cites evidence keys. An LLM-as-judge pass is the next layer.
- **"Does this scale?"** Several API replicas are fine: advisory locks elect one scheduler per job, the outbox uses `SKIP LOCKED`, and ingestion is idempotent.
- **"How do you test the SQL?"** A hand-computed fixture checks every KPI exactly, and the full seed is cross-checked against an independent Python computation. 111 tests on real PostgreSQL.
- **"Arabic dialects?"** The LLM handles dialect natively. The offline engine normalises spelling variants and Arabic-Indic digits and detects Egyptian and Gulf markers. Replies are in Modern Standard Arabic.

## If something goes wrong live

| Symptom | Recovery (5 seconds) |
|---|---|
| Dashboard numbers look stale or off-story | `.\scripts\ops.ps1 reseed`, then refresh |
| Brief says "Cached" | Tick **Force regenerate**, then click again |
| Browser shows an old version | **Ctrl + F5** |
| Page won't load | `docker compose ps`, then `docker compose up -d`. Backup: show `/docs` |
