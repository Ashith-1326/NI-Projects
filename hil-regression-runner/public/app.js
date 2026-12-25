"use strict";
/* HIL Regression Runner — station console.
   Talks only to the FastAPI station service; every number on screen comes
   from a real API response (health/state/suites/presets/runs/audit/trends). */
const $ = (s) => document.querySelector(s);
const $$ = (s) => [...document.querySelectorAll(s)];
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const esc = (s) => String(s ?? "").replace(/[&<>"']/g,
  (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const ACCENT = "#34d399";
const BASELINE_COLOR = "#e8b44a";
const SEV_COLOR = { PASS: "#34d399", WARN: "#e8b44a", FAIL: "#f26d6d", CRITICAL: "#f26d6d" };
const SUITE_LABELS = {
  motor_controller: "Motor controller",
  power_supply: "Power supply",
  sensor_frontend: "Sensor front-end",
};
const PRESET_META = {
  "v1.0.0": { chip: "Known-good", cls: "chip-pass", action: "Establish baseline", primary: false },
  "v1.1.0": { chip: "Regressed", cls: "chip-fail", action: "Deploy v1.1.0", primary: false },
  "v1.1.1": { chip: "Fixed", cls: "chip-pass", action: "Deploy v1.1.1", primary: true },
};

let busy = false;
let currentSuite = "motor_controller";
let suitesCache = [];
let lastRun = null;
let baselineCases = {};   // case_id -> {metrics, samples_preview} for overlay/drift
let selectedCaseId = null;
let trendCache = null;

/* ── API ─────────────────────────────────────────────────────────────── */
async function api(path, options = {}, retried = false) {
  const headers = { "Content-Type": "application/json" };
  const key = localStorage.getItem("hil_api_key");
  if (key) headers["X-API-Key"] = key;
  const res = await fetch(path, { headers, ...options });
  const data = await res.json().catch(() => ({}));
  if (res.status === 401 && !retried) {
    const entered = prompt("This station requires an API key for changes:");
    if (entered) {
      localStorage.setItem("hil_api_key", entered.trim());
      return api(path, options, true);
    }
  }
  if (!res.ok) throw new Error(data.detail || `Request failed (${res.status})`);
  return data;
}
const post = (path, body) =>
  api(path, { method: "POST", body: body ? JSON.stringify(body) : undefined });

/* ── Formatting ──────────────────────────────────────────────────────── */
const fmt = (v, d = 4) => (v == null || Number.isNaN(v) ? "—" : Number(v).toFixed(d));
function relTime(ts) {
  if (!ts) return "—";
  const s = Math.max(0, (Date.now() / 1000) - ts);
  if (s < 5) return "just now";
  if (s < 60) return `${Math.floor(s)}s ago`;
  if (s < 3600) return `${Math.floor(s / 60)}m ago`;
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`;
  return new Date(ts * 1000).toLocaleDateString();
}
const titleCase = (s) => String(s || "").toLowerCase().replace(/_/g, " ")
  .replace(/\b\w/g, (c) => c.toUpperCase());

/* ── Toasts / busy ───────────────────────────────────────────────────── */
function toast(message, kind = "") {
  const el = document.createElement("div");
  el.className = `toast ${kind}`;
  el.textContent = message;
  $("#toasts").appendChild(el);
  setTimeout(() => el.remove(), 5200);
}
function setBusy(value) {
  busy = value;
  $$("button").forEach((b) => { if (!b.classList.contains("nav-item")) b.disabled = value; });
}

/* ── Navigation ──────────────────────────────────────────────────────── */
function showView(name) {
  $$(".nav-item").forEach((b) => b.classList.toggle("active", b.dataset.view === name));
  $$(".view").forEach((v) => v.classList.toggle("active", v.id === `view-${name}`));
  $("#main").scrollTop = 0;
  if (name === "overview") redrawScope();
  if (name === "analytics") drawTrend();
  if (name === "results") drawCaseSparks();
}

/* ── Pipeline + verdict ──────────────────────────────────────────────── */
function pipe(step, state, sub) {
  if (step === "reset") {
    $$(".pipe-step").forEach((el) => { el.className = "pipe-step"; });
    return;
  }
  const el = document.querySelector(`.pipe-step[data-step="${step}"]`);
  if (el) el.className = `pipe-step ${state}`;
  if (sub != null) {
    const s = document.querySelector(`[data-pipe-sub="${step}"]`);
    if (s) s.textContent = sub;
  }
}
function verdict(kind, icon, title, sub, meta = "") {
  $("#verdict").className = `verdict verdict-${kind}`;
  $("#verdict-icon").textContent = icon;
  $("#verdict-title").textContent = title;
  $("#verdict-sub").textContent = sub;
  $("#verdict-meta").textContent = meta;
}

/* ── State / station rendering ───────────────────────────────────────── */
function renderState(state) {
  if (!state) return;
  const active = state.active_firmware || "—";
  $("#kpi-active").textContent = active;
  $("#kpi-active-note").textContent = active === "unprovisioned" ? "no build deployed yet" : "on the DUT now";
  $("#kpi-lkg").textContent = state.last_known_good || "—";
  $("#kpi-baseline").textContent = state.baseline_version || "—";
  const temp = state.dut?.temperature_c;
  $("#kpi-temp").textContent = temp != null ? `${temp.toFixed(0)} °C` : "—";
  $("#kpi-temp").className = "kpi-value mono" + (temp >= 70 ? " fail" : "");
  $("#side-fw").textContent = active;
  const dbLabel = { mongodb: "MongoDB Atlas", sqlite: "SQLite" }[state.database] || "In-memory demo";
  $("#side-db").textContent = dbLabel;
  $("#st-database").textContent = dbLabel;
  if (state.version) $("#foot-version").textContent = `station service v${state.version}`;
  renderStation(state);
  if (state.baseline_version) {
    pipe("baseline", "done", state.baseline_version);
  }
}

function renderStation(state) {
  const st = state.station;
  if (!st) return;
  const backendLabel = {
    simulator: "Simulator", "ni-daqmx": "NI-DAQmx",
    scpi: "SCPI instrument", modbus: "Modbus TCP",
  }[st.backend] || st.backend;
  const conn = st.connection || "—";
  const dot = $("#station-dot");
  dot.className = "dot " + (conn === "connected" || conn === "simulated" ? "dot-live"
    : conn === "degraded" ? "dot-wait" : "dot-dead");
  $("#station-pill-text").textContent =
    `${st.name || "HIL station"} · ${backendLabel}${st.simulated ? " · simulated DUT" : ""} · ${conn}`;
  const chip = $("#station-conn-chip");
  chip.textContent = conn;
  chip.className = "chip " + (conn === "connected" || conn === "simulated" ? "chip-pass"
    : conn === "degraded" ? "chip-warn" : "chip-fail");
  $("#station-identity").textContent = st.simulated
    ? "Simulated DUT — physics model, no hardware attached."
    : (st.identity || backendLabel);
  $("#st-backend").textContent = backendLabel;
  $("#st-instrument").textContent = st.identity || "—";
  const setSpec = (id, on, onText, offText) => {
    const el = $(id);
    el.textContent = on ? onText : offText;
    el.className = on ? "ok" : "off";
  };
  setSpec("#st-flasher", st.flasher_configured, "Configured", "Not configured");
  setSpec("#st-webhook", st.webhook_configured, "Configured", "Not configured");
  setSpec("#st-schedule", !!st.schedule_minutes,
    `Every ${st.schedule_minutes} min`, "Off");
  setSpec("#st-auth", st.auth_required, "API key required", "Open (no key set)");
  $("#station-note").textContent = st.simulated
    ? "Point station.json at a SCPI instrument, Modbus device or NI-DAQmx chassis to run this same gate on hardware."
    : `${st.host ? `${st.host}:${st.port} · ` : ""}${st.last_error ? `Last error: ${st.last_error}` : "Instrument reachable."}`;
  $("#overview-sub").textContent = st.simulated
    ? "Regression gate on a simulated DUT. Same software drives SCPI, Modbus and NI-DAQmx stations."
    : `Regression gate on ${st.identity || backendLabel}.`;
}

/* ── Oscilloscope ────────────────────────────────────────────────────── */
let scopeState = { candidate: null, baseline: null, color: ACCENT, label: "no capture" };

function traceStats(samples) {
  const vmax = Math.max(...samples), vmin = Math.min(...samples);
  const tail = samples.slice(Math.floor(samples.length * 0.9));
  const steady = tail.reduce((a, b) => a + b, 0) / tail.length;
  const rms = Math.sqrt(samples.reduce((a, b) => a + b * b, 0) / samples.length);
  return { vmax, vmin, vpp: vmax - vmin, steady, rms };
}

function drawScope() {
  const canvas = $("#scope");
  if (!canvas || !canvas.clientWidth) return;
  const { candidate, baseline, color } = scopeState;
  const dpr = window.devicePixelRatio || 1;
  const w = canvas.clientWidth, h = 300;
  canvas.width = w * dpr; canvas.height = h * dpr;
  const ctx = canvas.getContext("2d");
  ctx.scale(dpr, dpr);
  ctx.fillStyle = "#070b0f";
  ctx.fillRect(0, 0, w, h);
  if (!candidate?.length) return;

  const all = baseline?.length ? [...candidate, ...baseline] : candidate;
  let lo = Math.min(...all, 0), hi = Math.max(...all, 0);
  const padV = (hi - lo || 1) * 0.14;
  lo -= padV; hi += padV;
  const mL = 52, mR = 14, mT = 16, mB = 26;
  const plotW = w - mL - mR, plotH = h - mT - mB;
  const X = (i, n) => mL + (i / (n - 1)) * plotW;
  const Y = (v) => mT + (1 - (v - lo) / (hi - lo)) * plotH;

  // graticule: 10 x 8 divisions, center lines brighter, tick marks
  ctx.lineWidth = 1;
  ctx.font = "10px ui-monospace, monospace";
  for (let d = 0; d <= 8; d++) {
    const y = mT + (plotH / 8) * d;
    const val = hi - ((hi - lo) / 8) * d;
    ctx.strokeStyle = d === 4 ? "rgba(167,180,194,.34)" : "rgba(167,180,194,.13)";
    ctx.beginPath(); ctx.moveTo(mL, y); ctx.lineTo(mL + plotW, y); ctx.stroke();
    ctx.fillStyle = "rgba(167,180,194,.75)";
    ctx.textAlign = "right";
    ctx.fillText(val.toFixed(2), mL - 7, y + 3);
  }
  for (let d = 0; d <= 10; d++) {
    const x = mL + (plotW / 10) * d;
    ctx.strokeStyle = d === 5 ? "rgba(167,180,194,.3)" : "rgba(167,180,194,.11)";
    ctx.beginPath(); ctx.moveTo(x, mT); ctx.lineTo(x, mT + plotH); ctx.stroke();
    if (d % 2 === 0) {
      ctx.fillStyle = "rgba(167,180,194,.6)";
      ctx.textAlign = "center";
      ctx.fillText(`${d * 10}%`, x, h - 8);
    }
  }
  // zero line
  if (lo < 0 && hi > 0) {
    ctx.strokeStyle = "rgba(230,237,243,.4)";
    ctx.setLineDash([3, 4]);
    ctx.beginPath(); ctx.moveTo(mL, Y(0)); ctx.lineTo(mL + plotW, Y(0)); ctx.stroke();
    ctx.setLineDash([]);
    ctx.fillStyle = "rgba(230,237,243,.65)";
    ctx.textAlign = "left";
    ctx.fillText("0 V", mL + 5, Y(0) - 5);
  }
  ctx.strokeStyle = "rgba(42,58,77,.9)";
  ctx.strokeRect(mL, mT, plotW, plotH);

  const plot = (samples, stroke, width, dash) => {
    ctx.beginPath();
    samples.forEach((v, i) => (i ? ctx.lineTo(X(i, samples.length), Y(v))
      : ctx.moveTo(X(i, samples.length), Y(v))));
    ctx.strokeStyle = stroke; ctx.lineWidth = width;
    ctx.setLineDash(dash || []);
    ctx.lineJoin = "round";
    ctx.stroke();
    ctx.setLineDash([]);
  };
  if (baseline?.length) plot(baseline, BASELINE_COLOR, 1.6, [6, 4]);
  // candidate area tint + trace
  ctx.beginPath();
  candidate.forEach((v, i) => (i ? ctx.lineTo(X(i, candidate.length), Y(v))
    : ctx.moveTo(X(i, candidate.length), Y(v))));
  ctx.lineTo(X(candidate.length - 1, candidate.length), Y(Math.max(lo, 0)));
  ctx.lineTo(X(0, candidate.length), Y(Math.max(lo, 0)));
  ctx.closePath();
  ctx.fillStyle = color + "14";
  ctx.fill();
  plot(candidate, color, 2.2);

  $("#scope-scale").textContent = `${((hi - lo) / 8).toFixed(2)} V/div`;
  const s = traceStats(candidate);
  $("#ro-vmax").textContent = `${s.vmax.toFixed(3)} V`;
  $("#ro-vmin").textContent = `${s.vmin.toFixed(3)} V`;
  $("#ro-vpp").textContent = `${s.vpp.toFixed(3)} V`;
  $("#ro-steady").textContent = `${s.steady.toFixed(3)} V`;
  $("#ro-rms").textContent = `${s.rms.toFixed(3)} V`;
  const driftEl = $("#ro-drift");
  if (baseline?.length) {
    const b = traceStats(baseline).steady;
    const d = b ? ((s.steady - b) / Math.abs(b)) * 100 : 0;
    driftEl.textContent = `${d >= 0 ? "+" : ""}${d.toFixed(2)} %`;
    driftEl.className = "mono" + (Math.abs(d) > 3 ? " bad" : Math.abs(d) > 2.1 ? " warn" : "");
  } else {
    driftEl.textContent = "—";
    driftEl.className = "mono";
  }
}
function redrawScope() { requestAnimationFrame(drawScope); }

function setScope(candidate, baseline, color, caseLabel, caption) {
  scopeState = { candidate, baseline, color, label: caseLabel };
  $("#scope-case").textContent = caseLabel;
  if (caption) $("#scope-caption").textContent = caption;
  redrawScope();
}

function drawSpark(canvas, samples, color) {
  if (!canvas || !samples?.length || !canvas.clientWidth) return;
  const dpr = window.devicePixelRatio || 1;
  const w = canvas.clientWidth, h = 72;
  canvas.width = w * dpr; canvas.height = h * dpr;
  const ctx = canvas.getContext("2d");
  ctx.scale(dpr, dpr);
  const lo = Math.min(...samples, 0), hi = Math.max(...samples, 0);
  const span = hi - lo || 1, pad = 6;
  const X = (i) => pad + (i / (samples.length - 1)) * (w - pad * 2);
  const Y = (v) => h - pad - ((v - lo) / span) * (h - pad * 2);
  ctx.strokeStyle = "rgba(167,180,194,.14)";
  for (let i = 1; i < 4; i++) {
    ctx.beginPath(); ctx.moveTo(0, (h / 4) * i); ctx.lineTo(w, (h / 4) * i); ctx.stroke();
  }
  ctx.beginPath();
  samples.forEach((v, i) => (i ? ctx.lineTo(X(i), Y(v)) : ctx.moveTo(X(i), Y(v))));
  ctx.lineTo(X(samples.length - 1), Y(lo)); ctx.lineTo(X(0), Y(lo)); ctx.closePath();
  ctx.fillStyle = color + "1a"; ctx.fill();
  ctx.beginPath();
  samples.forEach((v, i) => (i ? ctx.lineTo(X(i), Y(v)) : ctx.moveTo(X(i), Y(v))));
  ctx.strokeStyle = color; ctx.lineWidth = 1.8; ctx.lineJoin = "round"; ctx.stroke();
}

/* ── Results rendering ───────────────────────────────────────────────── */
const KEY_METRICS = ["steady_state", "settling_time_s", "rms", "steady_state_std", "freq_est_hz"];
const METRIC_UNIT = { steady_state: "V", settling_time_s: "s", rms: "V", steady_state_std: "V", freq_est_hz: "Hz" };

function primaryMetric(c) {
  const key = KEY_METRICS.find((k) => k in c.metrics) || Object.keys(c.metrics)[0];
  return { key, value: c.metrics[key] };
}

/* Drift for a case: prefer baseline-run metrics; fall back to parsing the
   regression engine's failure/warning strings (they carry exact numbers). */
function caseDrift(c) {
  const { key, value } = primaryMetric(c);
  const base = baselineCases[c.case_id]?.metrics?.[key];
  if (base != null && Math.abs(base) > 1e-9) {
    return { metric: key, measured: value, baseline: base,
             pct: ((value - base) / Math.abs(base)) * 100 };
  }
  const text = [...c.failures, ...c.warnings].join(" ");
  const m = text.match(/(\w+) regressed ([\d.]+)% vs baseline \(([\d.-]+) -> ([\d.-]+)/)
         || text.match(/(\w+) drifted ([\d.]+)% vs baseline/);
  if (m) {
    return { metric: m[1], measured: m[4] ? parseFloat(m[4]) : c.metrics[m[1]],
             baseline: m[3] ? parseFloat(m[3]) : null,
             pct: parseFloat(m[2]) };
  }
  return { metric: key, measured: value, baseline: null, pct: null };
}

function driftCell(d) {
  if (d.pct == null) return `<span class="drift-na">no baseline</span>`;
  const abs = Math.abs(d.pct);
  const cls = abs > 3 ? "bad" : abs > 2.1 ? "warn" : "";
  const width = Math.min(100, (abs / 25) * 100);
  return `<div class="drift-cell">
    <div class="drift-top"><span>${d.pct >= 0 ? "+" : ""}${d.pct.toFixed(2)}%</span>
    <span class="drift-na">${esc(d.metric)}</span></div>
    <div class="drift-bar"><i class="${cls}" style="width:${width}%"></i></div></div>`;
}

function renderRun(run, heading) {
  lastRun = run;
  const total = run.cases.length;
  $("#results-sub").textContent =
    `${heading} · run ${run.run_id} · firmware ${run.firmware_version}` +
    (run.baseline_version ? ` vs baseline ${run.baseline_version}` : "") +
    ` · suite ${run.suite}. Select a case to load its capture into the scope.`;
  $("#results-summary").hidden = false;
  $("#res-pass-chip").textContent = `${run.passed} passed`;
  $("#res-fail-chip").textContent = `${run.failed} failed`;
  const badge = $("#nav-results-badge");
  badge.hidden = false;
  badge.textContent = `${run.passed}/${total}`;
  badge.className = "nav-badge " + (run.failed ? "bad" : "good");
  const kpi = $("#kpi-lastrun");
  kpi.textContent = run.failed ? `${run.passed}/${total} passed` : `${total}/${total} passed`;
  kpi.className = "kpi-value " + (run.failed ? "fail" : "pass");
  $("#kpi-lastrun-note").textContent =
    `${run.firmware_version} · ${titleCase(run.status)} · ${relTime(run.started_at)}`;

  $("#results-body").innerHTML = run.cases.map((c) => {
    const d = caseDrift(c);
    return `<tr class="clickable" data-case="${esc(c.case_id)}" tabindex="0">
      <td><span class="cell-main">${esc(c.name)}</span>
          <span class="cell-sub mono">${esc(c.case_id)}</span></td>
      <td><span class="sev sev-${c.severity}">${titleCase(c.severity)}</span></td>
      <td class="num">${fmt(d.measured)} ${METRIC_UNIT[d.metric] || ""}</td>
      <td class="num">${d.baseline != null ? fmt(d.baseline) : "—"}</td>
      <td>${driftCell(d)}</td>
      <td class="num">${c.duration_s ? `${(c.duration_s * 1000).toFixed(0)} ms` : "—"}</td>
      <td><span class="link-btn">Scope</span></td></tr>`;
  }).join("");

  $("#case-grid").innerHTML = run.cases.map((c, i) => {
    const metrics = KEY_METRICS.filter((k) => k in c.metrics).slice(0, 3)
      .map((k) => `<span>${esc(k)} <b>${fmt(c.metrics[k])}</b></span>`).join("");
    const issues = [
      ...c.failures.map((f) => `<li>${esc(f)}</li>`),
      ...c.warnings.map((f) => `<li class="warn">${esc(f)}</li>`),
    ].join("");
    return `<button type="button" class="case-card" data-case="${esc(c.case_id)}"
        style="animation-delay:${i * 60}ms">
      <span class="case-top"><span class="case-id">${esc(c.case_id)}</span>
        <span class="sev sev-${c.severity}">${titleCase(c.severity)}</span></span>
      <span class="case-name">${esc(c.name)}</span>
      <canvas height="72"></canvas>
      <span class="case-metrics">${metrics}</span>
      ${issues ? `<ul class="failures">${issues}</ul>` : ""}
    </button>`;
  }).join("");

  $$("#results-body tr[data-case], #case-grid .case-card").forEach((el) => {
    const open = () => selectCase(el.dataset.case, true);
    el.addEventListener("click", open);
    el.addEventListener("keydown", (e) => { if (e.key === "Enter") open(); });
  });
  drawCaseSparks();
  if (run.cases.length) selectCase(run.cases[0].case_id, false);
}

function drawCaseSparks() {
  if (!lastRun) return;
  $$("#case-grid .case-card").forEach((card) => {
    const c = lastRun.cases.find((x) => x.case_id === card.dataset.case);
    if (c) drawSpark(card.querySelector("canvas"), c.samples_preview, SEV_COLOR[c.severity]);
  });
}

function selectCase(caseId, gotoOverview) {
  if (!lastRun) return;
  const c = lastRun.cases.find((x) => x.case_id === caseId);
  if (!c) return;
  selectedCaseId = caseId;
  $$("#results-body tr[data-case]").forEach((r) =>
    r.classList.toggle("selected", r.dataset.case === caseId));
  $$("#case-grid .case-card").forEach((r) =>
    r.classList.toggle("selected", r.dataset.case === caseId));
  const base = baselineCases[caseId]?.samples_preview;
  setScope(c.samples_preview, base, SEV_COLOR[c.severity], c.case_id,
    `${c.name} — firmware ${lastRun.firmware_version}` +
    (base ? ` vs golden baseline ${lastRun.baseline_version || ""} (dashed).` : ". No baseline capture stored for overlay."));
  if (gotoOverview) showView("overview");
}

/* Baseline overlay: find the stored baseline run and fetch its captures. */
async function loadBaselineCases(run) {
  if (!run?.baseline_version || run.baseline_version === run.firmware_version) {
    if (run && run.baseline_version === run.firmware_version) {
      baselineCases = Object.fromEntries(run.cases.map((c) => [c.case_id, c]));
    }
    return;
  }
  try {
    const history = await api("/api/runs?limit=50");
    const baseRun = history.find((r) =>
      r.firmware_version === run.baseline_version && r.suite === run.suite);
    if (!baseRun) return;
    const full = await api(`/api/runs/${baseRun.run_id}`);
    baselineCases = Object.fromEntries(full.cases.map((c) => [c.case_id, c]));
  } catch { /* overlay is best-effort */ }
}

/* ── History / audit / deployments ───────────────────────────────────── */
async function refreshPanels() {
  try {
    const [history, audit, deployments] = await Promise.all([
      api("/api/runs?limit=30"), api("/api/audit"), api("/api/deployments"),
    ]);
    $("#history-count").textContent = history.length ? `${history.length} stored` : "";
    $("#history-body").innerHTML = history.length
      ? history.map((r) => `<tr class="clickable" data-run="${esc(r.run_id)}" tabindex="0">
          <td class="mono">${esc(r.run_id.slice(0, 8))}</td>
          <td class="mono">${esc(r.firmware_version)}</td>
          <td>${esc(r.suite.replace(/_regression$/, "").replace(/_/g, " "))}</td>
          <td class="status-${r.status}">${titleCase(r.status)}</td>
          <td class="num">${r.passed} / ${r.passed + r.failed}</td>
          <td>${relTime(r.started_at)}</td></tr>`).join("")
      : `<tr><td colspan="6" class="empty-cell">No runs stored yet.</td></tr>`;
    $$("#history-body tr[data-run]").forEach((row) => {
      const open = async () => {
        try {
          const run = await api(`/api/runs/${row.dataset.run}`);
          await loadBaselineCases(run);
          renderRun(run, "Stored run");
          showView("results");
        } catch (err) { toast(err.message, "bad"); }
      };
      row.addEventListener("click", open);
      row.addEventListener("keydown", (e) => { if (e.key === "Enter") open(); });
    });

    $("#deployments-body").innerHTML = deployments.length
      ? deployments.slice(0, 15).map((d) => `<tr>
          <td class="mono">${esc(d.version)}</td>
          <td>${esc(titleCase(d.action))}</td>
          <td>${relTime(d.at)}</td></tr>`).join("")
      : `<tr><td colspan="3" class="empty-cell">No deployments yet.</td></tr>`;

    const auditCls = (e) => e.includes("rollback") ? "rollback"
      : e.includes("promoted") ? "promoted"
      : e.includes("baseline") ? "baseline" : "";
    $("#audit-timeline").innerHTML = audit.length
      ? audit.map((a) => `<li class="${auditCls(a.event)}">
          <span class="audit-event">${esc(a.event)}</span>
          <span class="audit-when">${relTime(a.at)}</span>
          <span class="audit-detail">${esc(a.detail)}</span></li>`).join("")
      : `<li class="empty-note">Every deploy, promotion and rollback is recorded here.</li>`;
    $("#mini-audit").innerHTML = audit.length
      ? audit.slice(0, 6).map((a) => `<li class="${auditCls(a.event)}">
          <b>${esc(a.event)}</b><span class="when">${relTime(a.at)}</span>
          <span class="detail">${esc(a.detail)}</span></li>`).join("")
      : `<li class="empty-note">No activity yet.</li>`;
  } catch { /* panels are best-effort */ }
}

/* ── Suites + presets ────────────────────────────────────────────────── */
async function loadSuites() {
  suitesCache = await api("/api/suites");
  $("#suite-picker").innerHTML = suitesCache.map((s) => `
    <button type="button" role="tab" class="suite-btn ${s.id === currentSuite ? "selected" : ""}"
      data-suite="${esc(s.id)}" aria-selected="${s.id === currentSuite}">
      <b>${esc(SUITE_LABELS[s.id] || titleCase(s.id))}</b>
      <span>${s.cases} cases · ${s.baseline_version ? `baseline ${esc(s.baseline_version)}` : "no baseline yet"}</span>
    </button>`).join("");
  $$(".suite-btn").forEach((b) => b.addEventListener("click", () => selectSuite(b.dataset.suite)));
  updateSuiteDesc();
}
function updateSuiteDesc() {
  const s = suitesCache.find((x) => x.id === currentSuite);
  if (s) $("#suite-desc").textContent = s.description || "";
  $("#pipeline-suite").textContent = currentSuite;
  const gate = document.querySelector('[data-pipe-sub="gate"]');
  if (gate && s) gate.textContent = `${s.cases} cases · dual detection`;
}
function selectSuite(id) {
  if (busy) return;
  currentSuite = id;
  $$(".suite-btn").forEach((b) => {
    b.classList.toggle("selected", b.dataset.suite === id);
    b.setAttribute("aria-selected", b.dataset.suite === id);
  });
  updateSuiteDesc();
  pipe("reset");
  const s = suitesCache.find((x) => x.id === id);
  if (s?.baseline_version) pipe("baseline", "done", s.baseline_version);
  verdict("idle", "–", `Suite selected: ${SUITE_LABELS[id] || id}`,
    "Deploy a preset or custom build. The golden baseline is established automatically if this suite has none.");
  refreshTrend();
}

async function loadPresets() {
  let presets;
  try { presets = await api("/api/presets"); } catch { presets = {}; }
  const order = ["v1.0.0", "v1.1.0", "v1.1.1"];
  $("#build-grid").innerHTML = order.map((v) => {
    const p = presets[v] || {};
    const meta = PRESET_META[v];
    const params = p.params || {};
    const row = (label, val) => `<tr><td>${label}</td><td>${val}</td></tr>`;
    return `<div class="panel build-card" data-build="${v}">
      <div class="build-top">
        <span class="build-ver mono">${v}</span>
        <span class="chip ${meta.cls}">${meta.chip}</span>
      </div>
      <p class="build-notes">${esc(p.notes || "")}</p>
      <table class="param-table">
        ${row("Gain", fmt(params.gain, 3))}
        ${row("Offset", params.offset != null ? `${(params.offset * 1000).toFixed(0)} mV` : "—")}
        ${row("Time constant τ", params.time_constant_s != null ? `${(params.time_constant_s * 1000).toFixed(0)} ms` : "—")}
        ${row("Noise σ", params.noise_std != null ? `${(params.noise_std * 1000).toFixed(1)} mV` : "—")}
        ${row("Checksum", p.checksum ? `${p.checksum.slice(0, 10)}…` : "sealed on deploy")}
      </table>
      <button type="button" class="btn ${meta.primary ? "btn-primary" : ""}"
        data-preset="${v}">${meta.action}</button>
    </div>`;
  }).join("");
  $$("[data-preset]").forEach((b) =>
    b.addEventListener("click", () => deployPreset(b.dataset.preset)));
}

/* ── Deployment flows ────────────────────────────────────────────────── */
async function ensureBaseline() {
  const suites = await api("/api/suites");
  suitesCache = suites;
  const mine = suites.find((s) => s.id === currentSuite);
  if (!mine?.baseline_version) {
    pipe("baseline", "active", "running v1.0.0");
    verdict("busy", "…", "Establishing golden baseline",
      "Flashing v1.0.0 and running the suite to capture the reference.");
    const res = await post(`/api/deploy-preset/v1.0.0?suite=${currentSuite}`);
    baselineCases = Object.fromEntries(res.run.cases.map((c) => [c.case_id, c]));
    renderState(res.state);
    pipe("baseline", "done", "v1.0.0");
    await loadSuites();
    await sleep(400);
  } else {
    pipe("baseline", "done", mine.baseline_version);
  }
}

async function showOutcome(res, heading) {
  await loadBaselineCases(res.run);
  renderRun(res.run, heading);
  renderState(res.state);
  const meta = `run ${res.run.run_id.slice(0, 8)} · ${res.run.passed}/${res.run.cases.length} cases`;
  if (res.action === "promoted") {
    pipe("deploy", "done", res.candidate_version);
    pipe("gate", "done", `${res.run.passed}/${res.run.cases.length} passed`);
    pipe("verdict", "done", "promoted");
    verdict("good", "✓", `${res.candidate_version} promoted to last-known-good`,
      `All ${res.run.passed} cases passed against the golden baseline. The station now runs this build.`, meta);
    toast(`${res.candidate_version} promoted to last-known-good`, "good");
  } else if (res.action === "rolled_back") {
    pipe("deploy", "done", res.candidate_version);
    pipe("gate", "failed", `${res.run.failed}/${res.run.cases.length} failed`);
    pipe("verdict", "failed", "rolled back");
    const verified = res.verification_run && !res.verification_run.failed;
    verdict("bad", "✕", "Regression caught — automatic rollback",
      `${res.candidate_version} failed ${res.run.failed} of ${res.run.cases.length} cases. ` +
      `Station restored to ${res.active_version}${verified ? " and re-verified against the baseline" : ""}. ` +
      `The bad build never shipped.`, meta);
    toast(`${res.candidate_version} regressed — rolled back to ${res.active_version}`, "bad");
  } else if (res.action === "baseline_established") {
    baselineCases = Object.fromEntries(res.run.cases.map((c) => [c.case_id, c]));
    pipe("baseline", "done", res.active_version);
    pipe("deploy", "done", res.active_version);
    pipe("gate", "done", `${res.run.passed}/${res.run.cases.length} passed`);
    pipe("verdict", "done", "baseline set");
    verdict("good", "✓", "Golden baseline established",
      `${res.active_version} passed ${res.run.passed}/${res.run.cases.length} cases. Every future build is judged against this reference.`, meta);
    toast("Golden baseline established (v1.0.0)", "good");
  }
  markActiveBuild(res.state?.active_firmware);
}

function markActiveBuild(version) {
  $$(".build-card").forEach((card) =>
    card.classList.toggle("is-active", card.dataset.build === version));
}

async function deployPreset(version) {
  if (busy) return;
  setBusy(true);
  showView("overview");
  pipe("reset");
  try {
    if (version !== "v1.0.0") await ensureBaseline();
    pipe("deploy", "active", version);
    verdict("busy", "…", `Deploying ${version}`,
      version === "v1.0.0" ? "Flashing the known-good build."
        : "Flashing candidate, then running the regression gate.");
    await sleep(500);
    pipe("deploy", "done", version);
    pipe("gate", "active", "running suite");
    const res = await post(`/api/deploy-preset/${version}?suite=${currentSuite}`);
    await sleep(450);
    await showOutcome(res, `Deploy ${version}`);
    await refreshPanels(); refreshTrend(); loadSuites();
  } catch (err) {
    verdict("bad", "!", "Deployment failed", err.message);
    toast(err.message, "bad");
  } finally { setBusy(false); }
}

async function runDemo() {
  if (busy) return;
  setBusy(true);
  showView("overview");
  try {
    await post("/api/reset");
    baselineCases = {};
    currentSuite = "motor_controller";
    await loadSuites();
    toast("Demo: golden baseline, regressed build, automatic rollback, fixed build");
    const steps = [
      ["v1.0.0", "Step 1 of 3 — establishing the golden baseline (v1.0.0)"],
      ["v1.1.0", "Step 2 of 3 — deploying v1.1.0, the regressed build"],
      ["v1.1.1", "Step 3 of 3 — deploying v1.1.1, the fixed build"],
    ];
    for (const [version, title] of steps) {
      pipe("reset");
      if (version !== "v1.0.0") pipe("baseline", "done", "v1.0.0");
      pipe("deploy", "active", version);
      verdict("busy", "…", title, "Running the 6-case motor-controller regression suite.");
      await sleep(750);
      pipe("deploy", "done", version);
      pipe("gate", "active", "running suite");
      const res = await post(`/api/deploy-preset/${version}?suite=${currentSuite}`);
      await sleep(600);
      await showOutcome(res, `Demo · ${version}`);
      await refreshPanels(); refreshTrend();
      await sleep(2100);
    }
    verdict("good", "✓", "Demo complete — station is safe",
      "The regressed build was stopped at the gate and rolled back. v1.1.1 is the last-known-good build.",
      "baseline → rollback → promote");
    await loadSuites();
  } catch (err) {
    verdict("bad", "!", "Demo failed", err.message);
    toast(err.message, "bad");
  } finally { setBusy(false); }
}

async function deployCustom() {
  if (busy) return;
  const version = $("#custom-ver").value.trim() || "v2.0.0-custom";
  const params = {
    gain: parseFloat($("#s-gain").value),
    offset: parseFloat($("#s-offset").value),
    time_constant_s: parseFloat($("#s-tau").value),
    noise_std: parseFloat($("#s-noise").value),
    saturation: 10.0,
    temperature_c: 42.0,
  };
  setBusy(true);
  showView("overview");
  pipe("reset");
  try {
    await ensureBaseline();
    pipe("deploy", "active", version);
    verdict("busy", "…", `Deploying ${version}`,
      `gain ${params.gain.toFixed(3)} · offset ${(params.offset * 1000).toFixed(0)} mV · ` +
      `τ ${(params.time_constant_s * 1000).toFixed(0)} ms · noise ${(params.noise_std * 1000).toFixed(1)} mV`);
    await sleep(500);
    pipe("deploy", "done", version);
    pipe("gate", "active", "running suite");
    const res = await post("/api/deploy",
      { version, params, suite: currentSuite, notes: "custom build from dashboard" });
    await sleep(450);
    await showOutcome(res, `Custom build ${version}`);
    await refreshPanels(); refreshTrend();
  } catch (err) {
    verdict("bad", "!", "Deploy failed", err.message);
    toast(err.message, "bad");
  } finally { setBusy(false); }
}

/* ── Analytics: Cpk + SPC ────────────────────────────────────────────── */
async function runCpk() {
  if (busy) return;
  setBusy(true);
  try {
    await ensureBaseline();
    toast("Running the 30-unit repeatability study");
    const r = await post("/api/repeatability", { repetitions: 30, suite: currentSuite });
    $("#cpk-summary").innerHTML =
      `Worst-case Cpk <b>${r.worst_cpk?.toFixed(2) ?? "—"}</b> · ` +
      `${esc(titleCase(r.overall_verdict))} · ${r.repetitions} units · firmware ${esc(r.firmware_version)}`;
    const cpkCls = (v) => v == null ? "" : v >= 1.33 ? "cpk-good" : v >= 1 ? "cpk-mid" : "cpk-bad";
    $("#cpk-body").innerHTML = [...r.rows]
      .sort((a, b) => (a.cpk ?? 99) - (b.cpk ?? 99))
      .map((row) => `<tr>
        <td><span class="cell-main mono">${esc(row.case_id)}</span>
            <span class="cell-sub">${esc(row.metric)}</span></td>
        <td class="num">${row.lsl != null ? fmt(row.lsl) : "—"}</td>
        <td class="num">${fmt(row.mean)}</td>
        <td class="num">${fmt(row.sigma)}</td>
        <td class="num">${row.usl != null ? fmt(row.usl) : "—"}</td>
        <td class="num ${cpkCls(row.cpk)}">${row.cpk?.toFixed(2) ?? "∞"}</td>
        <td>${esc(titleCase(row.verdict))}</td></tr>`).join("");
    toast(`Cpk study complete — worst case ${r.worst_cpk?.toFixed(2)}`, "good");
  } catch (err) {
    toast(err.message, "bad");
  } finally { setBusy(false); }
}

async function refreshTrend() {
  try {
    trendCache = await api(`/api/trends?suite=${currentSuite}&metric=steady_state`);
    drawTrend();
  } catch { /* trend is best-effort */ }
}

function drawTrend() {
  const canvas = $("#trend-chart");
  const t = trendCache;
  if (!canvas || !canvas.clientWidth) return;
  const dpr = window.devicePixelRatio || 1;
  const w = canvas.clientWidth, h = 280;
  canvas.width = w * dpr; canvas.height = h * dpr;
  const ctx = canvas.getContext("2d");
  ctx.scale(dpr, dpr);
  ctx.fillStyle = "#070b0f";
  ctx.fillRect(0, 0, w, h);
  ctx.font = "10px ui-monospace, monospace";
  if (!t?.points?.length) {
    ctx.fillStyle = "rgba(167,180,194,.7)";
    ctx.textAlign = "center";
    ctx.fillText("No stored runs for this suite yet", w / 2, h / 2);
    return;
  }
  $("#trend-meta").textContent = `${t.metric} · ${t.case_id}`;
  const vals = t.points.map((p) => p.value);
  const base = t.baseline_value ?? vals[0];
  const cl = t.control_limits;
  let lo = Math.min(...vals, base * 0.97, cl?.lcl ?? Infinity);
  let hi = Math.max(...vals, base * 1.03, cl?.ucl ?? -Infinity);
  const padV = (hi - lo || 1) * 0.12;
  lo -= padV; hi += padV;
  const mL = 48, mR = 52, mT = 18, mB = 34;
  const plotW = w - mL - mR, plotH = h - mT - mB;
  const X = (i) => mL + (t.points.length === 1 ? plotW / 2
    : (i / (t.points.length - 1)) * plotW);
  const Y = (v) => mT + (1 - (v - lo) / (hi - lo)) * plotH;

  // grid + y labels
  for (let d = 0; d <= 4; d++) {
    const v = lo + ((hi - lo) / 4) * d, y = Y(v);
    ctx.strokeStyle = "rgba(167,180,194,.12)";
    ctx.beginPath(); ctx.moveTo(mL, y); ctx.lineTo(mL + plotW, y); ctx.stroke();
    ctx.fillStyle = "rgba(167,180,194,.75)";
    ctx.textAlign = "right";
    ctx.fillText(v.toFixed(2), mL - 7, y + 3);
  }
  ctx.fillStyle = "rgba(167,180,194,.6)";
  ctx.textAlign = "left";
  ctx.fillText("V", 8, mT - 6);
  // ±3% baseline band
  ctx.fillStyle = "rgba(52,211,153,.08)";
  ctx.fillRect(mL, Y(base * 1.03), plotW, Y(base * 0.97) - Y(base * 1.03));
  const hline = (v, color, dash, label) => {
    if (v == null || v < lo || v > hi) return;
    ctx.strokeStyle = color; ctx.setLineDash(dash);
    ctx.beginPath(); ctx.moveTo(mL, Y(v)); ctx.lineTo(mL + plotW, Y(v)); ctx.stroke();
    ctx.setLineDash([]);
    ctx.fillStyle = color; ctx.textAlign = "left";
    ctx.fillText(label, mL + plotW + 6, Y(v) + 3);
  };
  hline(base, "rgba(52,211,153,.8)", [5, 5], "baseline");
  if (cl) {
    hline(cl.ucl, "rgba(242,109,109,.75)", [2, 4], "UCL +3σ");
    hline(cl.mean, "rgba(167,180,194,.6)", [2, 4], "mean");
    hline(cl.lcl, "rgba(242,109,109,.75)", [2, 4], "LCL −3σ");
  }
  ctx.strokeStyle = "rgba(42,58,77,.9)";
  ctx.strokeRect(mL, mT, plotW, plotH);
  // series
  ctx.beginPath();
  t.points.forEach((p, i) => (i ? ctx.lineTo(X(i), Y(p.value)) : ctx.moveTo(X(i), Y(p.value))));
  ctx.strokeStyle = ACCENT; ctx.lineWidth = 2; ctx.lineJoin = "round"; ctx.stroke();
  const outSet = new Set(t.out_of_control || []);
  t.points.forEach((p, i) => {
    const bad = outSet.has(p.run_id)
      || (base && Math.abs(p.value - base) / Math.abs(base) > 0.03);
    ctx.beginPath(); ctx.arc(X(i), Y(p.value), 5, 0, Math.PI * 2);
    ctx.fillStyle = bad ? "#f26d6d" : ACCENT;
    ctx.fill();
    ctx.strokeStyle = "#070b0f"; ctx.lineWidth = 1.5; ctx.stroke();
    ctx.fillStyle = "rgba(230,237,243,.85)";
    ctx.textAlign = "center";
    ctx.fillText(p.value.toFixed(2), X(i), Y(p.value) - 11);
    ctx.fillStyle = "rgba(167,180,194,.8)";
    ctx.fillText(p.firmware_version, X(i), h - 18);
    ctx.fillText(relTime(p.started_at), X(i), h - 6);
  });
  const spikes = t.points.filter((p) =>
    base && Math.abs(p.value - base) / Math.abs(base) > 0.03);
  $("#trend-caption").textContent = spikes.length
    ? `${[...new Set(spikes.map((p) => p.firmware_version))].join(", ")} outside the ±3% baseline band — the gate caught it before promotion.`
    : "All stored runs inside the ±3% baseline band.";
}

/* ── Wiring ──────────────────────────────────────────────────────────── */
function bindSliders() {
  const fmtMap = {
    "s-gain": (v) => ["o-gain", v.toFixed(3)],
    "s-offset": (v) => ["o-offset", `${(v * 1000).toFixed(0)} mV`],
    "s-tau": (v) => ["o-tau", `${(v * 1000).toFixed(0)} ms`],
    "s-noise": (v) => ["o-noise", `${(v * 1000).toFixed(1)} mV`],
  };
  Object.entries(fmtMap).forEach(([id, f]) => {
    const input = document.getElementById(id);
    const update = () => {
      const [out, text] = f(parseFloat(input.value));
      document.getElementById(out).textContent = text;
    };
    input.addEventListener("input", update);
    update();
  });
}

function startClock() {
  const tick = () => {
    $("#clock").textContent = new Date().toLocaleTimeString([], { hour12: false });
  };
  tick();
  setInterval(tick, 1000);
}

async function init() {
  bindSliders();
  startClock();
  $$(".nav-item").forEach((b) => b.addEventListener("click", () => showView(b.dataset.view)));
  $$("[data-goto]").forEach((b) => b.addEventListener("click", () => showView(b.dataset.goto)));
  $("#btn-demo").addEventListener("click", runDemo);
  $("#btn-demo-top").addEventListener("click", runDemo);
  $("#btn-bad").addEventListener("click", () => deployPreset("v1.1.0"));
  $("#btn-custom").addEventListener("click", deployCustom);
  $("#btn-cpk").addEventListener("click", runCpk);
  $("#btn-reset").addEventListener("click", async () => {
    if (busy) return;
    setBusy(true);
    try {
      const res = await post("/api/reset");
      baselineCases = {}; lastRun = null;
      pipe("reset");
      verdict("idle", "–", "Station reset", "Run the demo or deploy a build to begin.");
      $("#results-body").innerHTML =
        `<tr><td colspan="7" class="empty-cell">No results yet — the gate has not run.</td></tr>`;
      $("#case-grid").innerHTML = "";
      $("#results-summary").hidden = true;
      $("#nav-results-badge").hidden = true;
      $("#kpi-lastrun").textContent = "No runs";
      $("#kpi-lastrun").className = "kpi-value";
      $("#kpi-lastrun-note").textContent = "deploy a build to begin";
      renderState(res.state);
      await loadSuites(); refreshPanels(); refreshTrend();
      idleScope();
      toast("Station reset");
    } catch (err) { toast(err.message, "bad"); }
    finally { setBusy(false); }
  });
  let resizeTimer;
  window.addEventListener("resize", () => {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(() => { drawScope(); drawTrend(); drawCaseSparks(); }, 120);
  });

  idleScope();
  try {
    const health = await api("/api/health");
    $("#side-api").textContent = health.status === "ok" ? "Live" : "Degraded";
    renderState(health);
    markActiveBuild(health.active_firmware);
    await Promise.all([loadSuites(), loadPresets()]);
    refreshPanels(); refreshTrend();
    // Restore the most recent run so the console never opens empty.
    const history = await api("/api/runs?limit=1").catch(() => []);
    if (history.length && !new URLSearchParams(location.search).has("demo")) {
      const run = await api(`/api/runs/${history[0].run_id}`).catch(() => null);
      if (run) {
        await loadBaselineCases(run);
        renderRun(run, "Latest stored run");
        verdict(run.failed ? "bad" : "good", run.failed ? "✕" : "✓",
          run.failed ? `Latest run: ${run.firmware_version} failed the gate`
                     : `Latest run: ${run.firmware_version} passed the gate`,
          `${run.passed}/${run.cases.length} cases passed. Deploy a build or run the demo to see the full story.`,
          `run ${run.run_id.slice(0, 8)}`);
        pipe("baseline", run.baseline_version ? "done" : "", run.baseline_version || "not established");
        pipe("deploy", "done", run.firmware_version);
        pipe("gate", run.failed ? "failed" : "done", `${run.passed}/${run.cases.length} passed`);
        pipe("verdict", run.failed ? "failed" : "done", run.failed ? "rolled back" : "promoted");
      }
    }
  } catch {
    $("#side-api").textContent = "Offline";
    $("#station-dot").className = "dot dot-dead";
    $("#station-pill-text").textContent = "Station unreachable";
    verdict("bad", "!", "Backend unreachable",
      "Start it with: hil-runner serve --port 8000 — or check the deployment.");
    loadPresets();
  }
  if (new URLSearchParams(location.search).has("demo")) {
    setTimeout(runDemo, 600);
  }
}

function idleScope() {
  const idle = Array.from({ length: 160 }, (_, i) =>
    2 * (1 - Math.exp(-i / 26)) + Math.sin(i / 4.5) * 0.008);
  const base = Array.from({ length: 160 }, (_, i) =>
    2 * (1 - Math.exp(-i / 26)));
  setScope(idle, base, ACCENT, "idle preview",
    "Idle step-response preview (candidate vs baseline). Deploy a build for a live DUT capture.");
}

document.addEventListener("DOMContentLoaded", init);
