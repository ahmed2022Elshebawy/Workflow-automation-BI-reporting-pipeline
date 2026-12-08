// Render the grounded executive brief (already validated server-side) as an HTML email.
const DASH = ($env.OPS_DASHBOARD_URL || "http://localhost:8080").replace(/\/$/, "");
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

return $input.all().map((item) => {
  const { statusCode, body } = item.json;
  if (statusCode !== 200 && statusCode !== 201) {
    throw new Error(`Brief request failed (HTTP ${statusCode}): ${JSON.stringify(body?.error || body).slice(0, 400)}`);
  }
  const b = body.brief;
  const list = (items, fn) => `<ul style="padding-left:18px;margin:6px 0 14px">${items.map((x) => `<li style="margin:4px 0">${fn(x)}</li>`).join("")}</ul>`;
  const badge = body.grounding.passed
    ? '<span style="background:#e8f5ea;color:#006c10;padding:2px 8px;border-radius:10px;font-size:12px">✓ Verified grounded</span>'
    : '<span style="background:#fdecea;color:#b3261e;padding:2px 8px;border-radius:10px;font-size:12px">⚠ Grounding issues — review</span>';
  const html = `<div style="font-family:system-ui,Segoe UI,sans-serif;max-width:640px;color:#191919">
    <p style="color:#666;font-size:13px;margin:0">Ops Intel · weekly executive brief · ${esc(body.window_days)}-day window · ${badge}</p>
    <h1 style="font-size:20px;line-height:1.35;margin:8px 0 4px">${esc(b.headline)}</h1>
    <p style="margin:0 0 16px;color:#666">Overall trend: <b>${esc(b.overall_trend)}</b></p>
    <h3 style="color:#006c10;margin-bottom:0">Key wins</h3>${list(b.key_wins, (p) => `<b>${esc(p.headline)}</b> — ${esc(p.detail)}`)}
    <h3 style="color:#b3261e;margin-bottom:0">Operational bottlenecks</h3>${list(b.operational_bottlenecks, (p) => `<b>${esc(p.headline)}</b> — ${esc(p.detail)}`)}
    <h3 style="margin-bottom:0">Root cause patterns</h3>${list(b.root_cause_patterns, (r) => `<b>${esc(r.pattern)}</b> — ${esc(r.explanation)}`)}
    <h3 style="margin-bottom:0">Top 3 actions</h3>
    <ol style="padding-left:18px;margin:6px 0 14px">${b.recommended_actions.map((a) => `<li style="margin:6px 0"><b>${esc(a.action)}</b><br><span style="color:#666;font-size:13px">${esc(a.owner_department)} · ${esc(a.time_horizon)} — ${esc(a.rationale)}</span></li>`).join("")}</ol>
    ${b.data_caveats.length ? `<p style="color:#666;font-size:12px">${b.data_caveats.map(esc).join("<br>")}</p>` : ""}
    <p><a href="${DASH}/">Open the live dashboard</a></p></div>`;
  return { json: { subject: `Ops Intel weekly brief: ${b.overall_trend} — ${b.headline}`.slice(0, 200), html, brief_id: body.id } };
});
