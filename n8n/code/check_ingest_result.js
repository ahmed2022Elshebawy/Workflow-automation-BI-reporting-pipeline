// 201 → created, 409 IDEMPOTENCY_CONFLICT → duplicate delivery (safe to ignore), anything else → fail loudly.
return $input.all().map((item) => {
  const { statusCode, body } = item.json;
  if (statusCode === 201) {
    return { json: { outcome: "created", ticket_number: body.ticket_number, priority: body.triage.priority,
                     category: body.triage.category, escalated: body.escalation.triggered } };
  }
  if (statusCode === 409 && body?.error?.code === "IDEMPOTENCY_CONFLICT") {
    return { json: { outcome: "duplicate_ignored", ticket_number: body.error.details.ticket_number } };
  }
  throw new Error(`Ops Intel ingest failed (HTTP ${statusCode}): ${JSON.stringify(body?.error || body).slice(0, 500)}`);
});
