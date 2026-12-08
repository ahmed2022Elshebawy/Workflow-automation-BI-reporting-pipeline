// Turn an Ops Intel outbox notification into Slack, Teams and email payloads.
const DASH = ($env.OPS_DASHBOARD_URL || "http://localhost:8080").replace(/\/$/, "");
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

return $input.all().map((item) => {
  const a = item.json.body || item.json; // webhook node v2 puts the POST body in .body
  const kind = a.kind || a.type;
  const titles = {
    critical_escalation: `🚨 Critical ticket ${a.ticket_number}`,
    sla_breach: `⏰ SLA breached · ${a.ticket_number}`,
    brief_ready: "📊 Weekly executive brief is ready",
  };
  const title = titles[kind] || `Ops Intel alert (${kind})`;
  const facts = kind === "brief_ready"
    ? [["Trend", a.overall_trend], ["Source", a.source], ["Grounded", a.grounding_passed ? "yes" : "NO — review"], ["Window", `${a.window_days} days`]]
    : [["Priority", a.priority], ["Category", a.category], ["Issue", a.issue_tag], ["Branch", a.branch_code || "—"],
       ["Department", a.department], ["SLA deadline", a.sla_deadline]];
  const summary = kind === "brief_ready" ? a.headline : a.summary;
  const link = kind === "brief_ready" ? `${DASH}/` : `${DASH}/api/tickets/${a.ticket_number}`;
  const color = { critical_escalation: "DC3C3D", sla_breach: "F18A59", brief_ready: "1B64BE" }[kind] || "666666";

  return { json: {
    kind,
    slack: {
      text: `${title}: ${summary}`,
      blocks: [
        { type: "header", text: { type: "plain_text", text: title.slice(0, 150) } },
        { type: "section", text: { type: "mrkdwn", text: `*${summary || ""}*` } },
        { type: "section", fields: facts.map(([k, v]) => ({ type: "mrkdwn", text: `*${k}*\n${v ?? "—"}` })) },
        { type: "actions", elements: [{ type: "button", text: { type: "plain_text", text: "Open in Ops Intel" }, url: link }] },
      ],
    },
    teams: {
      "@type": "MessageCard", "@context": "https://schema.org/extensions", themeColor: color, summary: title,
      sections: [{ activityTitle: title, activitySubtitle: summary, facts: facts.map(([name, value]) => ({ name, value: String(value ?? "—") })), markdown: true }],
      potentialAction: [{ "@type": "OpenUri", name: "Open in Ops Intel", targets: [{ os: "default", uri: link }] }],
    },
    email: {
      subject: `[Ops Intel] ${title}`,
      html: `<div style="font-family:system-ui,Segoe UI,sans-serif;max-width:560px">
        <h2 style="margin:0 0 8px;color:#${color}">${esc(title)}</h2>
        <p style="font-size:15px;margin:0 0 12px"><b>${esc(summary)}</b></p>
        <table style="border-collapse:collapse;font-size:14px">${facts.map(([k, v]) => `<tr><td style="padding:4px 12px 4px 0;color:#666">${esc(k)}</td><td style="padding:4px 0">${esc(v ?? "—")}</td></tr>`).join("")}</table>
        <p style="margin-top:16px"><a href="${esc(link)}">Open in Ops Intel</a></p></div>`,
    },
  } };
});
