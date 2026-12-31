"use strict";
/* HIL Station Console — operations UI for the regression-gate station.
   Every number comes from the station API: builds registry, gate runs,
   deployments, audit, statistics. No external dependencies. */
const $ = (s) => document.querySelector(s);
const $$ = (s) => [...document.querySelectorAll(s)];

const state = {
  health: null, station: null, builds: [], stats: null,
  deployments: [], runs: [], audit: [], suites: [],
  latestRun: null, baselineRun: null, route: "overview", runId: null,
  expandedBuild: null, selectedCase: null,
};

const ROUTES = {
  overview: ["Overview", "Station health and gate status"],
  builds: ["Builds", "Registered firmware artifacts and deployment history"],
  runs: ["Runs", "Regression gate executions and captures"],
  analytics: ["Analytics", "Process capability and statistical process control"],
  audit: ["Audit trail", "Append-only station record"],
  settings: ["Station settings", "Backend, gate policy and suites"],
};

/* ---------- helpers ---------- */
const esc = (v) => String(v ?? "").replace(/[&<>"']/g,
  (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const fmtTime = (ts) => ts ? new Date(ts * 1000).toLocaleString([], {
  month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "—";
const fmtDate = (ts) => ts ? new Date(ts * 1000).toLocaleDateString([], {
  month: "short", day: "numeric" }) : "—";
function relTime(ts) {
  if (!ts) return "—";
  const s = Math.max(0, Date.now() / 1000 - ts);
  if (s < 90) return "just now";
  if (s < 3600) return `${Math.round(s / 60)}m ago`;
  if (s < 86400) return `${Math.round(s / 3600)}h ago`;
  return `${Math.round(s / 86400)}d ago`;
}
const fmtAge = (s) => s == null ? "—"
  : s < 3600 ? `${Math.max(1, Math.round(s / 60))}m`
  : s < 86400 ? `${(s / 3600).toFixed(1)}h` : `${(s / 86400).toFixed(1)}d`;
const num = (v, d = 4) => v == null || Number.isNaN(v) ? "—" : Number(v).toFixed(d);
const pct = (v, d = 2) => v == null ? "—" : `${v >= 0 ? "+" : ""}${Number(v).toFixed(d)}%`;

function toast(title, body = "", bad = false) {
  const el = document.createElement("div");
  el.className = "toast" + (bad ? " bad" : "");
  el.innerHTML = `<strong>${esc(title)}</strong>${body ? `<span>${esc(body)}</span>` : ""}`;
  $("#toasts").appendChild(el);
  setTimeout(() => el.remove(), 6500);
}

async function api(path, options = {}) {
  const headers = { "Content-Type": "application/json", ...(options.headers || {}) };
  // API key lives in sessionStorage (this tab only, gone when it closes),
  // never localStorage. Clear any key stored by older versions.
  localStorage.removeItem("hil_api_key");
  const key = sessionStorage.getItem("hil_api_key");
  if (key) headers["X-API-Key"] = key;
  let res = await fetch(path, { ...options, headers });
  if (res.status === 401) {
    sessionStorage.removeItem("hil_api_key");
    const supplied = prompt("This station requires an API key for changes:");
    if (supplied) {
      sessionStorage.setItem("hil_api_key", supplied);
      headers["X-API-Key"] = supplied;
      res = await fetch(path, { ...options, headers });
    }
  }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    // FastAPI validation errors carry detail as a list of objects.
    const detail = Array.isArray(data.detail)
      ? data.detail.map((d) => d.msg || JSON.stringify(d)).join("; ")
      : data.detail;
    throw new Error(detail || `${res.status} ${res.statusText}`);
  }
  return data;
}
const post = (path, body = {}) =>
  api(path, { method: "POST", body: JSON.stringify(body) });

function statusChip(status) {
  const map = {
    active: ["Active", "good"], "last-known-good": ["Last-known-good", "good"],
    candidate: ["Candidate", "warn"], "rolled-back": ["Rolled back", "bad"],
    superseded: ["Superseded", ""], promoted: ["Promoted", "good"],
    baseline_established: ["Baseline established", "info"],
    auto_rollback: ["Auto-rollback", "bad"], manual_rollback: ["Manual rollback", "warn"],
    PASSED: ["Passed", "good"], FAILED: ["Failed", "bad"],
    ABORTED_SAFETY: ["Safety abort", "bad"], ERROR: ["Error", "bad"],
    PASS: ["Pass", "good"], WARN: ["Warn", "warn"], FAIL: ["Fail", "bad"],
    CRITICAL: ["Critical", "bad"],
  };
  const [label, cls] = map[status] || [status || "—", ""];
  return `<span class="chip ${cls}">${esc(label)}</span>`;
}

/* ---------- data ---------- */
async function loadAll() {
  const [health, station, builds, stats, deployments, runs, audit] =
    await Promise.all([
      api("/api/health"), api("/api/station"), api("/api/builds"),
      api("/api/stats"), api("/api/deployments?limit=50"),
      api("/api/runs?limit=50"), api("/api/audit"),
    ]);
  Object.assign(state, { health, station, builds, stats, deployments, runs, audit,
                         suites: station.suites || [] });
  state.latestRun = runs.length ? await api(`/api/runs/${runs[0].run_id}`) : null;
  state.baselineRun = null;
  const baselineVersion = health.baseline_version;
  if (baselineVersion) {
    const base = runs.find((r) => r.firmware_version === baselineVersion
      && r.status === "PASSED");
    if (base && (!state.latestRun || base.run_id !== state.latestRun.run_id)) {
      state.baselineRun = await api(`/api/runs/${base.run_id}`);
    }
  }
}

async function refresh() {
  try {
    await loadAll();
    $("#banner").hidden = true;
    render();
  } catch (err) {
    const banner = $("#banner");
    banner.hidden = false;
    banner.textContent = `Station API unreachable: ${err.message}. ` +
      "If the service was idle it may still be waking — retrying automatically.";
    setTimeout(refresh, 8000);
  }
}

/* ---------- render: chrome ---------- */
function renderChrome() {
  const { health, station } = state;
  const st = station.station;
  $("#station-pill-text").textContent =
    `${st.name} · ${backendLabel(st.backend)} · ${st.connection}`;
  $("#station-pill .dot").className = "dot " +
    (st.connection === "down" ? "bad" : st.simulated ? "warn" : "ok");
  $("#foot-api").textContent = health.status === "ok" ? "Live" : "Degraded";
  $("#foot-db").textContent = dbLabel(health.database);
  $("#foot-active").textContent = health.active_firmware || "—";
  const candidates = state.builds.filter((b) => b.status === "candidate").length;
  const badge = $("#nav-builds-badge");
  badge.hidden = candidates === 0;
  badge.textContent = candidates;
  badge.title = `${candidates} candidate build(s) awaiting the gate`;
  const [title, subtitle] = ROUTES[state.route] || ROUTES.overview;
  $("#page-title").textContent = title;
  $("#page-subtitle").textContent = subtitle;
  $$("#nav a").forEach((a) =>
    a.classList.toggle("active", a.dataset.route === state.route));
}
const backendLabel = (b) => ({
  simulator: "Simulator", "ni-daqmx": "NI-DAQmx", scpi: "SCPI instrument",
  modbus: "Modbus device",
}[b] || b);
const dbLabel = (d) => ({ sqlite: "SQLite", mongodb: "MongoDB", memory: "In-memory" }[d] || d);

/* ---------- render: overview ---------- */
function renderOverview() {
  const { health, stats } = state;
  const active = state.builds.find((b) => b.version === health.active_firmware);
  const lastRun = state.runs[0];
  const kpis = [
    ["Active build", health.active_firmware || "—",
     active ? `${active.author || "—"} · ${active.branch || "—"}` : "no build deployed",
     ""],
    ["Last-known-good", health.last_known_good || "—", "rollback target", ""],
    ["Golden baseline", health.baseline_version || "—", "regression reference", ""],
    ["Case pass rate", stats.case_pass_rate == null ? "—" : `${stats.case_pass_rate}%`,
     `${stats.runs_total} gate runs recorded`,
     stats.case_pass_rate >= 95 ? "good" : stats.case_pass_rate >= 85 ? "warn" : "bad"],
    ["Rollbacks prevented", String(stats.rollbacks_prevented),
     "regressed builds stopped at the gate",
     stats.rollbacks_prevented ? "warn" : ""],
    ["Active build age", fmtAge(stats.active_build_age_s),
     lastRun ? `last run ${relTime(lastRun.started_at)}` : "no runs yet", ""],
  ];
  $("#kpi-grid").innerHTML = kpis.map(([label, value, sub, cls]) => `
    <div class="kpi"><label>${esc(label)}</label>
      <div class="kpi-value ${cls}">${esc(value)}</div>
      <div class="kpi-sub">${esc(sub)}</div></div>`).join("");

  const suite = state.suites[0];
  $("#gate-suite-chip").textContent = suite
    ? `${suite.name} · ${suite.cases} cases` : "—";
  const lastDeployment = state.deployments[0];
  const failed = lastDeployment && lastDeployment.action === "auto_rollback";
  const steps = [
    ["Golden baseline", health.baseline_version || "not established",
     health.baseline_version ? "done" : ""],
    ["Deploy candidate", lastDeployment
       ? (lastDeployment.candidate_version || lastDeployment.version) : "awaiting build",
     lastDeployment ? "done" : ""],
    ["Regression gate", lastRun
       ? `${lastRun.passed} passed · ${lastRun.failed} failed` : "no runs",
     lastRun ? (lastRun.failed ? "failed" : "done") : ""],
    ["Promote or roll back", lastDeployment
       ? lastDeployment.action.replaceAll("_", " ") : "automatic",
     lastDeployment ? (failed ? "failed" : "done") : ""],
  ];
  $("#pipeline").innerHTML = steps.map(([title, sub, cls], i) => `
    <div class="pipe-step ${cls}">
      <span class="pipe-node">${cls === "done" ? "✓" : cls === "failed" ? "✕" : i + 1}</span>
      <div class="pipe-title">${esc(title)}</div>
      <div class="pipe-sub">${esc(sub)}</div>
    </div>`).join("");

  const verdict = $("#verdict");
  if (!lastDeployment) {
    verdict.className = "verdict";
    verdict.innerHTML = `<strong>Station idle</strong>
      <p>Register a build and deploy it through the gate. A regressed build is
      rolled back automatically and the rollback is re-verified.</p>`;
  } else if (failed) {
    verdict.className = "verdict bad";
    verdict.innerHTML = `<strong>Regression stopped at the gate</strong>
      <p>${esc(lastDeployment.candidate_version || "")} was rolled back;
      station is running ${esc(health.active_firmware)} (last-known-good).
      ${esc(lastDeployment.reason)}</p>`;
  } else {
    verdict.className = "verdict good";
    verdict.innerHTML = `<strong>Station healthy — ${esc(health.active_firmware)} active</strong>
      <p>Last deployment ${esc(lastDeployment.action.replaceAll("_", " "))}
      ${relTime(lastDeployment.at)} by ${esc(lastDeployment.triggered_by || "console")}.</p>`;
  }

  renderScope($("#scope"), $("#scope-readouts"), $("#scope-title"),
              $("#scope-scale"), state.latestRun, state.baselineRun);
  drawPassChart();

  // Active build card
  $("#active-build-chip").innerHTML = active ? statusChip(active.status) : "";
  $("#active-build").innerHTML = active ? `
    <div class="active-version">${esc(active.version)}</div>
    <p class="active-notes">${esc(active.notes || "")}</p>
    <dl class="kv">
      <dt>Author</dt><dd>${esc(active.author || "—")}</dd>
      <dt>Source</dt><dd class="mono">${esc(active.branch || "—")}@${esc((active.commit_sha || "").slice(0, 10) || "—")}</dd>
      <dt>Artifact SHA-256</dt><dd class="mono" title="${esc(active.artifact_sha256)}">${esc((active.artifact_sha256 || "").slice(0, 16))}…</dd>
      <dt>Signed</dt><dd>${active.signed ? "HMAC-SHA256" : "SHA-256 sealed"}</dd>
      <dt>Deployed</dt><dd>${fmtTime(active.deployed_at)} (${relTime(active.deployed_at)})</dd>
    </dl>` : `<p class="card-note">No build has been deployed to this station yet.</p>`;

  renderStationKv($("#station-kv"), $("#station-chip"));
  $("#recent-deployments").innerHTML =
    state.deployments.slice(0, 6).map(timelineItem).join("") ||
    `<p class="card-note">No deployments recorded.</p>`;
}

function renderStationKv(el, chipEl) {
  const st = state.station.station;
  if (chipEl) chipEl.innerHTML = st.simulated
    ? `<span class="chip warn">Simulated DUT</span>`
    : `<span class="chip good">${esc(st.connection)}</span>`;
  el.innerHTML = `
    <dt>Backend</dt><dd>${esc(backendLabel(st.backend))}</dd>
    <dt>Instrument</dt><dd>${esc(st.identity)}</dd>
    <dt>Connection</dt><dd>${esc(st.connection)}</dd>
    <dt>Flasher hook</dt><dd>${st.flasher_configured ? "Configured" : "Not configured"}</dd>
    <dt>Webhook alerts</dt><dd>${st.webhook_configured ? "Configured" : "Not configured"}</dd>
    <dt>Scheduled runs</dt><dd>${st.schedule_minutes ? `Every ${st.schedule_minutes} min` : "Off"}</dd>
    <dt>API auth</dt><dd>${st.auth_required ? "API key required" : "Open (no key set)"}</dd>
    <dt>Database</dt><dd>${esc(dbLabel(state.health.database))}</dd>`;
}

function timelineItem(d) {
  const cls = d.action === "auto_rollback" ? "bad"
    : d.action === "manual_rollback" ? "warn"
    : d.action === "baseline_established" ? "info" : "good";
  const title = d.action === "auto_rollback"
    ? `${d.candidate_version || d.version} rolled back → ${d.version}`
    : `${d.version} ${d.action.replaceAll("_", " ")}`;
  return `<div class="tl-item"><span class="tl-dot ${cls}"></span>
    <div class="tl-main"><div class="tl-title">${esc(title)}</div>
      <div class="tl-reason">${esc(d.reason || "")}</div></div>
    <div class="tl-meta">${fmtTime(d.at)}<br>${esc(d.triggered_by || "console")}${
      d.duration_s ? `<br>${Number(d.duration_s).toFixed(1)}s gate` : ""}</div></div>`;
}

/* ---------- scope + charts ---------- */
function caseOf(run, caseId) {
  if (!run) return null;
  return run.cases.find((c) => c.case_id === caseId) || run.cases[0] || null;
}

function renderScope(canvas, readoutsEl, titleEl, scaleEl, run, baselineRun,
                     caseId = null) {
  const ctx = canvas.getContext("2d");
  const width = canvas.clientWidth || canvas.parentElement.clientWidth - 12;
  const height = Number(canvas.getAttribute("height")) || 240;
  const dpr = window.devicePixelRatio || 1;
  canvas.width = width * dpr; canvas.height = height * dpr;
  canvas.style.height = `${height}px`;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, width, height);

  const candidate = caseOf(run, caseId);
  const baseline = baselineRun && candidate
    ? baselineRun.cases.find((c) => c.case_id === candidate.case_id) : null;
  if (titleEl) titleEl.textContent = run && candidate
    ? `Capture — ${candidate.case_id} · ${run.firmware_version}` : "Latest capture";
  if (!candidate || !candidate.samples_preview?.length) {
    ctx.fillStyle = "#64748c"; ctx.font = "12px sans-serif";
    ctx.fillText("No capture recorded yet — deploy a build to run the gate.", 16, 28);
    if (readoutsEl) readoutsEl.innerHTML = "";
    return;
  }
  const traces = [candidate.samples_preview];
  if (baseline?.samples_preview?.length) traces.push(baseline.samples_preview);
  let max = Math.max(...traces.flat()) * 1.12;
  let min = Math.min(0, Math.min(...traces.flat()) * 1.12);
  if (max - min < 0.5) { max += 0.25; min -= 0.25; }
  const padL = 44, padR = 10, padT = 10, padB = 22;
  const plotW = width - padL - padR, plotH = height - padT - padB;
  const x = (i, n) => padL + (i / Math.max(1, n - 1)) * plotW;
  const y = (v) => padT + (1 - (v - min) / (max - min)) * plotH;

  ctx.strokeStyle = "#1c2636"; ctx.fillStyle = "#64748c";
  ctx.font = "10px ui-monospace, monospace"; ctx.lineWidth = 1;
  for (let i = 0; i <= 8; i++) {
    const v = min + (max - min) * i / 8, yy = y(v);
    ctx.beginPath(); ctx.moveTo(padL, yy); ctx.lineTo(width - padR, yy); ctx.stroke();
    ctx.fillText(v.toFixed(2), 6, yy + 3);
  }
  for (let i = 0; i <= 10; i++) {
    const xx = padL + plotW * i / 10;
    ctx.beginPath(); ctx.moveTo(xx, padT); ctx.lineTo(xx, height - padB); ctx.stroke();
    ctx.fillText(`${i * 10}%`, xx - 8, height - 8);
  }
  if (min < 0 && max > 0) {
    ctx.strokeStyle = "#2b3a52"; ctx.setLineDash([4, 4]);
    ctx.beginPath(); ctx.moveTo(padL, y(0)); ctx.lineTo(width - padR, y(0)); ctx.stroke();
    ctx.setLineDash([]);
  }
  const draw = (samples, color, dashed) => {
    ctx.strokeStyle = color; ctx.lineWidth = 1.8;
    ctx.setLineDash(dashed ? [5, 4] : []);
    ctx.beginPath();
    samples.forEach((v, i) => i ? ctx.lineTo(x(i, samples.length), y(v))
                                : ctx.moveTo(x(i, samples.length), y(v)));
    ctx.stroke(); ctx.setLineDash([]);
  };
  if (baseline?.samples_preview?.length) draw(baseline.samples_preview, "#fbbf24", true);
  draw(candidate.samples_preview, "#34d399", false);
  if (scaleEl) scaleEl.textContent = `${((max - min) / 8).toFixed(2)} V/div`;

  if (readoutsEl) {
    const m = candidate.metrics || {};
    const baseSteady = baseline?.metrics?.steady_state;
    const drift = baseSteady && m.steady_state != null
      ? (m.steady_state - baseSteady) / Math.abs(baseSteady) * 100 : null;
    const cells = [
      ["Vmax", m.vmax, "V"], ["Vmin", m.vmin, "V"], ["Vpp", m.vpp, "V"],
      ["Steady-state", m.steady_state, "V"], ["RMS", m.rms, "V"],
      ["Drift vs baseline", drift, "%"],
    ];
    readoutsEl.innerHTML = cells.map(([label, v, unit]) => `
      <div class="readout"><label>${esc(label)}</label>
      <strong>${v == null ? "—" : `${unit === "%" ? pct(v) : num(v, 3)} ${unit === "%" ? "" : unit}`}</strong></div>`).join("");
  }
}

function setupCanvas(canvas, height) {
  const ctx = canvas.getContext("2d");
  const width = canvas.clientWidth || canvas.parentElement.clientWidth - 12;
  const dpr = window.devicePixelRatio || 1;
  canvas.width = width * dpr; canvas.height = height * dpr;
  canvas.style.height = `${height}px`;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, width, height);
  return { ctx, width, height };
}

function drawPassChart() {
  const canvas = $("#pass-chart");
  if (!canvas || !state.stats) return;
  const { ctx, width, height } = setupCanvas(canvas, 170);
  const series = state.stats.pass_rate_series;
  const padL = 40, padR = 12, padT = 12, padB = 24;
  const plotW = width - padL - padR, plotH = height - padT - padB;
  const x = (i) => padL + plotW * i / (series.length - 1);
  const y = (v) => padT + (1 - v / 100) * plotH;
  ctx.font = "10px ui-monospace, monospace";
  [0, 25, 50, 75, 100].forEach((v) => {
    ctx.strokeStyle = "#1c2636"; ctx.beginPath();
    ctx.moveTo(padL, y(v)); ctx.lineTo(width - padR, y(v)); ctx.stroke();
    ctx.fillStyle = "#64748c"; ctx.fillText(`${v}%`, 8, y(v) + 3);
  });
  series.forEach((p, i) => {
    if (i % 2 === 0) {
      ctx.fillStyle = "#64748c";
      ctx.fillText(fmtDate(p.day_start), x(i) - 14, height - 8);
    }
  });
  const points = series.map((p, i) => p.pass_rate == null ? null : [x(i), y(p.pass_rate), p]);
  ctx.strokeStyle = "#34d399"; ctx.lineWidth = 2; ctx.beginPath();
  let started = false;
  points.forEach((pt) => {
    if (!pt) { started = false; return; }
    started ? ctx.lineTo(pt[0], pt[1]) : ctx.moveTo(pt[0], pt[1]);
    started = true;
  });
  ctx.stroke();
  points.forEach((pt) => {
    if (!pt) return;
    ctx.fillStyle = pt[2].pass_rate >= 95 ? "#34d399"
      : pt[2].pass_rate >= 85 ? "#fbbf24" : "#f87171";
    ctx.beginPath(); ctx.arc(pt[0], pt[1], 3.2, 0, Math.PI * 2); ctx.fill();
  });
  $("#pass-rate-note").textContent =
    `${state.stats.runs_total} runs · ${state.stats.case_pass_rate ?? "—"}% of cases passing`;
}

/* ---------- render: builds ---------- */
function renderBuilds() {
  const select = $("#build-suite");
  if (!select.options.length) {
    select.innerHTML = state.suites.map((s) =>
      `<option value="${esc(s.id)}">${esc(s.name)} (${s.cases} cases)</option>`).join("");
  }
  const tbody = $("#builds-table tbody");
  $("#builds-empty").hidden = state.builds.length > 0;
  tbody.innerHTML = state.builds.map((b) => {
    const expanded = state.expandedBuild === b.version;
    const canDeploy = b.status !== "active";
    return `<tr class="clickable" data-build="${esc(b.version)}">
      <td><span class="version-cell">${esc(b.version)}</span>
        ${b.notes ? `<span class="sub-cell">${esc(b.notes)}</span>` : ""}</td>
      <td>${statusChip(b.status)}</td>
      <td>${esc(b.author || "—")}</td>
      <td class="num">${esc(b.branch || "—")}<span class="sub-cell mono">@${esc((b.commit_sha || "").slice(0, 10) || "—")}</span></td>
      <td class="num" title="${esc(b.artifact_sha256)}">${esc((b.artifact_sha256 || "").slice(0, 12))}…</td>
      <td>${b.signed ? "HMAC" : "SHA-256"}</td>
      <td>${fmtTime(b.registered_at)}<span class="sub-cell">${relTime(b.registered_at)}</span></td>
      <td>${b.gate_result ? statusChip(b.gate_result) : '<span class="sub-cell">not deployed</span>'}</td>
      <td>${canDeploy
        ? `<button class="btn btn-primary btn-sm" data-deploy="${esc(b.version)}" type="button">Deploy</button>`
        : `<span class="sub-cell">on station</span>`}</td>
    </tr>${expanded ? `<tr class="build-detail"><td colspan="9">
      <div class="params-grid">${Object.entries(b.params || {}).map(([k, v]) =>
        `<div><label>${esc(k)}</label><strong>${esc(v)}</strong></div>`).join("")}
      </div></td></tr>` : ""}`;
  }).join("");
  tbody.querySelectorAll("[data-deploy]").forEach((btn) =>
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      deployBuild(btn.dataset.deploy);
    }));
  tbody.querySelectorAll("tr[data-build]").forEach((row) =>
    row.addEventListener("click", () => {
      state.expandedBuild =
        state.expandedBuild === row.dataset.build ? null : row.dataset.build;
      renderBuilds();
    }));
  $("#deployments-timeline").innerHTML =
    state.deployments.map(timelineItem).join("") ||
    `<p class="card-note">No deployments recorded.</p>`;
}

/* ---------- render: runs ---------- */
function renderRuns() {
  const tbody = $("#runs-table tbody");
  $("#runs-empty").hidden = state.runs.length > 0;
  tbody.innerHTML = state.runs.map((r) => `
    <tr class="clickable" data-run="${esc(r.run_id)}">
      <td class="num">${esc(r.run_id.slice(0, 8))}</td>
      <td><span class="version-cell">${esc(r.firmware_version)}</span></td>
      <td>${esc(r.suite)}</td>
      <td>${statusChip(r.status)}</td>
      <td class="num">${r.passed} pass · ${r.failed} fail</td>
      <td class="num">${esc(r.baseline_version || "—")}</td>
      <td>${fmtTime(r.started_at)}<span class="sub-cell">${relTime(r.started_at)}</span></td>
    </tr>`).join("");
  tbody.querySelectorAll("tr[data-run]").forEach((row) =>
    row.addEventListener("click", () => {
      location.hash = `#/runs/${row.dataset.run}`;
    }));
}

async function renderRunDetail(runId) {
  const card = $("#run-detail-card");
  if (!runId) { card.hidden = true; return; }
  const run = await api(`/api/runs/${runId}`);
  card.hidden = false;
  $("#run-detail-title").textContent =
    `Run ${run.run_id.slice(0, 8)} — ${run.firmware_version}`;
  $("#run-detail-meta").innerHTML = `
    <span>Suite <strong>${esc(run.suite)}</strong></span>
    <span>Status ${statusChip(run.status)}</span>
    <span>Cases <strong>${run.passed} pass · ${run.failed} fail</strong></span>
    <span>Baseline <strong class="mono">${esc(run.baseline_version || "—")}</strong></span>
    <span>Started <strong>${fmtTime(run.started_at)}</strong></span>`;
  let baselineRun = null;
  if (run.baseline_version) {
    const base = state.runs.find((r) => r.firmware_version === run.baseline_version
      && r.status === "PASSED" && r.run_id !== run.run_id);
    if (base) baselineRun = await api(`/api/runs/${base.run_id}`);
  }
  const drawCase = (caseId) => {
    state.selectedCase = caseId;
    renderScope($("#run-scope"), $("#run-scope-readouts"), null, null,
                run, baselineRun, caseId);
    const c = caseOf(run, caseId);
    const problems = [...(c.failures || []), ...(c.warnings || [])];
    $("#run-case-detail").innerHTML = problems.length ? `
      <div class="case-failures"><strong>${esc(c.case_id)}</strong>
      ${problems.map((p) => `<p>${esc(p)}</p>`).join("")}</div>` : "";
  };
  $("#run-cases-table tbody").innerHTML = run.cases.map((c) => {
    const base = baselineRun?.cases.find((x) => x.case_id === c.case_id);
    const measured = c.metrics?.steady_state;
    const baseValue = base?.metrics?.steady_state;
    const drift = baseValue && measured != null
      ? (measured - baseValue) / Math.abs(baseValue) * 100 : null;
    const cls = drift == null ? "" : Math.abs(drift) > 3 ? "bad"
      : Math.abs(drift) > 2.1 ? "warn" : "";
    return `<tr class="clickable" data-case="${esc(c.case_id)}">
      <td><span class="mono">${esc(c.case_id)}</span>
        <span class="sub-cell">${esc(c.name)}</span></td>
      <td>${statusChip(c.severity)}</td>
      <td class="num">${measured == null ? "—" : `${num(measured)} V`}</td>
      <td class="num">${baseValue == null ? "—" : `${num(baseValue)} V`}</td>
      <td class="num">${drift == null ? "—" : pct(drift)}
        ${drift == null ? "" : `<span class="drift-bar"><i class="${cls}"
          style="width:${Math.min(100, Math.abs(drift) / 25 * 100)}%"></i></span>`}</td>
      <td class="num">${c.duration_s ? `${Math.round(c.duration_s * 1000)} ms` : "—"}</td>
      <td><span class="card-link">Scope</span></td></tr>`;
  }).join("");
  $$("#run-cases-table tbody tr").forEach((row) =>
    row.addEventListener("click", () => drawCase(row.dataset.case)));
  drawCase(run.cases[0]?.case_id);
  card.scrollIntoView({ behavior: "smooth", block: "start" });
}

/* ---------- render: analytics / audit / settings ---------- */
async function renderAnalytics() {
  const s = state.stats;
  $("#stats-kv").innerHTML = `
    <dt>Gate runs</dt><dd>${s.runs_total} (${s.runs_passed} passed)</dd>
    <dt>Case pass rate</dt><dd>${s.case_pass_rate ?? "—"}%</dd>
    <dt>Deployments</dt><dd>${s.deployments_total}</dd>
    <dt>Promotions</dt><dd>${s.promotions}</dd>
    <dt>Rollbacks prevented</dt><dd>${s.rollbacks_prevented}</dd>
    <dt>Manual rollbacks</dt><dd>${s.manual_rollbacks}</dd>
    <dt>Mean gate duration</dt><dd>${s.mean_gate_duration_s ?? "—"} s</dd>
    <dt>Builds registered</dt><dd>${s.builds_total}</dd>
    <dt>Active build age</dt><dd>${fmtAge(s.active_build_age_s)}</dd>`;
  const suite = state.suites[0];
  const select = $("#spc-case");
  if (suite && !select.options.length) {
    const detail = await api(`/api/suite?name=${encodeURIComponent(suite.id)}`);
    select.innerHTML = detail.cases.map((c) =>
      `<option value="${esc(c.id)}">${esc(c.id)}</option>`).join("");
    select.addEventListener("change", drawSpc);
  }
  await drawSpc();
}

async function drawSpc() {
  const canvas = $("#spc-chart");
  const caseId = $("#spc-case").value || undefined;
  const trend = await api(`/api/trends${caseId ? `?case_id=${encodeURIComponent(caseId)}` : ""}`);
  const { ctx, width, height } = setupCanvas(canvas, 220);
  const points = trend.points || [];
  $("#spc-note").textContent = points.length
    ? `${trend.case_id} · ${trend.metric} across ${points.length} runs` +
      (trend.baseline_value ? ` · baseline ${num(trend.baseline_value)} V, ±3% band` : "")
    : "Not enough runs yet for a trend.";
  if (!points.length) return;
  const values = points.map((p) => p.value);
  const extras = [trend.baseline_value, trend.ucl, trend.lcl].filter((v) => v != null);
  let max = Math.max(...values, ...extras), min = Math.min(...values, ...extras);
  const span = (max - min) || 0.1; max += span * 0.15; min -= span * 0.15;
  const padL = 52, padR = 14, padT = 14, padB = 30;
  const plotW = width - padL - padR, plotH = height - padT - padB;
  const x = (i) => padL + (points.length === 1 ? plotW / 2
    : plotW * i / (points.length - 1));
  const y = (v) => padT + (1 - (v - min) / (max - min)) * plotH;
  ctx.font = "10px ui-monospace, monospace";
  for (let i = 0; i <= 4; i++) {
    const v = min + (max - min) * i / 4;
    ctx.strokeStyle = "#1c2636"; ctx.beginPath();
    ctx.moveTo(padL, y(v)); ctx.lineTo(width - padR, y(v)); ctx.stroke();
    ctx.fillStyle = "#64748c"; ctx.fillText(v.toFixed(3), 6, y(v) + 3);
  }
  const hline = (v, color, label) => {
    if (v == null) return;
    ctx.strokeStyle = color; ctx.setLineDash([5, 4]); ctx.beginPath();
    ctx.moveTo(padL, y(v)); ctx.lineTo(width - padR, y(v)); ctx.stroke();
    ctx.setLineDash([]); ctx.fillStyle = color;
    ctx.fillText(label, width - padR - 34, y(v) - 4);
  };
  if (trend.baseline_value) {
    hline(trend.baseline_value * 1.03, "#fbbf24", "+3%");
    hline(trend.baseline_value * 0.97, "#fbbf24", "−3%");
    hline(trend.baseline_value, "#93a3b8", "base");
  }
  hline(trend.ucl, "#f87171", "UCL");
  hline(trend.lcl, "#f87171", "LCL");
  ctx.strokeStyle = "#34d399"; ctx.lineWidth = 2; ctx.beginPath();
  points.forEach((p, i) => i ? ctx.lineTo(x(i), y(p.value)) : ctx.moveTo(x(i), y(p.value)));
  ctx.stroke();
  points.forEach((p, i) => {
    const out = trend.baseline_value
      && Math.abs(p.value - trend.baseline_value) / Math.abs(trend.baseline_value) > 0.03;
    ctx.fillStyle = out || p.status !== "PASSED" ? "#f87171" : "#34d399";
    ctx.beginPath(); ctx.arc(x(i), y(p.value), 3.4, 0, Math.PI * 2); ctx.fill();
    if (i % Math.ceil(points.length / 6) === 0 || i === points.length - 1) {
      ctx.fillStyle = "#64748c";
      ctx.fillText(p.firmware_version, x(i) - 16, height - 16);
      ctx.fillText(fmtDate(p.started_at), x(i) - 14, height - 5);
    }
  });
}

async function runCpk() {
  const btn = $("#btn-cpk");
  btn.disabled = true; btn.textContent = "Running study…";
  try {
    const study = await post("/api/repeatability", { repetitions: 30 });
    $("#cpk-summary").innerHTML =
      `Active build <strong class="mono">${esc(study.firmware_version)}</strong> · ` +
      `${study.repetitions} units · worst-case Cpk ` +
      `<strong>${study.worst_cpk == null ? "—" : study.worst_cpk.toFixed(2)}</strong> · ` +
      statusChip(study.overall_verdict === "EXCELLENT" || study.overall_verdict === "CAPABLE"
        ? "PASS" : study.overall_verdict === "MARGINAL" ? "WARN" : "FAIL") +
      ` <span class="mono">${esc(study.overall_verdict)}</span>`;
    const table = $("#cpk-table");
    table.hidden = false;
    table.querySelector("tbody").innerHTML = study.rows.map((r) => `
      <tr><td class="mono">${esc(r.case_id)}</td><td class="mono">${esc(r.metric)}</td>
      <td class="num">${num(r.lsl, 3)}</td><td class="num">${num(r.mean)}</td>
      <td class="num">${num(r.sigma, 5)}</td><td class="num">${num(r.usl, 3)}</td>
      <td class="num"><strong>${r.cpk == null ? "—" : r.cpk.toFixed(2)}</strong></td>
      <td>${esc(r.verdict.replaceAll("_", " "))}</td></tr>`).join("");
  } catch (err) {
    toast("Cpk study failed", err.message, true);
  } finally {
    btn.disabled = false; btn.textContent = "Run study";
  }
}

function renderAudit() {
  $("#audit-empty").hidden = state.audit.length > 0;
  $("#audit-table tbody").innerHTML = state.audit.map((a) => `
    <tr><td class="num">${fmtTime(a.at)}<span class="sub-cell">${relTime(a.at)}</span></td>
    <td class="mono">${esc(a.event)}</td><td>${esc(a.detail)}</td></tr>`).join("");
}

function renderSettings() {
  renderStationKv($("#settings-kv"), $("#settings-chip"));
  $("#sample-note").hidden = !state.station.sample_history;
  const policy = state.station.gate_policy || {};
  $("#policy-kv").innerHTML = Object.entries(policy).map(([k, v]) =>
    `<dt>${esc(k.replaceAll("_", " "))}</dt><dd>${esc(v)}</dd>`).join("");
  $("#suites-table tbody").innerHTML = state.suites.map((s) => `
    <tr><td class="mono">${esc(s.name)}</td><td>${esc(s.description || "")}</td>
    <td class="num">${s.cases}</td>
    <td class="mono">${esc(s.baseline_version || "—")}</td></tr>`).join("");
}

/* ---------- actions ---------- */
function openRegister() {
  $("#register-error").hidden = true;
  $("#register-modal").hidden = false;
  $("#register-form [name=version]").focus();
}
function closeRegister() { $("#register-modal").hidden = true; }

async function submitRegister(event) {
  event.preventDefault();
  const form = new FormData(event.target);
  const payload = {
    version: form.get("version").trim(),
    author: form.get("author").trim(),
    commit_sha: form.get("commit_sha").trim(),
    branch: form.get("branch").trim(),
    notes: form.get("notes").trim(),
    params: {
      gain: Number(form.get("gain")), offset: Number(form.get("offset")),
      time_constant_s: Number(form.get("time_constant_s")),
      noise_std: Number(form.get("noise_std")),
      saturation: Number(form.get("saturation")),
      temperature_c: Number(form.get("temperature_c")),
    },
  };
  const bundleText = form.get("bundle").trim();
  if (bundleText) {
    try { payload.bundle = JSON.parse(bundleText); }
    catch {
      const err = $("#register-error");
      err.hidden = false; err.textContent = "Bundle JSON is not valid JSON.";
      return;
    }
    if (payload.bundle.version) payload.version = payload.bundle.version;
  }
  const btn = $("#register-submit");
  btn.disabled = true; btn.textContent = "Registering…";
  try {
    const build = await post("/api/builds", payload);
    closeRegister();
    event.target.reset();
    toast(`Build ${build.version} registered`,
          "Candidate in the registry — deploy it to run the gate.");
    location.hash = "#/builds";
    await refresh();
  } catch (err) {
    const el = $("#register-error");
    el.hidden = false; el.textContent = err.message;
  } finally {
    btn.disabled = false; btn.textContent = "Register build";
  }
}

function gateStep(name, cls) {
  const li = $(`#gate-steps [data-step="${name}"]`);
  if (li) li.className = cls;
}

async function deployBuild(version) {
  const suite = $("#build-suite").value || undefined;
  $("#gate-title").textContent = `Regression gate — ${version}`;
  $("#gate-result").hidden = true;
  $("#gate-close").hidden = true;
  ["flash", "suite", "verdict"].forEach((s) => gateStep(s, ""));
  $("#gate-modal").hidden = false;
  gateStep("flash", "active");
  const timers = [
    setTimeout(() => { gateStep("flash", "done"); gateStep("suite", "active"); }, 450),
    setTimeout(() => { gateStep("suite", "done"); gateStep("verdict", "active"); }, 1100),
  ];
  try {
    const outcome = await post(`/api/builds/${encodeURIComponent(version)}/deploy`,
                               { suite, triggered_by: "console" });
    timers.forEach(clearTimeout);
    const promoted = outcome.action === "promoted"
      || outcome.action === "baseline_established";
    gateStep("flash", "done"); gateStep("suite", "done");
    gateStep("verdict", promoted ? "done" : "failed");
    const result = $("#gate-result");
    result.hidden = false;
    result.className = `gate-result ${promoted ? "good" : "bad"}`;
    result.innerHTML = promoted
      ? `<strong>${esc(version)} promoted to last-known-good</strong>
         <p>${outcome.run.passed} cases passed, ${outcome.run.failed} failed
         (run ${esc(outcome.run.run_id.slice(0, 8))}).</p>`
      : `<strong>${esc(version)} rolled back — station restored to ${esc(outcome.active_version)}</strong>
         <p>${esc(outcome.reason || "Regression detected by the gate.")}
         Verification run ${outcome.verification_run
           ? esc(outcome.verification_run.run_id.slice(0, 8)) : "—"} passed.</p>`;
    toast(promoted ? `${version} promoted` : `${version} rolled back`,
          promoted ? "Now the active, last-known-good build."
                   : `Station restored to ${outcome.active_version}.`,
          !promoted);
  } catch (err) {
    timers.forEach(clearTimeout);
    gateStep("flash", "failed");
    const result = $("#gate-result");
    result.hidden = false;
    result.className = "gate-result bad";
    result.innerHTML = `<strong>Gate could not run</strong><p>${esc(err.message)}</p>`;
  }
  $("#gate-close").hidden = false;
  await refresh();
}

async function rerunGate() {
  const btn = $("#btn-rerun");
  btn.disabled = true; btn.textContent = "Running…";
  try {
    const out = await post("/api/gate/rerun", { triggered_by: "console" });
    const ok = out.run.failed === 0;
    toast(`Gate re-run ${ok ? "passed" : "failed"}`,
          `${out.active_version}: ${out.run.passed} passed, ${out.run.failed} failed.`,
          !ok);
    await refresh();
  } catch (err) {
    toast("Gate re-run failed", err.message, true);
  } finally {
    btn.disabled = false; btn.textContent = "Re-run gate";
  }
}

async function manualRollback() {
  const lkg = state.health.last_known_good;
  if (!lkg) { toast("Nothing to roll back to", "", true); return; }
  if (!confirm(`Roll the station back to last-known-good ${lkg} and re-verify?`)) return;
  try {
    const out = await post("/api/rollback");
    toast(`Rolled back to ${out.active_version}`,
          `Verification run ${out.run.run_id.slice(0, 8)}: ` +
          `${out.run.passed} passed, ${out.run.failed} failed.`);
    await refresh();
  } catch (err) {
    toast("Rollback failed", err.message, true);
  }
}

/* ---------- routing + boot ---------- */
function parseRoute() {
  const hash = location.hash.replace(/^#\/?/, "") || "overview";
  const [route, param] = hash.split("/");
  state.route = ROUTES[route] ? route : "overview";
  state.runId = state.route === "runs" ? (param || null) : null;
}

async function render() {
  if (!state.health) return;
  renderChrome();
  Object.keys(ROUTES).forEach((route) => {
    $(`#view-${route}`).hidden = route !== state.route;
  });
  if (state.route === "overview") renderOverview();
  if (state.route === "builds") renderBuilds();
  if (state.route === "runs") {
    renderRuns();
    await renderRunDetail(state.runId);
  }
  if (state.route === "analytics") await renderAnalytics();
  if (state.route === "audit") renderAudit();
  if (state.route === "settings") renderSettings();
}

function tickClock() {
  $("#clock").textContent = new Date().toLocaleTimeString([], { hour12: false });
}

window.addEventListener("hashchange", () => { parseRoute(); render(); });
window.addEventListener("resize", () => {
  if (state.route === "overview") renderOverview();
});
$("#btn-register").addEventListener("click", openRegister);
$("#btn-register-2").addEventListener("click", openRegister);
$("#register-close").addEventListener("click", closeRegister);
$("#register-cancel").addEventListener("click", closeRegister);
$("#register-form").addEventListener("submit", submitRegister);
$("#register-modal").addEventListener("click", (e) => {
  if (e.target.id === "register-modal") closeRegister();
});
$("#gate-close").addEventListener("click", () => { $("#gate-modal").hidden = true; });
$("#btn-rerun").addEventListener("click", rerunGate);
$("#btn-rollback").addEventListener("click", manualRollback);
$("#btn-cpk").addEventListener("click", runCpk);
$("#run-detail-close").addEventListener("click", () => { location.hash = "#/runs"; });

parseRoute();
tickClock();
setInterval(tickClock, 1000);
refresh();
setInterval(() => { if (!document.hidden) refresh(); }, 30000);
