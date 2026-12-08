// Runs every n8n Code node exactly as n8n would ($input / $env), chained against a live Ops Intel API.
// Usage: OPS_API_URL=http://localhost:8080 node n8n/test_code_nodes.mjs
import { readFileSync } from "node:fs";
import assert from "node:assert/strict";

const API = process.env.OPS_API_URL || "http://localhost:8080";
const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor;
const run = (name, items, env = {}) =>
  new AsyncFunction("$input", "$env", readFileSync(new URL(`./code/${name}.js`, import.meta.url), "utf8"))(
    { all: () => items.map((json) => ({ json })) }, env);
const post = async (path, body, headers = {}) => {
  const r = await fetch(API + path, { method: "POST", headers: { "Content-Type": "application/json", ...headers }, body: JSON.stringify(body) });
  return { statusCode: r.status, body: await r.json() };
};

// 1) WhatsApp (Meta Cloud API) + email → normalized ingest payloads
const waMsgId = `wamid.TEST${Date.now()}`;
const wa = { body: { entry: [{ changes: [{ value: {
  contacts: [{ profile: { name: "Mona Adel" } }],
  messages: [
    { id: waMsgId, from: "201001112233", timestamp: String(Math.floor(Date.now() / 1000) - 60), type: "text",
      text: { body: "الراوتر بيعمل ريستارت لوحده كل شوية وعملت له إعادة ضبط مرتين" } },
    { id: "wamid.IMG", from: "201001112233", type: "image", image: {} },
  ] } }] }] }, headers: {} };
const mail = { from: '"Karim Hassan" <karim.hassan@example.com>', subject: "Charged twice",
  textPlain: "I was charged EGP 450 twice for my monthly bill.", date: new Date().toUTCString(),
  messageId: `<${Date.now()}@mail.example.com>` };
const normalized = await run("normalize_ingest", [wa, mail], { DEFAULT_BRANCH_CODE: "CAI-01" });
assert.equal(normalized.length, 2, "image message must be skipped");
assert.equal(normalized[0].json.payload.channel, "whatsapp");
assert.equal(normalized[0].json.payload.customer.phone, "+201001112233");
assert.equal(normalized[1].json.payload.customer.email, "karim.hassan@example.com");
assert.match(normalized[1].json.payload.text, /^Charged twice\n\nI was charged/);
console.log("✓ normalize_ingest:", normalized.map((n) => n.json.idempotency_key).join(", "));

// 2) POST each to the real API (twice → second must be a 409 duplicate) and run "Check result"
for (const n of normalized) {
  const first = await post("/api/tickets/ingest", n.json.payload, { "Idempotency-Key": n.json.idempotency_key });
  const again = await post("/api/tickets/ingest", n.json.payload, { "Idempotency-Key": n.json.idempotency_key });
  const [a, b] = await run("check_ingest_result", [first, again]);
  assert.equal(a.json.outcome, "created");
  assert.equal(b.json.outcome, "duplicate_ignored");
  console.log(`✓ ingest ${a.json.ticket_number}: ${a.json.category} / ${a.json.priority}; replay → ${b.json.outcome}`);
}
await assert.rejects(run("check_ingest_result", [{ statusCode: 422, body: { error: { code: "VALIDATION_ERROR" } } }]));
console.log("✓ check_ingest_result fails loudly on 4xx/5xx");

// 3) Alert fan-out from a real outbox notification payload
const notes = await (await fetch(`${API}/api/notifications?type=critical_escalation&limit=1`)).json();
const payload = { notification_id: notes.items[0].id, type: notes.items[0].type, ...notes.items[0].payload };
const [alert] = await run("format_alert", [{ body: payload, headers: {} }], { OPS_DASHBOARD_URL: "http://localhost:8080" });
assert.match(alert.json.slack.blocks[0].text.text, /Critical ticket TKT-/);
assert.equal(alert.json.teams["@type"], "MessageCard");
assert.match(alert.json.email.html, /Open in Ops Intel/);
console.log("✓ format_alert:", alert.json.email.subject);

// 4) Weekly digest from a real brief response
const brief = await post("/api/reports/executive-brief", { window_days: 7, force_regenerate: false });
const [digest] = await run("build_digest", [brief]);
assert.match(digest.json.subject, /^Ops Intel weekly brief: /);
assert.match(digest.json.html, /Top 3 actions/);
console.log("✓ build_digest:", digest.json.subject.slice(0, 110));
await assert.rejects(run("build_digest", [{ statusCode: 500, body: {} }]));
console.log("\nAll n8n Code-node checks passed.");
