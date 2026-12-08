/* Ops Intel — Executive Operations Command Center
 * Plain JS, no build step. Every number shown comes from the API exactly as returned
 * (computed in PostgreSQL); the browser never recalculates a KPI or a delta.
 * All user-provided text (tickets, summaries) is HTML-escaped before rendering.
 */
"use strict";

(() => {
  // ───────────────────────────── state & constants ─────────────────────────────
  const SLA_TARGET_PCT = 90;
  const REFRESH_MS = 30_000;
  const COLORS = {
    current: "#1b64be", // blue 550 — this window
    prior: "#84b9f3",   // blue 250 — previous window (ordinal pair, validated)
    grid: "#e7e7e7",
    axis: "#c2c2c2",
    ink: "#191919",
    muted: "#666666",
    critical: "#dc3c3d",
    serious: "#f18a59",
    warning: "#fbb315",
    good: "#0aac23",
  };
  const DEPT = {
    TECHNICAL_SUPPORT: "Technical Support",
    BILLING_FINANCE: "Billing & Finance",
    LOGISTICS: "Logistics",
    BRANCH_OPERATIONS: "Branch Operations",
    CUSTOMER_CARE: "Customer Care",
  };
  const SAMPLES = [
    {
      label: "Egyptian Arabic · late delivery",
      text: "الطلب بتاعي رقم ORD-551203 متأخر 5 أيام والمندوب مش بيرد عليا، ودي تالت مرة أكلمكم! عايز حل النهارده",
      branch: "ALX-02", channel: "whatsapp", name: "أحمد سمير",
    },
    {
      label: "Gulf Arabic · double charge",
      text: "السلام عليكم، انخصم مني 320 ريال مرتين على نفس الفاتورة وابغى ترجعون المبلغ الحين لو سمحتوا",
      branch: "RUH-01", channel: "whatsapp", name: "فيصل القحطاني",
    },
    {
      label: "English · area outage (Critical)",
      text: "URGENT: Internet completely down in Nasr City since 9am. All my neighbours in the building have no connection either. Account ACC-4471920.",
      branch: "CAI-01", channel: "email", name: "Karim Hassan",
    },
  ];

  const S = { window: 7, branch: "", feed: "all", meta: null, charts: {}, overview: null, lastBrief: null };

  // ───────────────────────────── helpers ─────────────────────────────
  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
  const ESC = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
  const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ESC[c]);
  const num = (v, unit = "") => (v === null || v === undefined ? "—" : `${typeof v === "number" && Math.abs(v) >= 1000 ? v.toLocaleString() : v}${unit}`);
  const store = {
    get: (k) => { try { return localStorage.getItem(k); } catch { return null; } },
    set: (k, v) => { try { localStorage.setItem(k, v); } catch { /* storage unavailable */ } },
  };
  const isArabic = (s) => /[؀-ۿ]/.test(s || "");
  const timeFmt = new Intl.DateTimeFormat(undefined, { hour: "2-digit", minute: "2-digit" });
  const dateTimeFmt = new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
  const dayFmt = new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric" });

  function timeAgo(iso) {
    const s = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000);
    if (s < 60) return "just now";
    if (s < 3600) return `${Math.floor(s / 60)}m ago`;
    if (s < 86400) return `${Math.floor(s / 3600)}h ago`;
    return `${Math.floor(s / 86400)}d ago`;
  }
  function dueIn(iso) {
    const mins = Math.round((new Date(iso).getTime() - Date.now()) / 60000);
    if (mins <= 0) return null;
    const h = Math.floor(mins / 60), m = mins % 60;
    return h >= 24 ? `${Math.floor(h / 24)}d ${h % 24}h` : h ? `${h}h ${m}m` : `${m}m`;
  }
  function qs(params) {
    const p = new URLSearchParams();
    Object.entries(params).forEach(([k, v]) => { if (v !== "" && v !== null && v !== undefined) p.append(k, v); });
    const s = p.toString();
    return s ? `?${s}` : "";
  }

  async function api(path, { method = "GET", body, retryAuth = true } = {}) {
    const headers = { Accept: "application/json" };
    if (body !== undefined) headers["Content-Type"] = "application/json";
    const key = store.get("opsintel.apiKey");
    if (key) headers["X-API-Key"] = key;
    const res = await fetch(path, { method, headers, body: body !== undefined ? JSON.stringify(body) : undefined });
    let data = null;
    try { data = await res.json(); } catch { /* empty body */ }
    if (res.status === 401 && retryAuth && method !== "GET") {
      const k = window.prompt("This API is protected. Enter the API key (X-API-Key):");
      if (k) { store.set("opsintel.apiKey", k.trim()); return api(path, { method, body, retryAuth: false }); }
    }
    if (!res.ok) {
      const err = new Error(data?.error?.message || `Request failed (HTTP ${res.status})`);
      Object.assign(err, { status: res.status, code: data?.error?.code, details: data?.error?.details });
      throw err;
    }
    return { data, status: res.status };
  }

  function toast(message, kind = "info") {
    const tone = { info: "border-hairline", good: "border-l-4 border-l-st-good", bad: "border-l-4 border-l-st-critical", warn: "border-l-4 border-l-st-warning" }[kind];
    const el = document.createElement("div");
    el.className = `pointer-events-auto rounded-lg border bg-white px-4 py-3 text-sm shadow-lg ${tone}`;
    el.setAttribute("role", "status");
    el.innerHTML = message;
    $("#toasts").appendChild(el);
    setTimeout(() => { el.style.transition = "opacity .3s"; el.style.opacity = "0"; setTimeout(() => el.remove(), 300); }, 5200);
  }

  function setBusy(btn, busy, label) {
    btn.disabled = busy;
    $(".spinner", btn)?.classList.toggle("hidden", !busy);
    if (label) $(".label", btn).textContent = label;
  }

  const ICON = {
    up: '<svg class="h-3 w-3" viewBox="0 0 12 12" aria-hidden="true"><path d="M6 2l4 6H2z" fill="currentColor"/></svg>',
    down: '<svg class="h-3 w-3" viewBox="0 0 12 12" aria-hidden="true"><path d="M6 10L2 4h8z" fill="currentColor"/></svg>',
    flat: '<svg class="h-3 w-3" viewBox="0 0 12 12" aria-hidden="true"><rect x="2" y="5" width="8" height="2" rx="1" fill="currentColor"/></svg>',
    check: '<svg class="h-4 w-4 shrink-0 text-st-good" viewBox="0 0 20 20" fill="currentColor" aria-hidden="true"><path fill-rule="evenodd" d="M10 18a8 8 0 100-16 8 8 0 000 16zm3.7-9.3a1 1 0 00-1.4-1.4L9 10.6 7.7 9.3a1 1 0 00-1.4 1.4l2 2a1 1 0 001.4 0l4-4z" clip-rule="evenodd"/></svg>',
    alert: '<svg class="h-4 w-4 shrink-0 text-st-critical" viewBox="0 0 20 20" fill="currentColor" aria-hidden="true"><path fill-rule="evenodd" d="M8.3 3.1c.7-1.3 2.7-1.3 3.4 0l6 11c.7 1.3-.3 2.9-1.7 2.9H4c-1.5 0-2.4-1.6-1.7-2.9l6-11zM10 7a1 1 0 00-1 1v3a1 1 0 102 0V8a1 1 0 00-1-1zm0 8a1 1 0 100-2 1 1 0 000 2z" clip-rule="evenodd"/></svg>',
    info: '<svg class="h-3.5 w-3.5 shrink-0" viewBox="0 0 20 20" fill="currentColor" aria-hidden="true"><path fill-rule="evenodd" d="M10 18a8 8 0 100-16 8 8 0 000 16zM9 9a1 1 0 112 0v5a1 1 0 11-2 0V9zm1-4a1 1 0 100 2 1 1 0 000-2z" clip-rule="evenodd"/></svg>',
    shield: '<svg class="h-3.5 w-3.5" viewBox="0 0 20 20" fill="currentColor" aria-hidden="true"><path fill-rule="evenodd" d="M10 1.9l7 2.6v5c0 4.3-3 7.7-7 8.6-4-.9-7-4.3-7-8.6v-5l7-2.6zm3.7 6.8a1 1 0 00-1.4-1.4L9 10.6 7.7 9.3a1 1 0 00-1.4 1.4l2 2a1 1 0 001.4 0l4-4z" clip-rule="evenodd"/></svg>',
    siren: '<svg class="h-4 w-4" viewBox="0 0 20 20" fill="currentColor" aria-hidden="true"><path d="M10 3a5 5 0 00-5 5v5h10V8a5 5 0 00-5-5zM3 15a1 1 0 000 2h14a1 1 0 100-2H3z"/></svg>',
  };

  // ───────────────────────────── header / meta ─────────────────────────────
  async function loadMeta() {
    const [meta, ready] = await Promise.allSettled([api("/api/meta"), api("/ready")]);
    const pills = [];
    if (meta.status === "fulfilled") {
      const m = (S.meta = meta.value.data);
      const live = m.llm.provider !== "mock";
      pills.push(`<span class="pill" title="${esc(m.llm.provider)} · ${esc(m.llm.model)}"><span class="dot ${live ? "bg-st-good" : "bg-slate-400"}"></span>${esc(m.llm.mode_label)}${live ? ` <span class="font-normal text-muted">${esc(m.llm.model)}</span>` : ""}</span>`);
      const sla = m.sla_policies.map((p) => `${esc(p.priority)} ${esc(p.resolution_hours)}h`).join(" · ");
      pills.push(`<span class="pill hidden md:inline-flex" title="Resolution SLA by priority (calendar hours)"><span class="text-muted">SLA</span> ${sla}</span>`);
      if (m.auth_required) pills.push('<span class="pill" title="Write actions need X-API-Key">API key on</span>');
      $("#app-version").textContent = `v${m.version}`;
      const options = m.branches.map((b) => `<option value="${esc(b.code)}">${esc(b.code)} · ${esc(b.name)}</option>`).join("");
      $("#branch-select").insertAdjacentHTML("beforeend", options);
      $("#sim-branch").insertAdjacentHTML("beforeend", options);
    } else {
      pills.push('<span class="pill"><span class="dot bg-st-critical"></span>API unreachable</span>');
    }
    const ok = ready.status === "fulfilled" && ready.value.data.status === "ready";
    pills.splice(1, 0, `<span class="pill"><span class="dot ${ok ? "bg-st-good" : "bg-st-critical"}"></span>${ok ? "Database healthy" : "Database unavailable"}</span>`);
    $("#status-pills").innerHTML = pills.join("");
  }

  // ───────────────────────────── KPI cards ─────────────────────────────
  function deltaBadge(k, { pp = false } = {}) {
    if (!k || k.direction === null || k.direction === undefined) {
      const noCurrent = k && (k.current === null || k.current === undefined) && k.prior !== null && k.prior !== undefined;
      return `<span class="badge badge-neutral">${noCurrent ? "No data this window" : "No prior data"}</span>`;
    }
    const value = pp ? k.wow_change_pp : k.wow_change_pct;
    const tone = k.assessment === "improved" ? "badge-good" : k.assessment === "worsened" ? "badge-bad" : "badge-neutral";
    const icon = ICON[k.direction] || ICON.flat;
    const text = value === null || value === undefined ? (k.direction === "up" ? "New" : "—") : `${Math.abs(value)}${pp ? " pp" : "%"}`;
    const sr = `${k.assessment || "unchanged"} versus the previous ${S.window} days`;
    return `<span class="badge ${tone}" title="${esc(sr)}">${icon}${esc(text)}<span class="sr-only"> ${esc(sr)}</span></span>`;
  }

  function kpiCard(id, label, k, { unit = "", pp = false, extra = "" } = {}) {
    const el = $(`#kpi-${id}`);
    el.innerHTML = `
      <div class="flex items-start justify-between gap-2">
        <h3 class="text-[13px] font-medium text-muted">${esc(label)}</h3>
        ${deltaBadge(k, { pp })}
      </div>
      <p class="mt-2 text-[32px] font-semibold leading-none tracking-tight text-ink">${esc(num(k?.current))}${k?.current === null || k?.current === undefined ? "" : `<span class="ml-1 text-lg font-medium text-muted">${esc(unit)}</span>`}</p>
      <p class="mt-2 text-xs text-muted">vs ${esc(num(k?.prior, unit ? ` ${unit}`.replace(" %", "%") : ""))} in the previous ${S.window} days</p>
      ${extra}`;
  }

  function renderKpis(ov) {
    const k = ov.kpis, risk = ov.sla_risk;
    kpiCard("total_tickets", "Total tickets", k.total_tickets);
    const riskPills = `
      <div class="mt-3 flex flex-wrap gap-1.5">
        <span class="badge ${risk.open_breached ? "badge-bad" : "badge-neutral"}">${risk.open_breached ? ICON.alert.replace("h-4 w-4", "h-3 w-3") : ""}${esc(risk.open_breached)} past SLA</span>
        <span class="badge ${risk.due_next_4h ? "badge-warn" : "badge-neutral"}">${esc(risk.due_next_4h)} due ≤ 4h</span>
      </div>`;
    kpiCard("open_backlog", "Open backlog", k.open_backlog, { extra: riskPills });
    kpiCard("avg_resolution_hours", "Avg resolution time", k.avg_resolution_hours, { unit: "h" });
    const sla = k.sla_compliance_rate_pct;
    const v = typeof sla.current === "number" ? sla.current : null;
    const fill = v === null ? COLORS.axis : v >= SLA_TARGET_PCT ? COLORS.current : v >= 75 ? COLORS.warning : COLORS.critical;
    const meter = `
      <div class="mt-3">
        <div class="meter bg-[#cce3fd]" role="meter" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${esc(v ?? 0)}" aria-label="SLA compliance against target">
          <div class="h-full rounded-full" style="width:${Math.min(100, Math.max(0, v ?? 0))}%;background:${fill}"></div>
          <div class="absolute inset-y-[-3px] w-0.5 rounded bg-ink" style="left:${SLA_TARGET_PCT}%" title="Target"></div>
        </div>
        <p class="mt-1.5 flex justify-between text-[11px] text-muted"><span>${v !== null && v >= SLA_TARGET_PCT ? "On target" : "Below target"}</span><span>Target ${SLA_TARGET_PCT}%</span></p>
      </div>`;
    kpiCard("sla_compliance_rate_pct", "SLA compliance", sla, { unit: "%", pp: true, extra: meter });
  }

  // ───────────────────────────── charts ─────────────────────────────
  function barChart(key, canvasId, rows, labelKey) {
    S.charts[key]?.destroy();
    const ctx = document.getElementById(canvasId);
    const common = { borderRadius: 4, borderSkipped: "start", barPercentage: 0.82, categoryPercentage: 0.72, maxBarThickness: 14 };
    S.charts[key] = new Chart(ctx, {
      type: "bar",
      data: {
        labels: rows.map((r) => r[labelKey]),
        datasets: [
          { label: `This ${S.window}d`, data: rows.map((r) => r.current), backgroundColor: COLORS.current, ...common },
          { label: `Previous ${S.window}d`, data: rows.map((r) => r.prior), backgroundColor: COLORS.prior, ...common },
        ],
      },
      options: {
        indexAxis: "y",
        responsive: true,
        maintainAspectRatio: false,
        animation: { duration: 250 },
        interaction: { mode: "index", axis: "y", intersect: false },
        plugins: {
          legend: { position: "top", align: "start", labels: { boxWidth: 10, boxHeight: 10, useBorderRadius: true, borderRadius: 2, color: COLORS.muted, font: { size: 12 } } },
          tooltip: {
            backgroundColor: "#ffffff", titleColor: COLORS.ink, bodyColor: COLORS.ink, footerColor: COLORS.muted,
            borderColor: COLORS.grid, borderWidth: 1, padding: 10, boxPadding: 4, usePointStyle: true,
            callbacks: {
              footer: (items) => {
                const r = rows[items[0].dataIndex];
                const pct = r.wow_change_pct === null ? "n/a" : `${r.wow_change_pct > 0 ? "+" : ""}${r.wow_change_pct}%`;
                return `Change: ${r.change > 0 ? "+" : ""}${r.change} (${pct}) · share ${r.share_pct ?? 0}%`;
              },
            },
          },
        },
        scales: {
          x: { beginAtZero: true, grid: { color: COLORS.grid }, border: { display: false }, ticks: { precision: 0, color: COLORS.muted, font: { size: 11 } } },
          y: { grid: { display: false }, border: { color: COLORS.axis }, ticks: { color: COLORS.ink, font: { size: 12 } } },
        },
      },
    });
  }

  function breakdownTable(rows, labelKey, title) {
    return `<table class="data-table text-xs"><caption class="sr-only">${esc(title)}</caption>
      <thead><tr><th>${esc(labelKey === "category" ? "Category" : "Priority")}</th><th class="num">This ${S.window}d</th><th class="num">Prev ${S.window}d</th><th class="num">Change</th><th class="num">WoW</th><th class="num">Share</th></tr></thead>
      <tbody>${rows.map((r) => `<tr><td>${esc(r[labelKey])}</td><td class="num">${esc(r.current)}</td><td class="num">${esc(r.prior)}</td><td class="num">${r.change > 0 ? "+" : ""}${esc(r.change)}</td><td class="num">${r.wow_change_pct === null ? "—" : esc(`${r.wow_change_pct}%`)}</td><td class="num">${esc(num(r.share_pct, "%"))}</td></tr>`).join("")}</tbody></table>`;
  }

  function renderCharts(ov) {
    barChart("cat", "cat-canvas", ov.by_category, "category");
    barChart("prio", "prio-canvas", ov.by_priority, "priority");
    $("#cat-table").innerHTML = breakdownTable(ov.by_category, "category", "Tickets by category");
    $("#prio-table").innerHTML = breakdownTable(ov.by_priority, "priority", "Tickets by priority");

    const mover = ov.by_category.filter((r) => r.change > 0).sort((a, b) => b.change - a.change)[0];
    $("#cat-callout").innerHTML = mover
      ? `Biggest mover: <span class="font-semibold text-ink">${esc(mover.category)}</span> <span class="badge badge-bad ml-1">${ICON.up}${mover.wow_change_pct === null ? "new" : esc(`${mover.wow_change_pct}%`)}</span> <span class="ml-1">${esc(mover.prior)} → ${esc(mover.current)} tickets</span>`
      : "No category grew versus the previous window";

    const r = ov.sla_risk;
    const item = (color, label, value, hint) => `
      <li class="flex items-center gap-2.5 rounded-lg border border-hairline px-3 py-2">
        <span class="h-2.5 w-2.5 shrink-0 rounded-sm" style="background:${color}" aria-hidden="true"></span>
        <span class="flex-1 text-xs text-muted">${esc(label)}${hint ? `<span class="block text-[11px]">${esc(hint)}</span>` : ""}</span>
        <span class="text-base font-semibold tabular-nums text-ink">${esc(value)}</span>
      </li>`;
    $("#sla-risk").innerHTML = [
      item(COLORS.critical, "Past SLA (open)", r.open_breached, "Critical status"),
      item(COLORS.warning, "Due within 4h", r.due_next_4h, "Warning status"),
      item(COLORS.serious, "Open Critical", r.open_critical, `${r.open_critical_breached} already past SLA`),
      item("#c2c2c2", "Needs human review", r.open_needing_review),
      item("#c2c2c2", "Oldest open ticket", `${num(r.oldest_open_hours)}h`),
    ].join("");
  }

  // ───────────────────────────── tables ─────────────────────────────
  function changeCell(change, pct) {
    if (!change) return '<span class="text-muted">0</span>';
    const worse = change > 0; // more complaints = worse
    return `<span class="inline-flex items-center gap-1 font-semibold ${worse ? "text-bad" : "text-good"}">${worse ? ICON.up : ICON.down}${change > 0 ? "+" : ""}${esc(change)}</span>
            <span class="block text-[11px] text-muted">${pct === null ? "new" : esc(`${pct > 0 ? "+" : ""}${pct}%`)}</span>`;
  }

  function renderThemes(th) {
    const rows = th.themes;
    if (!rows.length) { $("#themes-table").innerHTML = '<tbody><tr><td class="py-8 text-center text-muted">No tickets in this window</td></tr></tbody>'; return; }
    $("#themes-table").innerHTML = `
      <thead><tr><th>Theme</th><th>Top branches</th><th class="num">This ${S.window}d</th><th class="num">Prev</th><th class="num">Change</th><th>Latest summary</th></tr></thead>
      <tbody>${rows.map((t) => `
        <tr id="theme-${esc(t.issue_tag)}" class="transition-colors">
          <td class="min-w-[160px]"><p class="font-medium text-ink">${esc(t.label_en)}</p>
            <p class="mt-1 flex flex-wrap items-center gap-1"><span class="chip">${esc(t.issue_tag)}</span><span class="text-[11px] text-muted">${esc(t.category)}</span></p></td>
          <td class="min-w-[120px]"><div class="flex flex-wrap gap-1">${t.top_branches.map((b) => `<button type="button" class="chip" data-jump="branch_hotspots.${esc(b.branch_code)}">${esc(b.branch_code)} · ${esc(b.count)}</button>`).join("") || '<span class="text-muted">—</span>'}</div></td>
          <td class="num font-semibold">${esc(t.current)}</td>
          <td class="num text-muted">${esc(t.prior)}</td>
          <td class="num">${changeCell(t.change, t.wow_change_pct)}</td>
          <td class="min-w-[240px] max-w-[380px]">
            ${t.sample_summaries[0] ? `<p class="line-clamp-2 text-xs text-ink">${esc(t.sample_summaries[0])}</p>` : ""}
            ${t.sample_summaries_localized[0] ? `<p class="rtl mt-1 line-clamp-2 text-xs text-muted" dir="rtl" lang="ar">${esc(t.sample_summaries_localized[0])}</p>` : ""}
          </td>
        </tr>`).join("")}</tbody>`;
  }

  function renderBranches(br) {
    $("#branches-table").innerHTML = `
      <thead><tr><th>Branch</th><th class="num">Tickets</th><th class="num">WoW</th><th class="num">SLA %</th><th class="num">Open</th><th class="num">Past SLA</th><th>Top theme</th></tr></thead>
      <tbody>${br.branches.map((b) => `
        <tr id="branch-${esc(b.branch_code)}" class="transition-colors">
          <td class="whitespace-nowrap"><p class="font-medium">${esc(b.branch_code)}</p><p class="text-[11px] text-muted">${esc(b.branch_name)} · ${esc(b.city)}</p></td>
          <td class="num"><span class="font-semibold">${esc(b.current)}</span><span class="block text-[11px] text-muted">prev ${esc(b.prior)}</span></td>
          <td class="num">${b.wow_change_pct === null ? '<span class="text-muted">—</span>' : `<span class="font-medium ${b.change > 0 ? "text-bad" : b.change < 0 ? "text-good" : "text-muted"}">${b.wow_change_pct > 0 ? "+" : ""}${esc(b.wow_change_pct)}%</span>`}</td>
          <td class="num">${esc(num(b.sla_compliance_rate_pct, "%"))}</td>
          <td class="num">${esc(b.open_backlog)}</td>
          <td class="num">${b.open_breached ? `<span class="badge badge-bad">${esc(b.open_breached)}</span>` : '<span class="text-muted">0</span>'}</td>
          <td>${b.top_issue_tag ? `<button type="button" class="chip" data-jump="top_issues.${esc(b.top_issue_tag)}">${esc(b.top_issue_tag)} · ${esc(b.top_issue_tag_count)}</button>` : '<span class="text-muted">—</span>'}</td>
        </tr>`).join("")}</tbody>`;
  }

  // ───────────────────────────── dashboard load ─────────────────────────────
  async function loadDashboard({ quiet = false } = {}) {
    const p = { window_days: S.window, branch_code: S.branch };
    try {
      const [ov, th, br] = await Promise.all([
        api(`/api/analytics/overview${qs(p)}`),
        api(`/api/analytics/themes${qs({ ...p, limit: 6 })}`),
        api(`/api/analytics/branches${qs(p)}`),
      ]);
      S.overview = ov.data;
      renderKpis(ov.data);
      renderCharts(ov.data);
      renderThemes(th.data);
      renderBranches(br.data);
      const c = ov.data.current_period, pr = ov.data.prior_period;
      $("#period-label").textContent = `This window ${dayFmt.format(new Date(c.start))} – ${dayFmt.format(new Date(c.end))} vs ${dayFmt.format(new Date(pr.start))} – ${dayFmt.format(new Date(pr.end))}`;
      $("#scope-label").textContent = S.branch ? `Branch ${S.branch}` : "All branches";
      $("#updated-at").textContent = `updated ${timeFmt.format(new Date())}`;
    } catch (e) {
      if (!quiet) toast(`<b>Could not load analytics.</b> ${esc(e.message)}`, "bad");
    }
  }

  // ───────────────────────────── executive brief ─────────────────────────────
  function evidenceChips(keys) {
    return `<div class="mt-1.5 flex flex-wrap gap-1">${(keys || []).map((k) => `<button type="button" class="chip max-w-full break-all text-left" data-jump="${esc(k)}" title="Show this metric on the dashboard">${esc(k)}</button>`).join("")}</div>`;
  }

  function trendBadge(t) {
    const tone = { Improving: "badge-good", Deteriorating: "badge-bad", Mixed: "badge-warn", Stable: "badge-neutral" }[t] || "badge-neutral";
    const icon = { Improving: ICON.up, Deteriorating: ICON.down, Mixed: ICON.flat, Stable: ICON.flat }[t] || "";
    return `<span class="badge ${tone}">${icon}${esc(t)}</span>`;
  }

  function renderBrief(rec) {
    S.lastBrief = rec;
    const b = rec.brief;
    const isLlm = rec.source === "llm";
    const grounded = rec.grounding.passed
      ? `<span class="badge badge-good" title="Every number in this brief was found in the SQL metrics snapshot">${ICON.shield}Verified grounded</span>`
      : `<span class="badge badge-bad" title="${esc(rec.grounding.issues.length)} grounding issue(s) — review the numbers">${ICON.alert.replace("h-4 w-4", "h-3.5 w-3.5").replace("text-st-critical", "")}Ungrounded · review</span>`;
    const source = isLlm
      ? `<span class="badge badge-info" title="Narrative written by the LLM from the SQL snapshot">AI · ${esc(rec.model || "")}</span>`
      : `<span class="badge badge-warn" title="Deterministic template built from the same SQL snapshot (offline mode or LLM fallback)">Template${S.meta?.llm?.provider && S.meta.llm.provider !== "mock" ? " fallback" : " · offline"}</span>`;
    $("#brief-badges").innerHTML = `
      ${trendBadge(b.overall_trend)} ${grounded} ${source}
      ${rec.cached ? '<span class="badge badge-neutral">Cached</span>' : ""}
      <span class="text-xs text-muted">${esc(dateTimeFmt.format(new Date(rec.created_at)))} · ${esc(rec.window_days)}-day window · ${esc(rec.trigger)}</span>`;

    const point = (p, icon) => `
      <li class="flex gap-2.5">${icon}<div class="min-w-0"><p class="text-sm font-medium text-ink">${esc(p.headline)}</p>
        <p class="mt-0.5 text-sm text-muted">${esc(p.detail)}</p>${evidenceChips(p.evidence_metric_keys)}</div></li>`;

    $("#brief-body").innerHTML = `
      <p class="text-xl font-semibold leading-snug tracking-tight text-ink">${esc(b.headline)}</p>

      <div class="mt-5 grid grid-cols-1 gap-5 md:grid-cols-2">
        <section><h3 class="mb-2.5 text-xs font-semibold uppercase tracking-wide text-good">Key wins</h3>
          <ul class="space-y-3">${b.key_wins.map((p) => point(p, ICON.check)).join("")}</ul></section>
        <section><h3 class="mb-2.5 text-xs font-semibold uppercase tracking-wide text-bad">Operational bottlenecks</h3>
          <ul class="space-y-3">${b.operational_bottlenecks.map((p) => point(p, ICON.alert)).join("")}</ul></section>
      </div>

      <section class="mt-6"><h3 class="mb-2.5 text-xs font-semibold uppercase tracking-wide text-muted">Root cause patterns</h3>
        <div class="grid grid-cols-1 gap-3 lg:grid-cols-${Math.min(3, b.root_cause_patterns.length)}">
          ${b.root_cause_patterns.map((r) => `
            <div class="rounded-lg border border-hairline bg-page/60 p-3.5">
              <div class="flex items-start justify-between gap-2"><p class="text-sm font-semibold text-ink">${esc(r.pattern)}</p>
                <span class="badge ${r.confidence === "high" ? "badge-info" : "badge-neutral"}">${esc(r.confidence)} confidence</span></div>
              <p class="mt-1 text-sm text-muted">${esc(r.explanation)}</p>
              <div class="mt-2 flex flex-wrap gap-1">${r.supporting_issue_tags.map((t) => `<button type="button" class="chip border-accent/30 text-accent" data-jump="top_issues.${esc(t)}">#${esc(t)}</button>`).join("")}
                ${r.affected_categories.map((c) => `<span class="badge badge-neutral">${esc(c)}</span>`).join("")}</div>
              ${evidenceChips(r.evidence_metric_keys)}
            </div>`).join("")}
        </div></section>

      <section class="mt-6"><h3 class="mb-2.5 text-xs font-semibold uppercase tracking-wide text-muted">Top 3 recommended management actions</h3>
        <ol class="space-y-2.5">
          ${b.recommended_actions.map((a) => `
            <li class="flex gap-3 rounded-lg border border-hairline p-3.5">
              <span class="flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-accent text-sm font-semibold text-white">${esc(a.rank)}</span>
              <div class="min-w-0 flex-1">
                <div class="flex flex-wrap items-center gap-2"><p class="text-sm font-semibold text-ink">${esc(a.action)}</p></div>
                <div class="mt-1.5 flex flex-wrap gap-1.5"><span class="badge badge-info">${esc(DEPT[a.owner_department] || a.owner_department)}</span>
                  <span class="badge ${a.time_horizon.startsWith("Immediate") ? "badge-bad" : "badge-neutral"}">${esc(a.time_horizon)}</span></div>
                <p class="mt-1.5 text-sm text-muted">${esc(a.rationale)}</p>
                <p class="mt-1 text-xs italic text-muted">Expected impact: ${esc(a.expected_impact)}</p>
                ${evidenceChips(a.evidence_metric_keys)}
              </div>
            </li>`).join("")}
        </ol></section>

      ${b.data_caveats.length ? `<section class="mt-5 rounded-lg bg-page px-3.5 py-2.5"><ul class="space-y-1">${b.data_caveats.map((c) => `<li class="flex gap-1.5 text-xs text-muted">${ICON.info}<span>${esc(c)}</span></li>`).join("")}</ul></section>` : ""}`;
  }

  function briefEmpty() {
    $("#brief-badges").innerHTML = "";
    $("#brief-body").innerHTML = `
      <div class="flex flex-col items-center py-10 text-center">
        <p class="text-sm font-medium text-ink">No executive brief for a ${S.window}-day window yet</p>
        <p class="mt-1 max-w-md text-sm text-muted">Generate one: the SQL engine computes every KPI, the LLM writes the narrative, and the grounding guard verifies every number.</p>
        <button type="button" class="btn-primary mt-4" data-action="generate-brief">Generate executive brief</button>
      </div>`;
  }

  async function loadBrief() {
    try {
      const { data: list } = await api(`/api/reports/executive-briefs${qs({ limit: 1, window_days: S.window })}`);
      if (!list.items.length) { briefEmpty(); return; }
      const { data } = await api(`/api/reports/executive-briefs/${encodeURIComponent(list.items[0].id)}`);
      renderBrief({ ...data, cached: false });
    } catch (e) {
      $("#brief-body").innerHTML = `<p class="text-sm text-bad">Could not load the brief: ${esc(e.message)}</p>`;
    }
  }

  async function generateBrief() {
    const btn = $("#generate-brief");
    setBusy(btn, true, "Generating…");
    $("#brief-body").classList.add("opacity-50");
    try {
      const { data, status } = await api("/api/reports/executive-brief", {
        method: "POST", body: { window_days: S.window, force_regenerate: $("#force-toggle").checked },
      });
      renderBrief(data);
      if (status === 200) toast(`Showing the brief generated at <b>${esc(timeFmt.format(new Date(data.created_at)))}</b> (cached). Tick <i>Force regenerate</i> for a fresh one.`, "info");
      else toast(`<b>Executive brief ready.</b> ${data.grounding.passed ? "Every number verified against SQL." : "Grounding issues flagged."}`, data.grounding.passed ? "good" : "warn");
      $("#brief-panel").scrollIntoView({ behavior: "smooth", block: "start" });
    } catch (e) {
      toast(`<b>Brief failed.</b> ${esc(e.message)}`, "bad");
    } finally {
      setBusy(btn, false, "Generate executive brief");
      $("#brief-body").classList.remove("opacity-50");
    }
  }

  // Evidence-key navigation: kpis.x → KPI card, top_issues.tag → theme row, branch_hotspots.CODE → branch row …
  function jumpTo(key) {
    const [root, a] = String(key).split(".");
    const targets = {
      kpis: [a && `#kpi-${a}`, "#kpi-row"],
      by_category: ["#chart-category"],
      by_priority: ["#chart-priority"],
      top_issues: [a && `#theme-${a}`, "#themes-panel"],
      branch_hotspots: [a && `#branch-${a}`, "#branches-panel"],
      sla_risk: ["#chart-priority"],
      sla_policy_hours: ["#status-pills"],
      period: ["#period-label"],
    }[root] || [];
    const el = targets.filter(Boolean).map((s) => { try { return $(s); } catch { return null; } }).find(Boolean);
    if (!el) { toast(`<span class="font-mono text-xs">${esc(key)}</span> is not visible with the current filter.`, "info"); return; }
    el.scrollIntoView({ behavior: "smooth", block: "center" });
    const cls = el.tagName === "TR" ? "bg-[#e8f1fc]" : "flash";
    el.classList.remove(cls); void el.offsetWidth; el.classList.add(cls);
    setTimeout(() => el.classList.remove(cls), 1800);
  }

  // ───────────────────────────── live feed ─────────────────────────────
  function feedItem(t) {
    const open = t.status === "open" || t.status === "in_progress";
    const summary = t.language === "ar" ? t.short_summary_localized : t.short_summary;
    const due = open ? dueIn(t.sla_deadline) : null;
    const sla = !open
      ? '<span class="badge badge-good">Resolved</span>'
      : t.is_breached ? '<span class="badge badge-bad">Past SLA</span>'
      : `<span class="badge badge-neutral">Due in ${esc(due || "—")}</span>`;
    return `
      <li class="px-4 py-3 transition-colors hover:bg-page/60" data-id="${esc(t.id)}">
        <div class="flex flex-wrap items-center gap-1.5 text-[11px] text-muted">
          <span class="prio prio-${esc(t.priority)}">${esc(t.priority)}</span>
          <span class="font-mono text-ink">${esc(t.ticket_number)}</span>
          <span>· ${esc(timeAgo(t.created_at))}</span>
          ${t.branch_code ? `<span>· ${esc(t.branch_code)}</span>` : ""}
          <span>· ${esc(t.channel)}</span>
          <span class="rounded bg-page px-1 font-semibold uppercase ring-1 ring-inset ring-hairline">${esc(t.language)}</span>
          <span class="ml-auto capitalize">${esc(t.status.replace("_", " "))}</span>
        </div>
        <p class="mt-1.5 text-sm leading-snug text-ink ${isArabic(summary) ? "rtl" : ""}" dir="auto">${esc(summary)}</p>
        <div class="mt-2 flex flex-wrap items-center gap-1.5">
          ${sla}
          <span class="chip">${esc(t.issue_tag)}</span>
          ${t.requires_human_review ? '<span class="badge badge-warn">Review</span>' : ""}
          ${open ? `<button type="button" class="btn-ghost ml-auto" data-resolve="${esc(t.id)}" data-number="${esc(t.ticket_number)}">Mark resolved</button>` : ""}
        </div>
      </li>`;
  }

  async function loadFeed() {
    const params = { limit: 15, branch_code: S.branch, priority: S.feed === "critical" ? "Critical" : "" };
    try {
      const { data } = await api(`/api/tickets${qs(params)}`);
      $("#feed-list").innerHTML = data.items.length
        ? data.items.map(feedItem).join("")
        : '<li class="px-4 py-10 text-center text-sm text-muted">No tickets match this filter</li>';
    } catch (e) {
      $("#feed-list").innerHTML = `<li class="p-4 text-sm text-bad">Could not load tickets: ${esc(e.message)}</li>`;
    }
  }

  async function markResolved(btn) {
    const id = btn.dataset.resolve;
    btn.disabled = true;
    btn.textContent = "Resolving…";
    try {
      const { data } = await api(`/api/tickets/${encodeURIComponent(id)}/status`, {
        method: "PATCH", body: { status: "resolved", note: "Resolved from the executive dashboard", actor: "dashboard" },
      });
      const met = data.sla.sla_met;
      toast(`<b>${esc(data.ticket_number)} resolved</b> in ${esc(num(data.sla.resolution_hours))}h · ${met ? '<span class="text-good font-semibold">SLA met</span>' : '<span class="text-bad font-semibold">SLA breached</span>'}. KPIs refreshed.`, met ? "good" : "warn");
      await Promise.all([loadFeed(), loadDashboard({ quiet: true })]);
    } catch (e) {
      btn.disabled = false;
      btn.textContent = "Mark resolved";
      toast(`<b>Could not resolve.</b> ${esc(e.message)}`, "bad");
    }
  }

  // ───────────────────────────── simulator ─────────────────────────────
  function openSimulator(open) {
    $("#simulator").classList.toggle("is-open", open);
    $("#simulator").setAttribute("aria-hidden", String(!open));
    $("#sim-backdrop").classList.toggle("hidden", !open);
    if (open) setTimeout(() => $("#sim-text").focus(), 200);
  }

  function renderSimResult(d) {
    const t = d.triage, esc_ = d.escalation;
    const sourceLabel = { llm: `AI · ${S.meta?.llm?.model || "LLM"}`, mock: "Offline mock classifier", rules_fallback: "Rules fallback — needs review" }[t.source] || t.source;
    const ent = Object.entries(t.entities || {}).filter(([, v]) => v && (!Array.isArray(v) || v.length));
    const fact = (label, value) => `<div><dt class="text-[11px] uppercase tracking-wide text-muted">${esc(label)}</dt><dd class="mt-0.5 text-sm font-medium text-ink">${value}</dd></div>`;
    $("#sim-result").innerHTML = `
      <div class="mt-2 rounded-xl border border-hairline">
        ${esc_.triggered
          ? `<div class="flex items-center gap-2 rounded-t-xl bg-st-critical px-4 py-2.5 text-sm font-semibold text-white">${ICON.siren} Critical escalation fired · alert #${esc(esc_.notification_id)} queued to the outbox</div>`
          : `<div class="rounded-t-xl bg-page px-4 py-2.5 text-sm text-muted">No escalation · priority ${esc(t.priority)}</div>`}
        <div class="space-y-4 p-4">
          <div class="flex flex-wrap items-center gap-2">
            <span class="font-mono text-sm font-semibold">${esc(d.ticket_number)}</span>
            <span class="prio prio-${esc(t.priority)}">${esc(t.priority)}</span>
            <span class="badge badge-neutral">${esc(sourceLabel)}</span>
            ${t.requires_human_review ? '<span class="badge badge-warn">Human review</span>' : ""}
          </div>
          <dl class="grid grid-cols-2 gap-x-4 gap-y-3">
            ${fact("Category", esc(t.category))}
            ${fact("Department", esc(DEPT[t.recommended_department] || t.recommended_department))}
            ${fact("Issue tag", `<span class="chip">${esc(t.issue_tag)}</span>`)}
            ${fact("Sentiment", esc(t.sentiment))}
            ${fact("Language", t.detected_language === "ar" ? "Arabic" : "English")}
            ${fact("Confidence", esc(t.confidence || "—"))}
            ${fact("SLA deadline", `${esc(dateTimeFmt.format(new Date(d.sla.sla_deadline)))} <span class="font-normal text-muted">(${esc(d.sla.policy_resolution_hours)}h policy)</span>`)}
            ${fact("Branch", esc(d.branch ? `${d.branch.code} · ${d.branch.name}` : "—"))}
          </dl>
          <div><p class="text-[11px] uppercase tracking-wide text-muted">Summary (EN)</p><p class="mt-0.5 text-sm">${esc(t.short_summary)}</p></div>
          ${t.detected_language === "ar" ? `<div><p class="text-[11px] uppercase tracking-wide text-muted">Summary (AR)</p><p class="rtl mt-0.5 text-sm" dir="rtl" lang="ar">${esc(t.short_summary_localized)}</p></div>` : ""}
          <div>
            <div class="flex items-center justify-between"><p class="text-[11px] uppercase tracking-wide text-muted">Suggested reply · customer's language</p>
              <button type="button" class="btn-ghost" id="copy-reply">Copy</button></div>
            <p id="reply-text" class="${isArabic(t.suggested_reply) ? "rtl" : ""} mt-1 rounded-lg bg-[#e8f1fc] px-3 py-2.5 text-sm leading-relaxed text-ink" dir="auto">${esc(t.suggested_reply)}</p>
          </div>
          <div><p class="text-[11px] uppercase tracking-wide text-muted">Suggested internal action</p><p class="mt-0.5 text-sm text-muted">${esc(t.suggested_action)}</p></div>
          ${ent.length ? `<div><p class="text-[11px] uppercase tracking-wide text-muted">Entities (verbatim)</p><div class="mt-1 flex flex-wrap gap-1">${ent.map(([k, v]) => `<span class="chip" dir="auto">${esc(k.replace(/_/g, " "))}: ${esc(Array.isArray(v) ? v.join(", ") : v)}</span>`).join("")}</div></div>` : ""}
          ${t.priority_rationale ? `<p class="text-xs text-muted"><span class="font-medium text-ink">Why this priority:</span> ${esc(t.priority_rationale)}</p>` : ""}
        </div>
      </div>`;
    $("#sim-result").classList.remove("hidden");
    $("#copy-reply")?.addEventListener("click", async () => {
      try { await navigator.clipboard.writeText(t.suggested_reply); toast("Reply copied", "good"); } catch { /* clipboard blocked */ }
    });
  }

  async function submitSimulation(ev) {
    ev.preventDefault();
    const text = $("#sim-text").value.trim();
    const errEl = $("#sim-error");
    errEl.classList.add("hidden");
    if (text.length < 3) { errEl.textContent = "Please enter at least 3 characters."; errEl.classList.remove("hidden"); return; }
    const btn = $("#sim-submit");
    setBusy(btn, true, "Triaging…");
    const name = $("#sim-name").value.trim();
    const body = { text, channel: $("#sim-channel").value };
    if ($("#sim-branch").value) body.branch_code = $("#sim-branch").value;
    if (name) body.customer = { name };
    try {
      const { data } = await api("/api/tickets/ingest", { method: "POST", body });
      renderSimResult(data);
      toast(`<b>${esc(data.ticket_number)}</b> triaged as <b>${esc(data.triage.category)}</b> · ${esc(data.triage.priority)}${data.escalation.triggered ? " · <span class='text-bad font-semibold'>escalated</span>" : ""}`, data.escalation.triggered ? "warn" : "good");
      $("#sim-result").scrollIntoView({ behavior: "smooth", block: "start" });
      await Promise.all([loadFeed(), loadDashboard({ quiet: true })]);
    } catch (e) {
      errEl.textContent = `${e.message}${e.code ? ` (${e.code})` : ""}`;
      errEl.classList.remove("hidden");
    } finally {
      setBusy(btn, false, "Submit & triage");
    }
  }

  // ───────────────────────────── wiring ─────────────────────────────
  function bind() {
    $("#branch-select").addEventListener("change", (e) => { S.branch = e.target.value; loadDashboard(); loadFeed(); });

    $$("[data-window]").forEach((b) => b.addEventListener("click", () => {
      S.window = Number(b.dataset.window);
      $$("[data-window]").forEach((x) => { x.classList.toggle("is-active", x === b); x.setAttribute("aria-checked", String(x === b)); });
      loadDashboard();
      loadBrief();
    }));

    $$("[data-feed]").forEach((b) => b.addEventListener("click", () => {
      S.feed = b.dataset.feed;
      $$("[data-feed]").forEach((x) => { x.classList.toggle("is-active", x === b); x.setAttribute("aria-selected", String(x === b)); });
      loadFeed();
    }));

    $$(".table-toggle").forEach((b) => b.addEventListener("click", () => {
      const key = b.dataset.target;
      const table = $(`#${key}-table`);
      const showTable = table.classList.contains("hidden");
      table.classList.toggle("hidden", !showTable);
      $(`#${key}-canvas`).parentElement.classList.toggle("hidden", showTable);
      b.textContent = showTable ? "Chart view" : "Table view";
    }));

    $("#generate-brief").addEventListener("click", generateBrief);
    $("#open-simulator").addEventListener("click", () => openSimulator(true));
    $("#close-simulator").addEventListener("click", () => openSimulator(false));
    $("#sim-backdrop").addEventListener("click", () => openSimulator(false));
    document.addEventListener("keydown", (e) => { if (e.key === "Escape") openSimulator(false); });
    $("#sim-form").addEventListener("submit", submitSimulation);

    $("#samples").innerHTML = SAMPLES.map((s, i) => `<button type="button" class="btn-secondary px-2.5 py-1 text-xs" data-sample="${i}">${esc(s.label)}</button>`).join("");
    $$("[data-sample]").forEach((b) => b.addEventListener("click", () => {
      const s = SAMPLES[Number(b.dataset.sample)];
      $("#sim-text").value = s.text;
      $("#sim-branch").value = s.branch;
      $("#sim-channel").value = s.channel;
      $("#sim-name").value = s.name;
    }));

    // Delegated clicks: evidence chips, empty-state button, mark-resolved
    document.addEventListener("click", (e) => {
      const jump = e.target.closest("[data-jump]");
      if (jump) { jumpTo(jump.dataset.jump); return; }
      if (e.target.closest('[data-action="generate-brief"]')) { generateBrief(); return; }
      const resolve = e.target.closest("[data-resolve]");
      if (resolve) markResolved(resolve);
    });
  }

  async function init() {
    bind();
    await loadMeta();
    await Promise.all([loadDashboard(), loadBrief(), loadFeed()]);
    setInterval(() => { if (!document.hidden) { loadDashboard({ quiet: true }); loadFeed(); } }, REFRESH_MS);
  }

  document.addEventListener("DOMContentLoaded", init);
})();
