"use strict";
const $ = (s) => document.querySelector(s);
const $$ = (s) => [...document.querySelectorAll(s)];
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
let busy = false;
let lastRun = null;
let currentSuite = "motor_controller";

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

/* ── UI helpers ──────────────────────────────────────────────────────── */
function toast(message, kind = "") {
  const el = document.createElement("div");
  el.className = `toast ${kind}`;
  el.textContent = message;
  $("#toasts").appendChild(el);
  setTimeout(() => el.remove(), 5200);
}

function setBusy(value) {
  busy = value;
  $$("button").forEach((b) => (b.disabled = value));
}

function pipe(step, state) {
  // state: "active" | "done" | "failed" | "" ; step: name or "reset"
  if (step === "reset") {
    $$(".pipe-step").forEach((el) => (el.className = "pipe-step"));
    return;
  }
  const el = document.querySelector(`.pipe-step[data-step="${step}"]`);
  if (el) el.className = `pipe-step ${state}`;
}

function verdict(kind, icon, title, sub) {
  const box = $("#verdict");
  box.className = `verdict verdict-${kind}`;
  $("#verdict-icon").textContent = icon;
  $("#verdict-title").textContent = title;
  $("#verdict-sub").textContent = sub;
}

function renderState(state) {
  if (!state) return;
  $("#pill-fw").textContent = state.last_known_good || state.active_firmware || "—";
  $("#st-active").textContent = state.active_firmware || "—";
  $("#st-lkg").textContent = state.last_known_good || "—";
  $("#st-baseline").textContent = state.baseline_version || "—";
  const temp = state.dut?.temperature_c;
  $("#st-temp").textContent = temp != null ? `${temp.toFixed(0)} °C` : "—";
  const db = $("#pill-db");
  db.textContent =
    state.database === "mongodb" ? "DB: MongoDB Atlas" :
    state.database === "sqlite" ? "DB: SQLite" : "DB: demo mode";
  db.title = state.database === "mongodb"
    ? "Persistent storage on MongoDB Atlas"
    : "In-memory demo store — set MONGODB_URI for persistent MongoDB Atlas storage";
  renderStation(state);
}

function renderStation(state) {
  const st = state.station;
  if (!st) return;
  const backendLabel = {
    simulator: "Simulator", "ni-daqmx": "NI-DAQmx", scpi: "SCPI instrument",
    modbus: "Modbus TCP",
  }[st.backend] || st.backend;
  $("#station-title").textContent =
    `Test station · ${backendLabel}${st.simulated ? " (simulated DUT)" : ""}`;
  $("#st-backend").textContent = backendLabel;
  $("#st-connection").textContent = st.connection;
  $("#st-instrument").textContent = st.identity || "—";
  $("#st-flasher").textContent = st.flasher_configured ? "Configured" : "Not configured";
  $("#st-webhook").textContent = st.webhook_configured ? "Configured" : "Not configured";
  $("#st-schedule").textContent = st.schedule_minutes
    ? `Every ${st.schedule_minutes} min` : "Off";
  $("#st-auth").textContent = st.auth_required ? "API key required" : "Open (no key set)";
  $("#st-database").textContent = state.database || "—";
  $("#station-sub").textContent = st.simulated
    ? "Simulated DUT — physics model, no hardware attached. Point station.json at a real instrument to run this station for real."
    : `${st.name} · ${st.identity}${st.host ? ` · ${st.host}:${st.port}` : ""}`;
}

/* ── Waveforms ───────────────────────────────────────────────────────── */
function drawWave(canvas, samples, color = "#3fb8cc", label = "") {
  if (!canvas || !samples?.length) return;
  const dpr = window.devicePixelRatio || 1;
  const w = canvas.clientWidth || 520;
  const h = canvas.clientHeight || 110;
  canvas.width = w * dpr;
  canvas.height = h * dpr;
  const ctx = canvas.getContext("2d");
  ctx.scale(dpr, dpr);
  const lo = Math.min(...samples, 0);
  const hi = Math.max(...samples, 0);
  const span = hi - lo || 1;
  const pad = 10;
  const X = (i) => pad + (i / (samples.length - 1)) * (w - pad * 2);
  const Y = (v) => h - pad - ((v - lo) / span) * (h - pad * 2);

  ctx.strokeStyle = "rgba(163,171,179,.14)";
  ctx.lineWidth = 1;
  for (let i = 1; i < 4; i++) {
    ctx.beginPath(); ctx.moveTo(0, (h / 4) * i); ctx.lineTo(w, (h / 4) * i); ctx.stroke();
  }
  if (lo < 0 && hi > 0) {
    ctx.strokeStyle = "rgba(163,171,179,.35)";
    ctx.beginPath(); ctx.moveTo(0, Y(0)); ctx.lineTo(w, Y(0)); ctx.stroke();
  }
  // area fill (flat tint)
  ctx.beginPath();
  samples.forEach((v, i) => (i ? ctx.lineTo(X(i), Y(v)) : ctx.moveTo(X(i), Y(v))));
  ctx.lineTo(X(samples.length - 1), Y(lo));
  ctx.lineTo(X(0), Y(lo));
  ctx.closePath();
  ctx.fillStyle = color + "1f";
  ctx.fill();
  // line
  ctx.beginPath();
  samples.forEach((v, i) => (i ? ctx.lineTo(X(i), Y(v)) : ctx.moveTo(X(i), Y(v))));
  ctx.strokeStyle = color;
  ctx.lineWidth = 2;
  ctx.stroke();
  ctx.fillStyle = "rgba(231,234,236,.75)";
  ctx.font = "10px ui-monospace, monospace";
  ctx.fillText(`${hi.toFixed(2)} V`, 6, 13);
  ctx.fillText(`${lo.toFixed(2)} V`, 6, h - 5);
  if (label) $("#wave-caption").textContent = label;
}

const SEV_COLOR = { PASS: "#57b07f", WARN: "#d2a24c", FAIL: "#d96f63", CRITICAL: "#d96f63" };
const KEY_METRICS = ["steady_state", "settling_time_s", "rms", "steady_state_std", "freq_est_hz"];

function renderRun(run, heading) {
  lastRun = run;
  $("#results-sub").textContent =
    `${heading} · run ${run.run_id} · firmware ${run.firmware_version}` +
    (run.baseline_version ? ` vs baseline ${run.baseline_version}` : "") +
    ` · ${run.passed} passed / ${run.failed} failed. Select a card to inspect its waveform.`;
  const wrap = $("#cases");
  wrap.innerHTML = "";
  run.cases.forEach((c, idx) => {
    const card = document.createElement("article");
    card.className = "case glass";
    card.style.animationDelay = `${idx * 70}ms`;
    const metrics = KEY_METRICS.filter((k) => k in c.metrics)
      .slice(0, 3)
      .map((k) => `<span>${k} <b>${c.metrics[k].toFixed(4)}</b></span>`)
      .join("");
    const issues = [
      ...c.failures.map((f) => `<li>${f}</li>`),
      ...c.warnings.map((f) => `<li class="warn">${f}</li>`),
    ].join("");
    card.innerHTML = `
      <div class="case-top"><span class="case-id">${c.case_id}</span>
        <span class="sev sev-${c.severity}">${c.severity[0] + c.severity.slice(1).toLowerCase()}</span></div>
      <div class="case-name">${c.name}</div>
      <canvas height="74"></canvas>
      <div class="case-metrics">${metrics}</div>
      ${issues ? `<ul class="failures">${issues}</ul>` : ""}`;
    card.addEventListener("click", () => selectCase(card, c));
    wrap.appendChild(card);
    requestAnimationFrame(() =>
      drawWave(card.querySelector("canvas"), c.samples_preview, SEV_COLOR[c.severity]));
  });
  const first = wrap.querySelector(".case");
  if (first && run.cases[0]) selectCase(first, run.cases[0], false);
}

function selectCase(card, c, scroll = true) {
  $$(".case").forEach((el) => el.classList.remove("selected"));
  card.classList.add("selected");
  drawWave($("#hero-wave"), c.samples_preview, SEV_COLOR[c.severity],
    `${c.case_id} — captured DUT response`);
  if (scroll) $(".console").scrollIntoView({ behavior: "smooth", block: "nearest" });
}

/* ── History & audit ─────────────────────────────────────────────────── */
async function refreshPanels() {
  try {
    const [history, audit] = await Promise.all([api("/api/runs"), api("/api/audit")]);
    $("#history tbody").innerHTML = history.length
      ? history.map((r) => `<tr><td>${r.run_id.slice(0, 8)}</td><td>${r.firmware_version}</td>
          <td class="status-${r.status}">${r.status[0] + r.status.slice(1).toLowerCase().replace("_"," ")}</td><td>${r.passed} pass / ${r.failed} fail</td></tr>`).join("")
      : `<tr><td colspan="4" class="muted">No runs yet</td></tr>`;
    $("#audit").innerHTML = audit.length
      ? audit.slice(0, 14).map((a) => {
          const cls = a.event.includes("rollback") ? "rollback"
            : a.event.includes("promoted") ? "promoted" : "";
          return `<li class="${cls}"><b>${a.event}</b><br>${a.detail}</li>`;
        }).join("")
      : `<li class="muted">Every deploy, promotion and rollback is recorded here.</li>`;
  } catch { /* panels are best-effort */ }
}

/* ── Flows ───────────────────────────────────────────────────────────── */
async function ensureBaseline() {
  const suites = await api("/api/suites");
  const mine = suites.find((s) => s.id === currentSuite);
  if (!mine?.baseline_version) {
    pipe("baseline", "active");
    verdict("busy", "…", "Establishing golden baseline", "Flashing v1.0.0 and running the suite.");
    const res = await post(`/api/deploy-preset/v1.0.0?suite=${currentSuite}`);
    renderState(res.state);
    pipe("baseline", "done");
    await sleep(450);
  } else {
    pipe("baseline", "done");
  }
}

function showOutcome(res, candidateLabel) {
  renderRun(res.run, candidateLabel);
  renderState(res.state);
  if (res.action === "promoted") {
    pipe("gate", "done"); pipe("verdict", "done");
    verdict("good", "✓", `${res.candidate_version} promoted`,
      `All ${res.run.passed} cases passed against the baseline. It is now the last-known-good build.`);
    toast(`${res.candidate_version} promoted to last-known-good`, "good");
  } else if (res.action === "rolled_back") {
    pipe("gate", "failed"); pipe("verdict", "failed");
    const verified = res.verification_run && !res.verification_run.failed;
    verdict("bad", "✕", "Regression caught — rolled back",
      `${res.candidate_version} failed ${res.run.failed}/${res.run.cases.length} cases. ` +
      `Station restored to ${res.active_version}` +
      (verified ? " and re-verified." : "."));
    toast(`${res.candidate_version} regressed — rolled back to ${res.active_version}`, "bad");
  } else if (res.action === "baseline_established") {
    pipe("baseline", "done"); pipe("deploy", "done"); pipe("gate", "done"); pipe("verdict", "done");
    verdict("good", "✓", "Golden baseline established",
      `${res.active_version} passed ${res.run.passed}/${res.run.cases.length} cases. Every future build is judged against it.`);
    toast("Golden baseline established (v1.0.0)", "good");
  }
}

async function deployPreset(version) {
  if (busy) return;
  setBusy(true);
  pipe("reset");
  try {
    if (version !== "v1.0.0") await ensureBaseline();
    pipe("deploy", "active");
    verdict("busy", "…", `Deploying ${version}`,
      version === "v1.0.0" ? "Flashing known-good build." : "Flashing candidate, then running the regression gate.");
    await sleep(550);
    pipe("deploy", "done"); pipe("gate", "active");
    const res = await post(`/api/deploy-preset/${version}?suite=${currentSuite}`);
    await sleep(500);
    showOutcome(res, `Deploy ${version}`);
    await refreshPanels(); refreshTrend();
    $("#results-section").scrollIntoView({ behavior: "smooth", block: "start" });
  } catch (err) {
    verdict("bad", "!", "Something went wrong", err.message);
    toast(err.message, "bad");
  } finally {
    setBusy(false);
  }
}

async function runDemo() {
  if (busy) return;
  setBusy(true);
  try {
    await post("/api/reset");
    currentSuite = "motor_controller";
    $$(".suite-btn").forEach((b) => b.classList.toggle("selected", b.dataset.suite === currentSuite));
    pipe("reset");
    toast("Demo: baseline, then the regressed build, rollback, and the fixed build");
    for (const version of ["v1.0.0", "v1.1.0", "v1.1.1"]) {
      pipe("reset");
      if (version !== "v1.0.0") pipe("baseline", "done");
      pipe("deploy", "active");
      verdict("busy", "…",
        version === "v1.0.0" ? "Step 1 of 3: establishing the golden baseline (v1.0.0)"
        : version === "v1.1.0" ? "Step 2 of 3: deploying v1.1.0, the regressed build"
        : "Step 3 of 3: deploying v1.1.1, the fixed build",
        "Running the 6-case HIL regression suite.");
      await sleep(800);
      pipe("deploy", "done"); pipe("gate", "active");
      const res = await post(`/api/deploy-preset/${version}?suite=${currentSuite}`);
      await sleep(650);
      showOutcome(res, `Demo · ${version}`);
      await refreshPanels(); refreshTrend();
      await sleep(1900);
    }
    verdict("good", "✓", "Demo complete — station is safe",
      "The regressed build was stopped at the gate. v1.1.1 is the last-known-good build.");
    $("#results-section").scrollIntoView({ behavior: "smooth" });
  } catch (err) {
    verdict("bad", "!", "Demo failed", err.message);
    toast(err.message, "bad");
  } finally {
    setBusy(false);
  }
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
  pipe("reset");
  try {
    await ensureBaseline();
    pipe("deploy", "active");
    verdict("busy", "…", `Deploying ${version}`,
      `gain ${params.gain.toFixed(3)} · offset ${(params.offset * 1000).toFixed(0)} mV · τ ${(params.time_constant_s * 1000).toFixed(0)} ms`);
    await sleep(550);
    pipe("deploy", "done"); pipe("gate", "active");
    const res = await post("/api/deploy", { version, params, suite: currentSuite, notes: "custom build from dashboard" });
    await sleep(500);
    showOutcome(res, `Custom build ${version}`);
    await refreshPanels(); refreshTrend();
    $("#results-section").scrollIntoView({ behavior: "smooth" });
  } catch (err) {
    verdict("bad", "!", "Deploy failed", err.message);
    toast(err.message, "bad");
  } finally {
    setBusy(false);
  }
}


/* ── Quality analytics: Cpk + SPC trend ──────────────────────────────── */
async function runCpk() {
  if (busy) return;
  setBusy(true);
  try {
    await ensureBaseline();
    toast("Running the 30-unit repeatability study");
    const r = await post("/api/repeatability", { repetitions: 30, suite: currentSuite });
    $("#cpk-summary").innerHTML =
      `Worst-case Cpk <b>${r.worst_cpk?.toFixed(2) ?? "—"}</b> · ` +
      `<span class="verdict-${r.overall_verdict}">${r.overall_verdict.replace("_"," ").toLowerCase()}</span> · ` +
      `${r.repetitions} units · firmware ${r.firmware_version}`;
    $("#cpk-table tbody").innerHTML = [...r.rows]
      .sort((a, b) => (a.cpk ?? 99) - (b.cpk ?? 99))
      .map((row) => `<tr><td>${row.case_id}<br><span class="muted">${row.metric}</span></td>
        <td>${row.mean.toFixed(4)}</td><td>${row.sigma.toFixed(4)}</td>
        <td><b>${row.cpk?.toFixed(2) ?? "∞"}</b></td>
        <td class="verdict-${row.verdict}">${row.verdict.replace("_"," ").toLowerCase()}</td></tr>`).join("");
    toast(`Cpk study complete — worst case ${r.worst_cpk?.toFixed(2)}`, "good");
  } catch (err) {
    toast(err.message, "bad");
  } finally {
    setBusy(false);
  }
}

async function refreshTrend() {
  try {
    const t = await api(`/api/trends?suite=${currentSuite}&metric=steady_state`);
    const canvas = $("#trend-chart");
    if (!t.points.length) return;
    const dpr = window.devicePixelRatio || 1;
    const w = canvas.clientWidth || 520, h = 230;
    canvas.width = w * dpr; canvas.height = h * dpr;
    const ctx = canvas.getContext("2d");
    ctx.scale(dpr, dpr);
    const vals = t.points.map((p) => p.value);
    const base = t.baseline_value ?? vals[0];
    const lo = Math.min(...vals, base * 0.97), hi = Math.max(...vals, base * 1.03);
    const span = (hi - lo) || 1, pad = 34;
    const X = (i) => pad + (t.points.length === 1 ? (w - pad * 2) / 2
      : (i / (t.points.length - 1)) * (w - pad * 2));
    const Y = (v) => h - 30 - ((v - lo) / span) * (h - 55);
    // ±3% baseline band
    ctx.fillStyle = "rgba(87,176,127,.10)";
    ctx.fillRect(pad, Y(base * 1.03), w - pad * 2, Y(base * 0.97) - Y(base * 1.03));
    ctx.strokeStyle = "rgba(87,176,127,.55)"; ctx.setLineDash([5, 5]);
    ctx.beginPath(); ctx.moveTo(pad, Y(base)); ctx.lineTo(w - pad, Y(base)); ctx.stroke();
    ctx.setLineDash([]);
    ctx.fillStyle = "rgba(163,171,179,.9)"; ctx.font = "10px ui-monospace, monospace";
    ctx.fillText(`baseline ${base.toFixed(3)} V (±3% band)`, pad + 4, Y(base * 1.03) - 5);
    // line + points
    ctx.beginPath();
    t.points.forEach((p, i) => (i ? ctx.lineTo(X(i), Y(p.value)) : ctx.moveTo(X(i), Y(p.value))));
    ctx.strokeStyle = "#3fb8cc"; ctx.lineWidth = 2; ctx.stroke();
    t.points.forEach((p, i) => {
      const bad = Math.abs(p.value - base) / base > 0.03;
      ctx.beginPath(); ctx.arc(X(i), Y(p.value), 5.5, 0, Math.PI * 2);
      ctx.fillStyle = bad ? "#d96f63" : "#57b07f";
      ctx.fill();
      ctx.fillStyle = "rgba(231,234,236,.85)";
      ctx.fillText(p.firmware_version, X(i) - 16, h - 12);
      ctx.fillText(p.value.toFixed(2), X(i) - 12, Y(p.value) - 11);
    });
    const spikes = t.points.filter((p) => Math.abs(p.value - base) / base > 0.03);
    $("#trend-caption").textContent = spikes.length
      ? `${spikes.map((p) => p.firmware_version).join(", ")} outside the ±3% baseline band.`
      : "All runs inside the ±3% baseline band.";
  } catch { /* trend is best-effort */ }
}

/* ── Wiring ──────────────────────────────────────────────────────────── */
function bindSliders() {
  const fmt = {
    "s-gain": (v) => ["o-gain", v.toFixed(3)],
    "s-offset": (v) => ["o-offset", `${(v * 1000).toFixed(0)} mV`],
    "s-tau": (v) => ["o-tau", `${(v * 1000).toFixed(0)} ms`],
    "s-noise": (v) => ["o-noise", `${(v * 1000).toFixed(1)} mV`],
  };
  Object.entries(fmt).forEach(([id, f]) => {
    const input = document.getElementById(id);
    const update = () => {
      const [out, text] = f(parseFloat(input.value));
      document.getElementById(out).textContent = text;
    };
    input.addEventListener("input", update);
    update();
  });
}

function countUp() {
  $$("[data-count]").forEach((el) => {
    const target = parseInt(el.dataset.count, 10);
    const t0 = performance.now();
    const tick = (t) => {
      const p = Math.min(1, (t - t0) / 1100);
      el.textContent = Math.round(target * (1 - Math.pow(1 - p, 3)));
      if (p < 1) requestAnimationFrame(tick);
    };
    requestAnimationFrame(tick);
  });
}

async function init() {
  bindSliders();
  countUp();
  $("#btn-demo").addEventListener("click", runDemo);
  $("#btn-bad").addEventListener("click", () => deployPreset("v1.1.0"));
  $$("[data-preset]").forEach((b) =>
    b.addEventListener("click", () => deployPreset(b.dataset.preset)));
  $("#btn-custom").addEventListener("click", deployCustom);
  $("#btn-cpk").addEventListener("click", runCpk);
  $$(".suite-btn").forEach((b) => b.addEventListener("click", () => {
    if (busy) return;
    currentSuite = b.dataset.suite;
    $$(".suite-btn").forEach((x) => x.classList.toggle("selected", x === b));
    pipe("reset");
    verdict("idle", "–", `Suite selected: ${b.textContent.trim()}`,
      "Deploy a preset or custom build. The baseline is established automatically if needed.");
    refreshTrend();
  }));
  $("#btn-reset").addEventListener("click", async () => {
    if (busy) return;
    await post("/api/reset").catch(() => {});
    pipe("reset");
    verdict("idle", "–", "Station reset", "Run the demo or deploy a build to begin.");
    $("#cases").innerHTML = "";
    renderState(await api("/api/state").catch(() => null));
    refreshPanels();
    toast("Station reset");
  });
  window.addEventListener("resize", () => {
    if (lastRun?.cases?.[0]) {
      const sel = $(".case.selected");
      const idx = sel ? $$(".case").indexOf(sel) : 0;
      const c = lastRun.cases[idx] || lastRun.cases[0];
      drawWave($("#hero-wave"), c.samples_preview, SEV_COLOR[c.severity]);
    }
  });

  try {
    const health = await api("/api/health");
    $("#pill-api").innerHTML = `<i class="dot dot-live"></i>API live`;
    renderState(health);
    refreshPanels(); refreshTrend();
    if (health.baseline_version) pipe("baseline", "done");
  } catch {
    $("#pill-api").innerHTML = `<i class="dot dot-dead"></i>API offline`;
    verdict("bad", "!", "Backend unreachable",
      "Start it with: hil-runner serve --port 8000  (or check the Vercel deployment).");
  }
  // Shareable autoplay link: /?demo=1 runs the full story on load
  if (new URLSearchParams(location.search).has("demo")) {
    setTimeout(runDemo, 600);
    return;
  }
  // Idle waveform so the console never looks dead
  const idle = Array.from({ length: 120 }, (_, i) =>
    2 * (1 - Math.exp(-i / 22)) + Math.sin(i / 5) * 0.012);
  drawWave($("#hero-wave"), idle, "#3fb8cc", "Idle step-response preview. Deploy a build for a live capture.");
}

document.addEventListener("DOMContentLoaded", init);
