"use strict";

/* Mojidori web UI. Plain JavaScript, no build step.
   All state that matters lives on the server (settings, queue, the running
   job), so a reload or a second tab always shows the truth. */

const $ = (sel, root = document) => root.querySelector(sel);

function h(tag, attrs, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value === false || value == null) continue;
    if (key === "class") node.className = value;
    else if (key === "text") node.textContent = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (key === "dataset") Object.assign(node.dataset, value);
    else node.setAttribute(key, value === true ? "" : value);
  }
  for (const child of children.flat()) {
    if (child == null || child === false) continue;
    node.append(child.nodeType ? child : document.createTextNode(String(child)));
  }
  return node;
}

function icon(name, cls) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
  use.setAttribute("href", "#i-" + name);
  svg.setAttribute("aria-hidden", "true");
  if (cls) svg.setAttribute("class", cls);
  svg.append(use);
  return svg;
}

async function api(path, options = {}) {
  const init = { method: options.method || "GET" };
  if (options.body !== undefined) {
    init.headers = { "Content-Type": "application/json" };
    init.body = JSON.stringify(options.body);
  }
  let response;
  try {
    response = await fetch(path, init);
  } catch (e) {
    throw new Error("Mojidori is not running. Start it again, then reload this page.");
  }
  let data = null;
  try { data = await response.json(); } catch (e) { /* empty body */ }
  if (!response.ok) {
    const error = new Error((data && (data.error || data.message)) || `Request failed (${response.status})`);
    error.data = data;
    throw error;
  }
  return data;
}

const state = {
  system: null,
  settings: null,
  queue: [],
  transcripts: [],
  job: null,
  jobId: null,
  logNext: 0,
  knownQueue: null,
  doneCount: 0,
  wasRunning: false,
  starting: false,
  reader: null,
  dismissed: localStorage.getItem("mojidori.dismissedJob"),
};

const STAGES = {
  audio: "Preparing the audio",
  download: "Downloading the speech model (first time only)",
  loading: "Loading the speech model",
  transcribing: "Transcribing",
  saving: "Saving",
};

const QUALITY_HINT = {
  fast: "quick draft",
  balanced: "recommended",
  best: "most accurate, slowest",
};

// ── formatting ──────────────────────────────────────────────────────────

function fmtClock(seconds) {
  if (seconds == null) return "";
  const s = Math.round(seconds);
  const hh = Math.floor(s / 3600), mm = Math.floor((s % 3600) / 60), ss = s % 60;
  const pad = n => String(n).padStart(2, "0");
  return hh ? `${hh}:${pad(mm)}:${pad(ss)}` : `${mm}:${pad(ss)}`;
}

function fmtSize(bytes) {
  const mb = bytes / 1024 / 1024;
  if (mb >= 1024) return (mb / 1024).toFixed(1) + " GB";
  return (mb >= 10 ? mb.toFixed(0) : mb.toFixed(1)) + " MB";
}

function fmtEta(seconds) {
  if (seconds == null) return "";
  if (seconds < 50) return "less than a minute left";
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `about ${minutes} min left`;
  return `about ${Math.floor(minutes / 60)} h ${minutes % 60} min left`;
}

function fmtDate(epochSeconds) {
  const date = new Date(epochSeconds * 1000);
  const sameYear = date.getFullYear() === new Date().getFullYear();
  return date.toLocaleString(undefined, {
    month: "short", day: "numeric", year: sameYear ? undefined : "numeric",
    hour: "numeric", minute: "2-digit",
  });
}

// Transcript headers name the engine as "fast small" or "groq/whisper-large-v3".
function engineLabel(engine) {
  if (!engine) return "";
  const [id, model] = engine.split(/[ /]/, 2);
  const p = state.system.providers[id];
  if (!p || !model) return engine;
  return p.needs_key ? `${p.label} · ${model}` : `${model} model`;
}

function plural(n, word) { return `${n} ${word}${n === 1 ? "" : "s"}`; }

// Transcript headers store the length as "12.3 min".
function fmtLength(text) {
  const minutes = parseFloat(text);
  if (!text || Number.isNaN(minutes)) return text || "";
  if (minutes < 1) return `${Math.max(1, Math.round(minutes * 60))} sec`;
  if (minutes < 60) return `${Math.round(minutes)} min`;
  return `${Math.floor(minutes / 60)} h ${Math.round(minutes % 60)} min`;
}

// ── toasts ──────────────────────────────────────────────────────────────

function toast(message, kind) {
  const box = $("#toasts");
  // A modal dialog sits above the page, so show the toast inside it.
  (document.querySelector("dialog[open]") || document.body).append(box);
  const node = h("div", { class: "toast" + (kind === "err" ? " err" : ""), text: message });
  box.append(node);
  setTimeout(() => node.remove(), kind === "err" ? 6000 : 2600);
}

// ── settings ────────────────────────────────────────────────────────────

let pendingSettings = {};
let saveTimer = null;

function applyTheme(theme) {
  const value = ["system", "light", "dark", "black"].includes(theme) ? theme : "system";
  document.documentElement.dataset.theme = value;
}

function setSettings(changes) {
  Object.assign(state.settings, changes);
  if ("provider" in changes && !("model" in changes)) state.settings.model = "auto";
  Object.assign(pendingSettings, changes);
  clearTimeout(saveTimer);
  saveTimer = setTimeout(flushSettings, 250);
  renderSettings();
  renderQueue();
  renderFooter();
  renderGpu();
  if ("theme" in changes) applyTheme(state.settings.theme);
}

async function flushSettings() {
  clearTimeout(saveTimer);
  const changes = pendingSettings;
  pendingSettings = {};
  if (!Object.keys(changes).length) return;
  try {
    const saved = await api("/api/settings", { method: "POST", body: changes });
    if (!Object.keys(pendingSettings).length) state.settings = saved;
  } catch (e) {
    toast(e.message, "err");
  }
}

function provider() { return state.system.providers[state.settings.provider]; }

function currentModel() {
  const p = provider();
  if (state.settings.model !== "auto" && p.models.includes(state.settings.model)) return state.settings.model;
  return p.recommended[state.settings.quality];
}

async function migrateLegacySettings() {
  // Versions before the server-side settings file kept them in localStorage.
  let old = null;
  try { old = JSON.parse(localStorage.getItem("mojidori")); } catch (e) { /* ignore */ }
  if (!old) return;
  localStorage.removeItem("mojidori");
  const changes = {};
  for (const key of ["provider", "model", "language", "timestamps", "segments", "normalize", "highpass", "watch"]) {
    if (key in old) changes[key] = old[key];
  }
  if (old.promptPick) changes.prompt = old.promptPick;
  if (old.targetAuto === false && old.targetDb) changes.target_dbfs = parseFloat(old.targetDb);
  try {
    state.settings = await api("/api/settings", { method: "POST", body: changes });
  } catch (e) { /* keep defaults */ }
}

function renderSettings() {
  const s = state.settings, sys = state.system;
  applyTheme(s.theme);

  for (const button of $("#theme").children) {
    button.setAttribute("aria-checked", String(button.dataset.theme === (s.theme || "system")));
  }

  // Engines
  const engines = $("#engines");
  engines.replaceChildren(...Object.entries(sys.providers)
    .filter(([, p]) => p.available)
    .map(([id, p]) => h("button", {
      class: "choice", type: "button", role: "radio",
      "aria-checked": String(id === s.provider),
      onclick: () => setSettings({ provider: id }),
    },
      h("span", { class: "dot" }),
      h("span", {},
        h("b", { text: p.label + (p.gpu ? " · GPU" : "") }),
        h("span", { class: "blurb", text: p.blurb })))));

  // API key
  const p = provider();
  $("#keyBox").hidden = !p.needs_key;
  if (p.needs_key) {
    const stateLine = $("#keyState");
    stateLine.replaceChildren(
      p.key_configured ? "A key is saved on this computer. Paste a new one to replace it. "
        : "This engine needs an API key. ",
      h("a", { href: p.key_url, target: "_blank", rel: "noopener", text: "Get a key" }));
  }

  // Model
  const model = $("#model");
  model.replaceChildren(
    h("option", { value: "auto", text: `Automatic — ${p.recommended[s.quality]}` }),
    ...p.models.map(m => h("option", {
      value: m,
      text: m + (p.model_sizes[m] && !p.needs_key ? ` (${p.model_sizes[m]})` : ""),
    })));
  model.value = p.models.includes(s.model) ? s.model : "auto";
  $("#modelHint").textContent = model.value === "auto"
    ? "Follows the Fast / Balanced / Best choice and what this computer can handle."
    : "Fixed model. Pick Automatic to follow the Fast / Balanced / Best choice again.";

  // Toggles
  for (const id of ["timestamps", "segments", "normalize", "highpass", "watch", "auto", "auto_gpu_wait", "auto_hours"]) {
    $("#" + id).checked = !!s[id];
  }
  for (const id of ["auto_in", "auto_out", "auto_from", "auto_to"]) {
    if (document.activeElement !== $("#" + id)) $("#" + id).value = s[id];
  }
  $("#autoHoursRow").hidden = !s.auto_hours;
  $("#autoGroup").hidden = !sys.can_open_folders;
  $("#audioOpts").classList.toggle("off", !s.normalize);
  const auto = s.target_dbfs == null;
  $("#targetAuto").checked = auto;
  $("#targetRow").hidden = auto;
  if (!auto) {
    $("#targetDb").value = s.target_dbfs;
    $("#targetVal").textContent = `${s.target_dbfs} dBFS`;
  }

  // Main-page controls
  $("#language").value = s.language;
  for (const button of $("#quality").children) {
    const on = s.model === "auto" && button.dataset.quality === s.quality;
    button.setAttribute("aria-checked", String(on));
    button.title = `${QUALITY_HINT[button.dataset.quality]} · ${p.recommended[button.dataset.quality]}`;
  }
  if ($("#promptPick").options.length) $("#promptPick").value = s.prompt;
}

function renderFooter() {
  const p = provider();
  $("#footEngine").textContent = p.needs_key
    ? `${p.label} · ${currentModel()}`
    : `Runs on this computer · ${currentModel()} model${p.gpu ? " · GPU" : ""}`;
}

// ── graphics card ───────────────────────────────────────────────────────

const gpuBusy = g => g.state === "downloading" || g.state === "unpacking";
const gpuName = g => g.name || "NVIDIA graphics card";
const mb = bytes => Math.round(bytes / 1e6);

function gpuProgress(g) {
  if (g.state === "unpacking") return "Unpacking…";
  return g.total ? `Downloading · ${mb(g.done)} of ${mb(g.total)} MB` : "Starting the download…";
}

function renderGpu() {
  const g = state.system.gpu, busy = gpuBusy(g), failed = g.state === "error";
  const offer = g.present && g.can_install && !g.ready && !g.problem
    && state.system.providers.fast.available;

  // The card on the main page: an offer, then the progress of the download.
  $("#gpuCard").hidden = !(offer && (busy || failed || state.settings.gpu_hint));
  $("#gpuTitle").textContent = busy ? "Setting up the graphics card"
    : failed ? "The graphics card set-up did not finish"
    : "Transcribe faster with your graphics card";
  $("#gpuText").textContent = busy ? `${gpuProgress(g)}. You can keep using Mojidori meanwhile.`
    : failed ? g.message
    : `This computer has an ${gpuName(g)}. Mojidori can use it to transcribe many times faster `
      + `than the processor. It needs a one-time download of ${g.download_mb} MB.`;
  const wrap = $("#gpuBarWrap");
  wrap.hidden = !busy;
  wrap.classList.toggle("indeterminate", busy && (g.state === "unpacking" || !g.total));
  if (busy && g.total) $("#gpuBar").style.width = Math.round(g.done / g.total * 100) + "%";
  $("#gpuGo").hidden = busy;
  $("#gpuGo").textContent = failed ? "Try again" : "Set it up";
  $("#gpuLater").textContent = busy ? "Cancel" : "Not now";

  // The section in Settings: always says what is being used and why.
  $("#gpuGroup").hidden = !(g.can_install || g.present);
  const memory = g.vram_mb ? ` (${Math.round(g.vram_mb / 1024)} GB)` : "";
  let line, hint;
  if (g.off) {
    line = "Turned off";
    hint = "MOJIDORI_GPU is set to off, so Mojidori transcribes on the processor.";
  } else if (!g.present) {
    line = "No NVIDIA graphics card found";
    hint = "Mojidori transcribes on the processor. That works everywhere; it is just slower.";
  } else if (g.problem) {
    line = `${gpuName(g)}${memory} · not working`;
    hint = `${g.problem} Mojidori is transcribing on the processor meanwhile.`;
  } else if (g.ready) {
    line = `${gpuName(g)}${memory} · in use`;
    hint = "The built-in engine transcribes on the graphics card.";
  } else if (busy) {
    line = `${gpuName(g)}${memory} · setting up`;
    hint = gpuProgress(g);
  } else if (!g.can_install) {
    line = `${gpuName(g)}${memory} · not in use`;
    hint = "Mojidori has no graphics card download for this kind of computer.";
  } else {
    line = `${gpuName(g)}${memory} · not set up`;
    hint = failed ? g.message
      : `Transcribing on the processor for now. Setting up downloads ${g.download_mb} MB once.`;
  }
  $("#gpuState").textContent = line;
  $("#gpuStateHint").textContent = hint;
  const canSetUp = offer || busy || !!g.problem;
  $("#gpuSetup").hidden = !canSetUp;
  $("#gpuSetup").textContent = busy ? "Cancel" : (failed || g.problem) ? "Try again" : "Set up";
  $("#gpuRemove").hidden = !g.installed || busy;
  $("#gpuButtons").hidden = !canSetUp && $("#gpuRemove").hidden;
}

let gpuTimer = null;

async function pollGpu() {
  clearTimeout(gpuTimer);
  const before = state.system.gpu;
  try { state.system.gpu = await api("/api/gpu"); } catch (e) { /* keep the last answer */ }
  const g = state.system.gpu;
  if (gpuBusy(g)) {
    renderGpu();
    gpuTimer = setTimeout(pollGpu, 700);
    return;
  }
  if (g.ready && !before.ready) toast("Graphics card ready. Transcriptions now run on it.");
  await refreshSystem();  // the recommended speech models change with the hardware
}

async function gpuAction(action) {
  let ok = true;
  try {
    state.system.gpu = await api("/api/gpu/" + action, { method: "POST" });
  } catch (e) {
    ok = false;
    toast(e.message, "err");
  }
  renderGpu();
  pollGpu();
  return ok;
}

function gpuButton() {
  const g = state.system.gpu;
  gpuAction(gpuBusy(g) ? "cancel" : g.problem ? "retry" : "install");
}

function gpuLater() {
  if (gpuBusy(state.system.gpu)) return gpuAction("cancel");
  setSettings({ gpu_hint: false });
}

async function removeGpu() {
  if (!confirm("Remove the graphics card download? Mojidori will transcribe on the processor "
    + "until you set it up again.")) return;
  if (await gpuAction("remove")) toast("Removed. Mojidori now transcribes on the processor.");
}

function renderNotice() {
  const sys = state.system, notice = $("#notice");
  const anyEngine = Object.values(sys.providers).some(p => p.available);
  let message = "";
  if (!anyEngine) {
    message = "No transcription engine is installed. Run: pip install -r requirements.txt";
  } else if (!sys.ffmpeg) {
    message = "FFmpeg is missing, so only WAV files can be read. Run: pip install imageio-ffmpeg";
  }
  notice.hidden = !message;
  notice.textContent = message;
}

// ── queue ───────────────────────────────────────────────────────────────

async function refreshQueue() {
  if (!state.system) return;  // still starting; boot() refreshes when ready
  let files;
  try { files = await api("/api/queue"); } catch (e) { return; }
  state.queue = files;
  renderQueue();

  // Auto-start: only for files that appeared since the last look, never on
  // the first paint, and never while something is running.
  const names = new Set(files.map(f => f.name));
  if (state.knownQueue && state.settings.watch && !isRunning() && !state.starting) {
    const fresh = [...names].filter(n => !state.knownQueue.has(n));
    if (fresh.length) startTranscription();
  }
  state.knownQueue = names;
}

function isRunning() { return !!(state.job && state.job.running); }

function renderQueue() {
  const files = state.queue, running = isRunning();
  $("#queueCard").hidden = !files.length || running;
  const compact = files.length > 0 || running;
  $("#dropCard").classList.toggle("compact", compact);
  $(".drop-title").textContent = compact ? "Add more files" : "Drop audio or video here";
  if (!files.length) return;

  $("#queueList").replaceChildren(...files.map(f => h("li", {},
    icon("file", "row-icon"),
    h("div", { class: "row-main" },
      h("div", { class: "row-title", title: f.name },
        f.name,
        f.done && h("span", { class: "tag warn", text: "transcribed before" })),
      h("div", { class: "row-sub", text: [fmtDate(f.recorded), fmtClock(f.duration_sec), fmtSize(f.size)].filter(Boolean).join(" · ") })),
    h("div", { class: "row-actions" },
      h("button", {
        class: "btn icon small", type: "button", title: "Remove", "aria-label": `Remove ${f.name}`,
        onclick: () => removeQueued(f.name),
      }, icon("x"))))));

  $("#clearQueue").hidden = files.length < 2;
  $("#goBtn").textContent = files.length === 1 ? "Transcribe" : `Transcribe ${files.length} files`;
  $("#goBtn").disabled = state.starting;
  $("#runNote").textContent = runNote(files);
}

function runNote(files) {
  const p = provider(), model = currentModel();
  const seconds = files.reduce((sum, f) => sum + (f.duration_sec || 0), 0);
  const parts = [];
  if (seconds >= 60) parts.push(`${fmtClock(seconds)} of audio.`);
  if (p.needs_key) {
    if (state.settings.provider === "openai") {
      const cost = seconds / 60 * state.system.openai_usd_per_min;
      parts.push(`Sent to OpenAI${seconds ? `, about $${Math.max(cost, 0.01).toFixed(2)}` : ""}.`);
    } else {
      parts.push(`Sent to ${p.label}, free.`);
    }
    if (!p.key_configured) parts.push("Needs an API key first.");
  } else {
    parts.push("Stays on this computer, free.");
    if (!p.cached.includes(model)) {
      parts.push(`The first run downloads the ${model} speech model (${p.model_sizes[model] || "one time"}).`);
    }
  }
  if (state.settings.model !== "auto") parts.push(`Using the ${model} model set in Settings.`);
  return parts.join(" ");
}

async function removeQueued(name) {
  try {
    await api("/api/queue/" + encodeURIComponent(name), { method: "DELETE" });
  } catch (e) { toast(e.message, "err"); }
  refreshQueue();
}

async function clearQueue() {
  if (!confirm(`Remove all ${state.queue.length} files from the list? Your original files are not touched.`)) return;
  try {
    await api("/api/queue/clear", { method: "POST" });
  } catch (e) { toast(e.message, "err"); }
  refreshQueue();
}

// ── upload ──────────────────────────────────────────────────────────────

function uploadFiles(fileList) {
  const files = [...fileList];
  if (!files.length) return;
  const form = new FormData();
  for (const f of files) form.append("files", f);

  const status = $("#uploadStatus"), bar = $("#uploadBar");
  status.hidden = false;
  bar.style.width = "0%";
  $("#uploadText").textContent = `Adding ${plural(files.length, "file")}…`;

  const xhr = new XMLHttpRequest();
  xhr.open("POST", "/api/upload");
  xhr.upload.onprogress = e => {
    if (e.lengthComputable) bar.style.width = Math.round(e.loaded / e.total * 100) + "%";
  };
  const finish = () => { status.hidden = true; $("#fileInput").value = ""; refreshQueue(); };
  xhr.onload = () => {
    let data = {};
    try { data = JSON.parse(xhr.responseText); } catch (e) { /* not JSON */ }
    if (xhr.status >= 400) {
      toast(data.error || "Could not add the files.", "err");
    } else if (data.rejected && data.rejected.length) {
      const names = data.rejected.map(r => r.name).join(", ");
      toast(`Skipped ${names}: ${data.rejected[0].reason}.`, "err");
    }
    finish();
  };
  xhr.onerror = () => { toast("Could not add the files. Is Mojidori still running?", "err"); finish(); };
  xhr.send(form);
}

function setupDrop() {
  const zone = $("#dropZone"), input = $("#fileInput"), overlay = $("#dragOverlay");
  zone.addEventListener("click", () => input.click());
  input.addEventListener("change", () => uploadFiles(input.files));

  const hasFiles = e => e.dataTransfer && [...e.dataTransfer.types].includes("Files");
  let depth = 0;
  window.addEventListener("dragenter", e => {
    if (!hasFiles(e)) return;
    e.preventDefault();
    depth++;
    overlay.hidden = false;
  });
  window.addEventListener("dragover", e => { if (hasFiles(e)) e.preventDefault(); });
  window.addEventListener("dragleave", e => {
    if (!hasFiles(e)) return;
    depth = Math.max(0, depth - 1);
    if (!depth) overlay.hidden = true;
  });
  window.addEventListener("drop", e => {
    if (!hasFiles(e)) return;
    e.preventDefault();
    depth = 0;
    overlay.hidden = true;
    uploadFiles(e.dataTransfer.files);
  });
}

// ── the job ─────────────────────────────────────────────────────────────

async function startTranscription() {
  if (state.starting || isRunning()) return;
  state.starting = true;
  renderQueue();
  try {
    await flushSettings();
    await api("/api/transcribe", { method: "POST", body: { settings: state.settings } });
    await pollStatus();
  } catch (e) {
    toast(e.message, "err");
    if (e.data && e.data.need_key) openSettings(true);
  } finally {
    state.starting = false;
    renderQueue();
  }
}

async function stopTranscription() {
  $("#stopBtn").disabled = true;
  try { await api("/api/cancel", { method: "POST" }); } catch (e) { toast(e.message, "err"); }
  pollStatus();
}

let pollTimer = null;
let polling = false;
let pollAgain = false;

async function pollStatus() {
  if (polling) { pollAgain = true; return; }
  polling = true;
  clearTimeout(pollTimer);
  let snap = null;
  try {
    snap = await api("/api/status?since=" + state.logNext);
    if (snap.id !== state.jobId) {
      // A different job than the one we were following: start its log over.
      state.jobId = snap.id;
      $("#console").replaceChildren();
      if (state.logNext !== 0) {
        state.logNext = 0;
        snap = await api("/api/status?since=0");
      }
    }
    applyStatus(snap);
  } catch (e) { /* server briefly unreachable: keep trying */ }
  polling = false;
  const soon = pollAgain;
  pollAgain = false;
  pollTimer = setTimeout(pollStatus, soon ? 0 : (snap && snap.running ? 700 : 3000));
}

function renderAuto(auto) {
  if (!state.settings) return;
  if (state.settings.auto && !auto.on && !("auto" in pendingSettings)) {
    // Stop was pressed on an automatic job, which switches it off.
    state.settings.auto = $("#auto").checked = false;
    toast("Auto transcribe is now off. Switch it back on in Settings.");
  }
  const lines = [auto.message + (auto.waiting ? ` ${plural(auto.waiting, "recording")} queued.` : "")];
  for (const [name, error] of Object.entries(auto.failed)) lines.push(`${name} failed: ${error}`);
  const text = auto.on ? lines.join("\n") : "";
  if ($("#autoStatus").textContent !== text) $("#autoStatus").textContent = text;
}

function applyStatus(snap) {
  state.job = snap;
  renderAuto(snap.auto);
  appendLog(snap.log || []);
  state.logNext = snap.log_next;

  const done = snap.files.filter(f => f.status === "done").length;
  if (done !== state.doneCount) {
    state.doneCount = done;
    refreshLibrary();
  }
  if (state.wasRunning && !snap.running) {
    refreshQueue();
    refreshLibrary();
    refreshSystem();  // also picks up a graphics card that gave up mid-job
  }
  if (state.wasRunning !== snap.running) renderQueue();
  state.wasRunning = snap.running;
  renderJob();
}

function renderJob() {
  const job = state.job;
  const finished = job && !job.running && job.finished_at && job.id !== state.dismissed;
  const running = isRunning();
  $("#jobCard").hidden = !(running || finished);
  $("#jobRunning").hidden = !running;
  $("#jobDone").hidden = !finished;

  if (running) {
    const file = job.files[job.current] || job.files[0];
    $("#jobTitle").textContent = job.total > 1
      ? `Transcribing · file ${Math.min((job.current ?? 0) + 1, job.total)} of ${job.total}` : "Transcribing";
    $("#jobFile").textContent = file ? file.name : "";

    const wrap = $("#jobBarWrap"), bar = $("#jobBar");
    const value = job.stage === "download" ? job.progress : job.overall;
    const unknown = job.progress == null || job.cancelling;
    wrap.classList.toggle("indeterminate", unknown);
    const percent = Math.round((value || 0) * 100);
    if (!unknown) bar.style.width = percent + "%";
    if (unknown) wrap.removeAttribute("aria-valuenow"); else wrap.setAttribute("aria-valuenow", percent);

    const label = job.cancelling ? "Stopping" : (STAGES[job.stage] || "Working");
    $("#jobStage").textContent = label + (job.detail && !job.cancelling ? ` · ${job.detail}` : "…");
    const waiting = job.files.some(f => f.status === "queued");
    const eta = job.cancelling ? "" : fmtEta(job.eta_sec);
    const etaText = eta ? (waiting ? `${eta} for this file` : eta) : "";
    $("#jobPercent").textContent = unknown ? "" : percent + "%";
    $("#jobEta").textContent = etaText ? ((unknown ? "" : "· ") + etaText) : "";

    const live = $("#liveText");
    const words = (job.live || "").trim();
    live.hidden = !words;
    if (words && live.textContent !== words) {
      const follow = live.scrollHeight - live.scrollTop - live.clientHeight < 48;
      live.textContent = words;
      if (follow) live.scrollTop = live.scrollHeight;
    }
    $("#stopBtn").disabled = job.cancelling;
    $("#stopBtn").textContent = job.cancelling ? "Stopping…" : "Stop";
    document.title = (unknown ? "Working…" : `${percent}%`) + " · Mojidori";
  } else if (finished) {
    renderJobDone(job);
    document.title = document.hidden ? "Done · Mojidori" : "Mojidori";
  } else {
    document.title = "Mojidori";
  }
}

function renderJobDone(job) {
  const done = job.files.filter(f => f.status === "done");
  const failed = job.files.filter(f => f.status === "failed");
  const skipped = job.files.filter(f => f.status === "cancelled");
  const title = $("#doneTitle");
  title.className = failed.length ? "err" : (done.length ? "ok" : "");
  if (!failed.length && !skipped.length) {
    title.textContent = done.length === 1 ? "Transcript ready" : `${done.length} transcripts ready`;
  } else if (failed.length && !done.length && !skipped.length) {
    title.textContent = failed.length === 1 ? "That didn't work" : `${failed.length} files failed`;
  } else {
    title.textContent = [skipped.length && "Stopped",
      done.length && `${plural(done.length, "transcript")} ready`,
      failed.length && `${failed.length} failed`].filter(Boolean).join(" · ");
  }

  $("#doneList").replaceChildren(...job.files.map(f => {
    let mark, sub;
    if (f.status === "done") {
      mark = icon("check", "row-icon status-ok");
      sub = [f.duration_min != null && `${fmtLength(f.duration_min + " min")} of audio`,
        f.uncertain ? `${plural(f.uncertain, "passage")} worth a re-listen` : null].filter(Boolean).join(" · ");
    } else if (f.status === "failed") {
      mark = icon("alert", "row-icon status-err");
      sub = f.error || "Something went wrong.";
    } else {
      mark = icon("x", "row-icon status-muted");
      sub = "Not transcribed. It is still in the list above.";
    }
    return h("li", {},
      mark,
      h("div", { class: "row-main" },
        h("div", { class: "row-title", text: f.name, title: f.name }),
        h("div", { class: "row-sub wrap" + (f.status === "failed" ? " status-err" : ""), text: sub })),
      f.status === "done" && f.transcript && h("div", { class: "row-actions" },
        h("button", { class: "btn small" + (done.length === 1 ? " primary" : ""), type: "button",
          text: "Open", onclick: () => openReader(f.transcript) })));
  }));
  if (failed.length) $("#logBox").open = true;
}

function dismissJob() {
  state.dismissed = state.job.id;
  localStorage.setItem("mojidori.dismissedJob", state.dismissed);
  renderJob();
}

function lineClass(line) {
  if (line.includes("[ERR]")) return "t-err";
  if (line.includes("[WARN]")) return "t-warn";
  if (line.includes("[STEP")) return "t-step";
  if (line.includes("[OK]")) return "t-ok";
  if (line.includes("[AUDIO]")) return "t-audio";
  if (line.includes("[API]")) return "t-api";
  return "";
}

function appendLog(lines) {
  if (!lines.length) return;
  const box = $("#console");
  const pinned = box.scrollHeight - box.scrollTop - box.clientHeight < 40;
  box.append(...lines.map(line => h("div", { class: lineClass(line), text: line })));
  if (pinned) box.scrollTop = box.scrollHeight;
}

// ── library ─────────────────────────────────────────────────────────────

async function refreshLibrary() {
  try { state.transcripts = await api("/api/transcripts"); } catch (e) { return; }
  renderLibrary();
  renderQueue();
}

function transcriptSummary(t) {
  return [fmtDate(t.recorded || t.modified), fmtLength(t.duration), t.words && `${t.words.replace("~", "")} words`, t.language]
    .filter(Boolean).join(" · ");
}

function renderLibrary() {
  const all = state.transcripts;
  const query = $("#search").value.trim().toLowerCase();
  const shown = query ? all.filter(t => t.name.toLowerCase().includes(query)) : all;

  $("#search").hidden = all.length < 6;
  $("#openTranscripts").hidden = !all.length || !state.system.can_open_folders;
  const empty = $("#libraryEmpty");
  empty.hidden = shown.length > 0;
  empty.textContent = all.length ? "Nothing matches that search." : "Finished transcripts show up here.";

  $("#library").replaceChildren(...shown.map(t => h("li", { class: "clickable", dataset: { name: t.name } },
    icon("doc", "row-icon"),
    h("button", { class: "row-open", type: "button", "aria-label": `Open ${t.name}` },
      h("div", { class: "row-title", title: t.name },
        t.name,
        t.verify && h("span", { class: "tag warn", text: `${t.verify} to check` })),
      h("div", { class: "row-sub", text: transcriptSummary(t) })),
    h("div", { class: "row-actions" },
      h("button", { class: "btn small", type: "button", dataset: { copy: t.name, file: t.file },
        title: "Copy the transcript" }, icon("copy"), "Copy")))));
}

// ── clipboard ───────────────────────────────────────────────────────────

function packUrl(name, file) {
  const q = new URLSearchParams({ folder: name, file, prompt: state.settings.prompt || "none" });
  return "/api/pack?" + q;
}

async function fetchText(url) {
  const r = await fetch(url);
  if (!r.ok) throw new Error("Could not load the transcript.");
  return r.text();
}

async function copyText(textOrPromise) {
  // Safari only allows clipboard writes started synchronously from the click,
  // so hand it a promise instead of awaiting the text first.
  if (navigator.clipboard && window.ClipboardItem) {
    try {
      const blob = Promise.resolve(textOrPromise).then(t => new Blob([t], { type: "text/plain" }));
      await navigator.clipboard.write([new ClipboardItem({ "text/plain": blob })]);
      return;
    } catch (e) { /* fall through */ }
  }
  const text = await textOrPromise;
  if (navigator.clipboard) {
    try { await navigator.clipboard.writeText(text); return; } catch (e) { /* fall through */ }
  }
  const area = h("textarea", { style: "position:fixed;opacity:0" });
  area.value = text;
  (document.querySelector("dialog[open]") || document.body).append(area);
  area.select();
  const ok = document.execCommand("copy");
  area.remove();
  if (!ok) throw new Error("The browser blocked copying. Select the text and copy it by hand.");
}

async function copyTranscript(name, file) {
  try {
    await copyText(fetchText(packUrl(name, file)));
    toast(state.settings.prompt && state.settings.prompt !== "none"
      ? "Copied with the prompt"
      : "Copied");
  } catch (e) { toast(e.message, "err"); }
}

// ── reader ──────────────────────────────────────────────────────────────

async function openReader(name) {
  let t;
  try {
    t = await api("/api/transcripts/" + encodeURIComponent(name));
  } catch (e) {
    toast("That transcript is no longer there.", "err");
    refreshLibrary();
    return;
  }
  state.reader = t;
  $("#readerTitle").textContent = t.name;
  const m = t.meta || {};
  $("#readerMeta").textContent = [fmtDate(t.recorded || t.modified), fmtLength(m.duration), m.words && `${m.words.replace("~", "")} words`,
    m.language, engineLabel(m.engine)].filter(Boolean).join(" · ");

  const body = $("#readerBody");
  const anyStamps = t.paragraphs.some(p => p.t);
  body.replaceChildren(...t.paragraphs.map(p => h("p", { class: t.parsed ? "" : "raw" },
    p.t && h("span", { class: "ts", text: p.t }), p.text)));
  if (t.flagged && t.flagged.length) {
    body.append(h("h3", { text: `Worth a re-listen (${t.flagged.length})` }),
      ...t.flagged.map(f => h("p", { class: "flag" }, h("span", { class: "ts", text: f.t }), f.text)));
  }
  if (!t.paragraphs.length) body.append(h("p", { class: "hint", text: "No speech was found in this recording." }));
  $("#showStamps").closest("label").hidden = !anyStamps;
  applyStampPref();
  body.scrollTop = 0;

  const labels = { txt: "TXT", srt: "SRT", vtt: "VTT", md: "MD" };
  const seen = {};
  $("#downloads").replaceChildren(...t.files.map(f => {
    seen[f.type] = (seen[f.type] || 0) + 1;
    return h("a", {
      class: "btn small", download: f.name, title: `Download ${f.name}`,
      href: `/api/files/${encodeURIComponent(t.name)}/${encodeURIComponent(f.name)}`,
    }, icon("download"), seen[f.type] > 1 ? f.name : labels[f.type] || f.type.toUpperCase());
  }));
  $("#readerFolder").hidden = !state.system.can_open_folders;

  const dialog = $("#reader");
  if (!dialog.open) dialog.showModal();
  body.focus();
}

function applyStampPref() {
  const show = localStorage.getItem("mojidori.stamps") !== "off";
  $("#showStamps").checked = show;
  $("#readerBody").classList.toggle("no-stamps", !show);
}

async function deleteTranscript() {
  const t = state.reader;
  if (!t) return;
  if (!confirm(`Delete the transcript "${t.name}" and its subtitle files? This cannot be undone.`)) return;
  try {
    await api("/api/transcripts/" + encodeURIComponent(t.name), { method: "DELETE" });
    $("#reader").close();
    toast("Transcript deleted");
  } catch (e) { toast(e.message, "err"); }
  refreshLibrary();
  refreshQueue();
}

async function openFolder(what, name) {
  try {
    await api("/api/open", { method: "POST", body: { what, name } });
  } catch (e) {
    toast(e.data && e.data.path ? `${e.message} (${e.data.path})` : e.message, "err");
  }
}

// ── settings dialog ─────────────────────────────────────────────────────

function openSettings(focusKey) {
  $("#keyMsg").textContent = "";
  renderSettings();
  const dialog = $("#settings");
  if (!dialog.open) dialog.showModal();
  if (focusKey && provider().needs_key) $("#apiKey").focus();
}

async function saveKey() {
  const key = $("#apiKey").value.trim(), msg = $("#keyMsg");
  if (!key) { msg.className = "hint msg-err"; msg.textContent = "Paste the key first."; return; }
  const button = $("#saveKey");
  button.disabled = true;
  msg.className = "hint";
  msg.textContent = "Checking the key…";
  try {
    const result = await api("/api/key", { method: "POST", body: { provider: state.settings.provider, key } });
    msg.className = "hint " + (result.ok ? "msg-ok" : "msg-err");
    msg.textContent = result.ok ? "Key saved. " + result.message : result.message;
    if (result.ok) {
      $("#apiKey").value = "";
      await refreshSystem();
    }
  } catch (e) {
    msg.className = "hint msg-err";
    msg.textContent = e.message;
  }
  button.disabled = false;
}

async function refreshSystem() {
  try {
    const sys = await api("/api/system");
    state.system = sys;
    renderSettings();
    renderQueue();
    renderFooter();
    renderNotice();
    renderGpu();
  } catch (e) { /* keep what we have */ }
}

// ── wiring ──────────────────────────────────────────────────────────────

function wire() {
  $("#settingsBtn").addEventListener("click", () => openSettings(false));
  $("#goBtn").addEventListener("click", startTranscription);
  $("#stopBtn").addEventListener("click", stopTranscription);
  $("#dismissJob").addEventListener("click", dismissJob);
  $("#clearQueue").addEventListener("click", clearQueue);
  $("#copyLog").addEventListener("click", async () => {
    try { await copyText($("#console").innerText); toast("Details copied"); } catch (e) { toast(e.message, "err"); }
  });

  $("#language").addEventListener("change", e => setSettings({ language: e.target.value }));
  $("#theme").addEventListener("click", e => {
    const button = e.target.closest("[data-theme]");
    if (button) setSettings({ theme: button.dataset.theme });
  });
  $("#quality").addEventListener("click", e => {
    const button = e.target.closest("[data-quality]");
    if (button) setSettings({ quality: button.dataset.quality, model: "auto" });
  });
  $("#quality").addEventListener("keydown", e => {
    if (!["ArrowLeft", "ArrowRight"].includes(e.key)) return;
    const order = state.system.qualities;
    const next = order[(order.indexOf(state.settings.quality) + (e.key === "ArrowRight" ? 1 : order.length - 1)) % order.length];
    setSettings({ quality: next, model: "auto" });
    $(`#quality [data-quality="${next}"]`).focus();
    e.preventDefault();
  });

  $("#model").addEventListener("change", e => setSettings({ model: e.target.value }));
  for (const id of ["timestamps", "segments", "normalize", "highpass", "watch", "auto", "auto_gpu_wait", "auto_hours"]) {
    $("#" + id).addEventListener("change", e => setSettings({ [id]: e.target.checked }));
  }
  for (const id of ["auto_in", "auto_out", "auto_from", "auto_to"]) {
    $("#" + id).addEventListener("change", e => e.target.value || !e.target.matches("[type=time]") ? setSettings({ [id]: e.target.value }) : renderSettings());
  }
  $("#autoGroup").addEventListener("click", async e => {
    const button = e.target.closest("[data-pick]");
    if (!button) return;
    try {
      const { folder } = await api("/api/pick-folder", { method: "POST" });
      if (folder) setSettings({ [button.dataset.pick]: folder });
    } catch (err) { toast(err.message, "err"); }
  });
  $("#targetAuto").addEventListener("change", e => setSettings({ target_dbfs: e.target.checked ? null : -20 }));
  $("#targetDb").addEventListener("input", e => setSettings({ target_dbfs: parseFloat(e.target.value) }));
  $("#saveKey").addEventListener("click", saveKey);
  $("#apiKey").addEventListener("keydown", e => { if (e.key === "Enter") saveKey(); });
  $("#folderButtons").addEventListener("click", e => {
    const button = e.target.closest("[data-open]");
    if (button) openFolder(button.dataset.open);
  });

  $("#gpuGo").addEventListener("click", gpuButton);
  $("#gpuLater").addEventListener("click", gpuLater);
  $("#gpuSetup").addEventListener("click", gpuButton);
  $("#gpuRemove").addEventListener("click", removeGpu);

  $("#search").addEventListener("input", renderLibrary);
  $("#openTranscripts").addEventListener("click", () => openFolder("transcripts"));
  $("#library").addEventListener("click", e => {
    const copy = e.target.closest("[data-copy]");
    if (copy) return copyTranscript(copy.dataset.copy, copy.dataset.file);
    const row = e.target.closest("li[data-name]");
    if (row) openReader(row.dataset.name);
  });

  $("#copyBtn").addEventListener("click", () => state.reader && copyTranscript(state.reader.name, state.reader.file));
  $("#promptPick").addEventListener("change", e => setSettings({ prompt: e.target.value }));
  $("#showStamps").addEventListener("change", e => {
    localStorage.setItem("mojidori.stamps", e.target.checked ? "on" : "off");
    applyStampPref();
  });
  $("#readerFolder").addEventListener("click", () => state.reader && openFolder("transcript", state.reader.name));
  $("#readerDelete").addEventListener("click", deleteTranscript);

  for (const dialog of document.querySelectorAll("dialog")) {
    dialog.addEventListener("click", e => {
      if (e.target === dialog || e.target.closest("[data-close]")) dialog.close();
    });
  }
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) { pollStatus(); refreshQueue(); }
  });
}

async function boot() {
  setupDrop();  // before anything is awaited, so an early drop is never lost
  try {
    state.system = await api("/api/system");
  } catch (e) {
    const notice = $("#notice");
    notice.hidden = false;
    notice.textContent = e.message;
    return;
  }
  state.settings = state.system.settings;
  await migrateLegacySettings();

  $("#language").replaceChildren(...state.system.languages.map(l => h("option", { value: l, text: l })));
  $("#promptPick").replaceChildren(...state.system.prompts.map(p => h("option", {
    value: p.id, text: p.id === "none" ? "Transcript only" : `With prompt: ${p.title}`,
  })));
  $("#dataDir").textContent = state.system.data_dir;
  $("#foldersGroup").querySelector("#folderButtons").hidden = !state.system.can_open_folders;

  $("#about").textContent = `Mojidori ${state.system.version}`;

  wire();
  renderSettings();
  renderFooter();
  renderNotice();
  renderGpu();
  if (gpuBusy(state.system.gpu)) pollGpu();
  await Promise.all([refreshLibrary(), refreshQueue()]);
  await pollStatus();
  setInterval(refreshQueue, 5000);
}

boot();
