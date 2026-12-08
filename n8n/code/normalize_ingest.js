// Normalize an IMAP email or a Meta WhatsApp Cloud API webhook into Ops Intel's ingest payload.
// Output per item: { payload: {...IngestRequest}, idempotency_key }
const MAX_LEN = 10000;
const BRANCH = ($env.DEFAULT_BRANCH_CODE || "").trim() || undefined; // optional: one inbox per branch

function emailAddress(from) {
  if (!from) return {};
  if (typeof from === "object") {
    const v = (from.value && from.value[0]) || from;
    return { name: v.name || undefined, email: v.address || undefined };
  }
  const m = String(from).match(/^\s*"?([^"<]*)"?\s*<([^>]+)>\s*$/);
  return m ? { name: m[1].trim() || undefined, email: m[2].trim() } : { email: String(from).trim() };
}

const out = [];
for (const item of $input.all()) {
  const j = item.json || {};

  // ── WhatsApp (Meta Cloud API webhook) ──
  const value = j.body?.entry?.[0]?.changes?.[0]?.value;
  if (value?.messages?.length) {
    const contact = value.contacts?.[0];
    for (const msg of value.messages) {
      if (msg.type !== "text" || !msg.text?.body) continue; // ignore media/status events
      out.push({ json: {
        idempotency_key: `wa:${msg.id}`.slice(0, 128).replace(/[^\w.:-]/g, "_"),
        payload: {
          text: msg.text.body.slice(0, MAX_LEN),
          channel: "whatsapp",
          branch_code: BRANCH,
          customer: { name: contact?.profile?.name, phone: `+${msg.from}` },
          received_at: msg.timestamp ? new Date(Number(msg.timestamp) * 1000).toISOString() : undefined,
        },
      } });
    }
    continue;
  }
  if (j.body && j.headers) continue; // other webhook calls (e.g. status updates): nothing to ingest

  // ── Email (IMAP trigger) ──
  const subject = (j.subject || "").trim();
  const bodyText = (j.textPlain || j.text || (j.textHtml || j.html || "").replace(/<[^>]+>/g, " ")).trim();
  const text = [subject, bodyText].filter(Boolean).join("\n\n").replace(/\n{3,}/g, "\n\n").slice(0, MAX_LEN);
  if (text.length < 3) continue;
  const messageId = j.messageId || j.metadata?.["message-id"] || j.headers?.["message-id"] || `${subject}|${j.date}`;
  out.push({ json: {
    idempotency_key: `mail:${messageId}`.slice(0, 128).replace(/[^\w.:-]/g, "_"),
    payload: {
      text,
      channel: "email",
      branch_code: BRANCH,
      customer: emailAddress(j.from),
      received_at: j.date ? new Date(j.date).toISOString() : undefined,
    },
  } });
}
return out;
