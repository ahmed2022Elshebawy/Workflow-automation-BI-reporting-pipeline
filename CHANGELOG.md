# Changelog

## 1.2.1
- Attribution check: a company KPI named in the same clause ("…and a drop in SLA compliance to
  74.4%") now legitimises its own numbers. Fixes a false rejection seen in a live OpenAI run that
  pushed a correct brief to the template fallback. "Delivery/Logistics volume rose to 46" is still
  caught: plain "volume"/"tickets" is not treated as naming the company total.

## 1.2.0
- **Attribution check** in the grounding guard: numbers in a clause that names a category, issue
  theme or branch must belong to that entity (`misattributed_number`). Found in a live OpenAI run
  where company totals were pinned on Delivery/Logistics. Prompt and repair message updated to match.
- Brief for a window with no tickets now returns a clean `422 NO_DATA_IN_WINDOW` instead of a 500.
- Dashboard: the KPI card says "No data this window" (not "No prior data") when only the current
  window is empty, and drops the dangling unit.
- Defaults: `OPENAI_MODEL=gpt-5.4-mini`, `LLM_TIMEOUT_S=60` (reasoning models were timing out).

## 1.1.0
- OpenAI provider next to Anthropic: forced function call, same schemas, guards and fallbacks.
  The provider is picked automatically from whichever API key is set.

## 1.0.0
- Ingestion, LLM triage, SLA tracking and escalation, SQL analytics, grounded executive brief,
  dashboard, n8n workflows, Docker Compose.
