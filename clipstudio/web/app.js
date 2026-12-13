"use strict";
// ClipStudio client. Plain JS, no build step. All user and transcript text
// goes through textContent; every edit is sent as whitelisted operations.

const $ = (id) => document.getElementById(id);
const SID_KEY = "clipstudio.session";
const VIEWS = ["login", "home", "source", "job", "review", "editor"];
const state = {
  sid: null, config: null, prefs: null, session: null, source: null,
  pid: null, plan: null, version: 0, canUndo: false, canRedo: false,
  candidates: [], selected: new Map(), filter: "all", mode: "best",
  job: null, jobTimer: null, exportJob: null, exportTimer: null, delivery: null, tickTimer: null,
  heartbeatTimer: null, xhr: null, uploadAborted: false, cutOps: null, cutBase: 0, scrubbing: false,
};

// ------------------------------------------------------------------ helpers
async function api(method, path, body, raw) {
  const opts = { method, credentials: "same-origin", headers: { "x-clipstudio": "1" } };
  if (raw !== undefined) { opts.body = raw; }
  else if (body !== undefined) { opts.headers["content-type"] = "application/json"; opts.body = JSON.stringify(body); }
  const res = await fetch(path, opts);
  let data = null;
  try { data = await res.json(); } catch (_) { /* empty */ }
  if (res.status === 401 && path !== "/api/login") { show("login"); throw new Error("Please sign in again."); }
  if (!res.ok) throw new Error((data && data.detail) || `Request failed (${res.status})`);
  return data;
}
const S = (p = "") => `/api/sessions/${state.sid}${p}`;
const P = (p = "") => S(`/plans/${state.pid}${p}`);
function fmt(t) {
  if (!isFinite(t) || t < 0) t = 0;
  const m = Math.floor(t / 60), s = t - m * 60;
  return `${m}:${s.toFixed(1).padStart(4, "0")}`;
}
function num(id, fallback = 0) { const v = parseFloat($(id).value); return isFinite(v) ? v : fallback; }
function setError(id, msg) { $(id).textContent = msg || ""; }
function el(tag, cls, text) { const e = document.createElement(tag); if (cls) e.className = cls; if (text !== undefined) e.textContent = text; return e; }
function show(view) {
  for (const v of VIEWS) $(v + "View").classList.toggle("hidden", v !== view);
  $("actionBar").classList.toggle("hidden", view !== "editor");
  $("reviewBar").classList.toggle("hidden", view !== "review");
  $("logoutBtn").classList.toggle("hidden", view === "login");
  $("settingsBtn").classList.toggle("hidden", view === "login");
  if (view !== "editor") $("video").pause();
  if (view !== "review") $("reviewVideo").pause();
  window.scrollTo(0, 0);
}
function chipGroup(id, attr, onPick) {
  $(id).querySelectorAll("button").forEach((b) => b.addEventListener("click", () => {
    setChip(id, attr, b.dataset[attr]);
    onPick(b.dataset[attr]);
  }));
}
function setChip(id, attr, value) {
  $(id).querySelectorAll("button").forEach((x) => x.setAttribute("aria-checked", String(x.dataset[attr] === value)));
}
function notify(text) {
  if (document.hidden && "Notification" in window && Notification.permission === "granted") {
    try { new Notification("ClipStudio", { body: text }); } catch (_) { /* not supported */ }
  }
}
function askNotify() {
  if ("Notification" in window && Notification.permission === "default") Notification.requestPermission().catch(() => {});
}

// ------------------------------------------------------------------ boot / auth
async function boot() {
  const me = await api("GET", "/api/me");
  if (!me.authenticated) return show("login");
  state.config = await api("GET", "/api/config");
  const mins = `${Math.round(state.config.recovery_grace_seconds / 60)} minutes`;
  $("graceText").textContent = mins;
  document.querySelectorAll(".grace").forEach((e) => { e.textContent = mins; });
  $("limitsText").textContent = `MP4, MOV, M4V, WebM or MKV · up to ${state.config.max_upload_mb} MB · ` +
    `${Math.round(state.config.max_source_seconds / 60)} min`;
  state.prefs = await api("GET", "/api/preferences");
  applyDiscoveryDefaults();
  const saved = localStorage.getItem(SID_KEY);
  if (saved) {
    try {
      state.sid = saved;
      await refreshSession();
      startHeartbeat();
      const active = (state.session.jobs || []).filter((j) => ["queued", "running"].includes(j.state));
      const page = active.find((j) => j.kind === "analyze" || j.kind === "import");
      if (page) return watchJob(page);
      if (state.session.has_source) return openSource();
    } catch (_) { localStorage.removeItem(SID_KEY); state.sid = null; }
  }
  show("home");
}

$("loginForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  setError("loginError");
  try {
    await api("POST", "/api/login", { password: $("password").value });
    $("password").value = "";
    await boot();
  } catch (err) { setError("loginError", err.message); }
});
$("logoutBtn").addEventListener("click", async () => { await api("POST", "/api/logout"); show("login"); });
$("aboutBtn").addEventListener("click", () => $("aboutDialog").showModal());

// ------------------------------------------------------------------ session lifecycle
async function refreshSession() {
  state.session = await api("GET", S());
  state.source = state.session.source || null;
  return state.session;
}
async function ensureSession() {
  if (!state.sid) { state.sid = (await api("POST", "/api/sessions")).id; startHeartbeat(); }
}
function startHeartbeat() {
  localStorage.setItem(SID_KEY, state.sid);
  clearInterval(state.heartbeatTimer);
  state.heartbeatTimer = setInterval(() => {
    if (state.sid) api("POST", S("/heartbeat")).catch(() => {});
  }, 30000);
}
window.addEventListener("beforeunload", (e) => {
  if (state.sid && state.source) { e.preventDefault(); e.returnValue = ""; }
});
document.querySelectorAll(".end-btn").forEach((b) => b.addEventListener("click", endSession));
async function endSession() {
  if (!confirm("End this session? The video, transcript and edits are deleted now. Finished exports stay downloadable until they expire.")) return;
  try { await api("DELETE", S()); } catch (_) { /* already gone */ }
  localStorage.removeItem(SID_KEY);
  clearInterval(state.heartbeatTimer); clearTimeout(state.jobTimer);
  Object.assign(state, { sid: null, session: null, source: null, plan: null, pid: null, candidates: [] });
  state.selected.clear();
  for (const v of ["video", "reviewVideo"]) { $(v).removeAttribute("src"); $(v).load(); }
  show("home");
}

// ------------------------------------------------------------------ import: upload or link
document.querySelectorAll("[data-src]").forEach((b) => b.addEventListener("click", () => {
  document.querySelectorAll("[data-src]").forEach((x) => x.setAttribute("aria-selected", String(x === b)));
  document.querySelectorAll("[data-srcpanel]").forEach((p) => p.classList.toggle("hidden", p.dataset.srcpanel !== b.dataset.src));
}));

$("fileInput").addEventListener("change", async () => {
  const file = $("fileInput").files[0];
  if (!file) return;
  setError("homeError");
  if (file.size > state.config.max_upload_mb * 1024 * 1024) {
    $("fileInput").value = "";
    return setError("homeError", `That file is larger than ${state.config.max_upload_mb} MB.`);
  }
  try {
    await ensureSession();
    await uploadFile(file);
    await refreshSession();
    openSource();
  } catch (err) { setError("homeError", err.message); }
  $("fileInput").value = "";
});

$("importBtn").addEventListener("click", async () => {
  setError("homeError");
  const url = $("urlInput").value.trim();
  if (!url) return setError("homeError", "Paste a link first.");
  try {
    await ensureSession();
    watchJob(await api("POST", S("/import"), { url }));
  } catch (err) { setError("homeError", err.message); }
});

// Chunked, resumable upload: each request stays far below proxy body limits,
// and a dropped connection resumes from the server's received offset.
async function uploadFile(file) {
  state.uploadAborted = false;
  const base = S("/upload");
  const start = await api("POST", base, { filename: file.name, size: file.size });
  let offset = start.received;
  const chunk = start.chunk_size;
  $("uploadBar").style.width = "0";
  $("uploadProgress").classList.remove("hidden");
  const progress = (loaded) => {
    $("uploadBar").style.width = `${(100 * loaded / file.size).toFixed(1)}%`;
    $("uploadText").textContent = `Uploading ${(loaded / 1048576).toFixed(1)} of ${(file.size / 1048576).toFixed(1)} MB` +
      (start.received ? " (resumed)" : "");
  };
  try {
    let failures = 0;
    while (offset < file.size) {
      if (state.uploadAborted) throw new Error("Upload cancelled");
      try {
        offset = await sendChunk(`${base}?offset=${offset}`, file.slice(offset, offset + chunk), offset, progress);
        failures = 0;
      } catch (err) {
        if (state.uploadAborted || ++failures > 5) throw err;
        $("uploadText").textContent = "Connection dropped, retrying…";
        await new Promise((r) => setTimeout(r, 1000 * failures));
        offset = (await api("GET", base)).received;
      }
    }
    $("uploadText").textContent = "Checking the video…";
    return await api("POST", `${base}/complete`);
  } finally {
    $("uploadProgress").classList.add("hidden");
  }
}
function sendChunk(url, blob, offset, progress) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    state.xhr = xhr;
    xhr.open("PUT", url);
    xhr.setRequestHeader("x-clipstudio", "1");
    xhr.upload.onprogress = (e) => progress(offset + e.loaded);
    xhr.onload = () => {
      let data = {}; try { data = JSON.parse(xhr.responseText); } catch (_) { /* empty */ }
      if (xhr.status === 200) resolve(data.received);
      else if (xhr.status === 409 && typeof data.received === "number") resolve(data.received);
      else reject(new Error(data.detail || `Upload failed (${xhr.status})`));
    };
    xhr.onerror = () => reject(new Error("Upload failed: network error"));
    xhr.onabort = () => reject(new Error("Upload cancelled"));
    xhr.send(blob);
  });
}
$("uploadCancel").addEventListener("click", () => { state.uploadAborted = true; if (state.xhr) state.xhr.abort(); });

// ------------------------------------------------------------------ source screen
function applyDiscoveryDefaults() {
  const d = state.prefs.discovery;
  $("dCount").value = String(d.count);
  if (![...$("dCount").options].some((o) => o.value === String(d.count))) $("dCount").value = "6";
  state.mode = d.mode;
  setChip("modeChips", "mode", d.mode);
}
chipGroup("modeChips", "mode", (m) => { state.mode = m; });

async function openSource() {
  await refreshSession();
  const s = state.source;
  $("sourceSummary").textContent = `${fmt(s.duration)} · ${s.width}×${s.height}${s.has_audio ? "" : " · no audio"}`;
  $("reviewBtn").classList.toggle("hidden", !state.session.has_candidates);
  $("subsState").textContent = state.session.has_subtitles ? "(file added)" : "(optional)";
  const list = $("planList");
  list.replaceChildren();
  for (const p of state.session.plans) {
    const row = el("div", "plan-row");
    row.append(el("span", "", `${p.label} · ${fmt(p.edit_duration)}`));
    const open = el("button", "", "Open");
    open.type = "button";
    open.addEventListener("click", () => openEditor(p.id));
    row.append(open);
    list.append(row);
  }
  show("source");
}

$("analyzeBtn").addEventListener("click", async () => {
  setError("sourceError");
  const [min, max] = $("dLen").value.split("-").map(Number);
  try {
    watchJob(await api("POST", S("/analyze"), {
      count: parseInt($("dCount").value, 10), min_seconds: min, max_seconds: max,
      mode: state.mode, brief: $("dBrief").value.trim(),
    }));
  } catch (err) { setError("sourceError", err.message); }
});
$("reviewBtn").addEventListener("click", () => openReview());
$("subsInput").addEventListener("change", async () => {
  const f = $("subsInput").files[0];
  if (!f) return;
  setError("sourceError");
  try {
    const r = await api("PUT", S("/subtitles"), undefined, f);
    $("subsState").textContent = `(${r.words} words loaded)`;
    $("reviewBtn").classList.add("hidden");
  } catch (err) { setError("sourceError", err.message); }
  $("subsInput").value = "";
});

document.querySelectorAll("[data-tool]").forEach((b) => b.addEventListener("click", async () => {
  setError("sourceError");
  const t = b.dataset.tool;
  const body = t === "compress_target" ? { tool: t, target_mb: num("tTarget", 25) }
    : t === "extract_audio" ? { tool: t, format: "m4a" }
      : t === "extract_audio_mp3" ? { tool: "extract_audio", format: "mp3" }
        : t === "frame" ? { tool: t, time: num("tFrame", 0) } : { tool: t };
  try { askNotify(); startExport(await api("POST", S("/tools"), body), b.textContent); }
  catch (err) { setError("sourceError", err.message); }
}));

// ------------------------------------------------------------------ page jobs (import, analyze)
const STEPS = {
  analyze: [["Audio", ["audio"]], ["Transcript", ["transcript", "transcribing"]], ["Clip suggestions", ["candidates"]]],
  import: [["Download", ["downloading"]], ["Check video", ["checking"]]],
};
function watchJob(job) {
  state.job = job;
  $("jobTitle").textContent = job.kind === "import" ? "Importing video" : "Finding clips";
  setError("jobError");
  show("job");
  pollJob();
}
async function pollJob() {
  clearTimeout(state.jobTimer);
  let j;
  try { j = await api("GET", `/api/jobs/${state.job.id}`); } catch (err) { return setError("jobError", err.message); }
  state.job = j;
  const steps = STEPS[j.kind] || [];
  const idx = steps.findIndex(([, names]) => names.includes(j.stage));
  $("stepper").replaceChildren(...steps.map(([label], i) =>
    el("li", j.state === "ready" || i < idx ? "done" : i === idx ? "active" : "", label)));
  $("jobBar").style.width = `${Math.round(j.progress * 100)}%`;
  const queued = j.state === "queued" ? "Waiting for the server (one heavy job at a time)" : "";
  const transcribing = j.stage === "transcribing" ? " · local Whisper; long videos take a while" : "";
  $("jobText").textContent = queued || `${Math.round(j.progress * 100)}%${transcribing}`;
  $("jobCancel").classList.toggle("hidden", !["queued", "running"].includes(j.state));
  if (["queued", "running"].includes(j.state)) { state.jobTimer = setTimeout(pollJob, 1000); return; }
  if (j.state === "ready") {
    notify(j.kind === "import" ? "Video imported" : "Clip suggestions are ready");
    if (j.kind === "import") return openSource();
    return openReview();
  }
  setError("jobError", j.state === "cancelled" ? "Cancelled." : (j.error || "Something went wrong."));
  $("jobCancel").classList.add("hidden");
  const back = el("button", "", "Back");
  back.type = "button";
  back.addEventListener("click", () => (state.source ? openSource() : show("home")));
  $("jobError").append(" ", back);
}
$("jobCancel").addEventListener("click", () => state.job && api("POST", `/api/jobs/${state.job.id}/cancel`).catch(() => {}));

// ------------------------------------------------------------------ review
async function openReview() {
  await refreshSession();
  const data = await api("GET", S("/candidates"));
  state.candidates = data.candidates;
  state.selected.clear();
  const src = { subtitle_upload: "your subtitle file", embedded_subtitles: "subtitles in the video", whisper: "local Whisper" }[data.transcript_source] || data.transcript_source;
  $("reviewMeta").textContent = `${data.candidates.length} suggestions · ${data.options.mode} · transcript from ${src}` +
    (data.timing === "estimated" ? " (word timing estimated)" : "") + ". Scores rank these suggestions; they don't predict views.";
  if ($("reviewVideo").getAttribute("src") !== S("/source")) $("reviewVideo").src = S("/source");
  state.filter = "all"; setChip("reviewFilter", "filter", "all");
  renderCards();
  show("review");
}
chipGroup("reviewFilter", "filter", (f) => { state.filter = f; renderCards(); });
$("reviewBack").addEventListener("click", () => openSource());

const FACTOR_LABELS = { hook: "Hook", standalone: "Standalone value", interesting: "Interestingness",
  emotion: "Emotional intensity", context: "Context completeness", potential: "Clip potential" };
function renderCards() {
  let list = state.candidates;
  if (state.filter === "selected") list = list.filter((c) => state.selected.has(c.id));
  if (state.filter === "strongest") list = [...list].sort((a, b) => b.score - a.score).slice(0, 3);
  const box = $("cards");
  box.replaceChildren();
  if (!list.length) box.append(el("p", "muted", state.filter === "selected" ? "Nothing selected yet." : "No suggestions. Try another mode or length."));
  for (const c of list) box.append(candidateCard(c));
  const n = state.selected.size;
  $("selectedCount").textContent = `${n} selected`;
  $("approveBtn").disabled = n === 0;
  $("approveBtn").textContent = n > 1 ? `Edit ${n} clips` : "Edit selected";
}
function candidateCard(c) {
  const sel = state.selected.get(c.id);
  const card = el("article", `cand${sel ? " selected" : ""}`);
  const top = el("div", "cand-top");
  top.append(el("div", "cand-hook", c.hook), el("span", "score", String(c.score)));
  card.append(top, el("div", "cand-meta", `${fmt(c.start)}–${fmt(c.end)} · ${c.duration.toFixed(1)} s`));
  const reasons = el("ul");
  c.reasons.forEach((r) => reasons.append(el("li", "", r)));
  card.append(reasons);
  if (c.warnings.length) {
    const w = el("ul", "warn");
    c.warnings.forEach((r) => w.append(el("li", "", r)));
    card.append(w);
  }
  const det = el("details");
  det.append(el("summary", "small", "Score details and transcript"));
  const bars = el("div", "bars");
  for (const [k, label] of Object.entries(FACTOR_LABELS)) {
    const v = c.breakdown[k] ?? 0;
    const bar = el("div", "b"); const fill = el("i"); fill.style.width = `${v}%`; bar.append(fill);
    bars.append(el("span", "", label), bar, el("span", "mono", String(v)));
  }
  det.append(bars, el("div", "cand-text", c.text));
  card.append(det);
  const times = el("div", "cand-times");
  const mk = (label, value) => {
    const wrap = el("div"); const l = el("label", "", label);
    const inp = el("input"); inp.type = "number"; inp.step = "0.1"; inp.min = "0"; inp.inputMode = "decimal"; inp.value = value.toFixed(1);
    l.append(inp); wrap.append(l); return [wrap, inp];
  };
  const [sw, sIn] = mk("Start (s)", sel ? sel.start : c.start);
  const [ew, eIn] = mk("End (s)", sel ? sel.end : c.end);
  times.append(sw, ew);
  const update = () => { if (state.selected.has(c.id)) state.selected.set(c.id, { start: parseFloat(sIn.value), end: parseFloat(eIn.value) }); };
  sIn.addEventListener("change", update); eIn.addEventListener("change", update);
  card.append(times);
  const actions = el("div", "cand-actions");
  const prev = el("button", "", "Preview"); prev.type = "button";
  prev.addEventListener("click", () => previewRange(parseFloat(sIn.value), parseFloat(eIn.value)));
  const pick = el("button", "sel", sel ? "Selected" : "Select"); pick.type = "button";
  pick.setAttribute("aria-pressed", String(!!sel));
  pick.addEventListener("click", () => {
    if (state.selected.has(c.id)) state.selected.delete(c.id);
    else state.selected.set(c.id, { start: parseFloat(sIn.value), end: parseFloat(eIn.value) });
    renderCards();
  });
  actions.append(prev, pick);
  card.append(actions);
  return card;
}
function previewRange(start, end) {
  const v = $("reviewVideo");
  v.scrollIntoView({ behavior: "smooth", block: "nearest" });
  const stopAt = () => { if (v.currentTime >= end) { v.pause(); v.removeEventListener("timeupdate", stopAt); } };
  v.addEventListener("timeupdate", stopAt);
  const go = () => { v.currentTime = start; v.play().catch(() => {}); };
  if (v.readyState >= 1) go(); else v.addEventListener("loadedmetadata", go, { once: true });
}
$("approveBtn").addEventListener("click", async () => {
  setError("reviewError");
  const candidates = [...state.selected.entries()].map(([id, r]) => ({ id, start: r.start, end: r.end }));
  try {
    const made = await api("POST", S("/plans"), { candidates });
    state.selected.clear();
    openEditor(made[0].id);
  } catch (err) { setError("reviewError", err.message); }
});

// ------------------------------------------------------------------ editor
async function openEditor(pid) {
  state.pid = pid;
  await refreshSession();
  const picker = $("planPicker");
  picker.replaceChildren(...state.session.plans.map((p) => {
    const o = el("option", "", p.label.length > 40 ? p.label.slice(0, 39) + "…" : p.label); o.value = p.id; return o;
  }));
  picker.value = pid;
  const data = await api("GET", P());
  const video = $("video");
  if (video.getAttribute("src") !== S("/source")) video.src = S("/source");
  applyPayload(data);
  $("titleText").value = data.hook && !data.plan.tracks.motion[0].items.length ? data.hook.slice(0, 120) : "";
  $("cutList").replaceChildren(); $("cutApplyBtn").classList.add("hidden");
  show("editor");
  const seek = () => { video.currentTime = clips()[0].source_in; };
  if (video.readyState >= 1) seek(); else video.addEventListener("loadedmetadata", seek, { once: true });
}
$("planPicker").addEventListener("change", () => openEditor($("planPicker").value));
$("toSource").addEventListener("click", () => openSource());

function applyPayload(data) {
  state.plan = data.plan; state.version = data.version;
  state.canUndo = data.can_undo; state.canRedo = data.can_redo;
  renderControls();
}
async function change(ops, label) {
  setError("editorError");
  try {
    applyPayload(await api("POST", P("/ops"), { base_version: state.version, ops, label: label || "" }));
    return true;
  } catch (err) { setError("editorError", err.message); return false; }
}
$("undoBtn").addEventListener("click", async () => {
  try { applyPayload(await api("POST", P("/undo"))); } catch (err) { setError("editorError", err.message); }
});
$("redoBtn").addEventListener("click", async () => {
  try { applyPayload(await api("POST", P("/redo"))); } catch (err) { setError("editorError", err.message); }
});

const clips = () => state.plan.tracks.video[0].clips.filter((c) => c.enabled);
const editDuration = () => clips().reduce((a, c) => a + (c.source_out - c.source_in), 0);
function sourceToEdit(t) {
  let acc = 0;
  for (const c of clips()) {
    if (t >= c.source_in && t <= c.source_out) return acc + (t - c.source_in);
    acc += c.source_out - c.source_in;
  }
  return null;
}
function editToSource(t) {
  let acc = 0;
  for (const c of clips()) {
    const d = c.source_out - c.source_in;
    if (t <= acc + d) return c.source_in + (t - acc);
    acc += d;
  }
  return clips()[clips().length - 1].source_out;
}

function renderControls() {
  const p = state.plan;
  $("versionBadge").textContent = `v${state.version}`;
  $("undoBtn").disabled = !state.canUndo;
  $("redoBtn").disabled = !state.canRedo;
  $("renderBtn").textContent = `Render v${state.version}`;
  $("durationText").textContent = `${fmt(editDuration())} · ${p.output.ratio} · ${p.output.resolution}p`;
  $("sourceInfo").textContent = `${fmt(p.source.duration)} · ${p.source.width}×${p.source.height}${p.source.has_audio ? "" : " · no audio"}`;

  const cs = clips();
  const multi = cs.length > 1;
  $("inInput").value = cs[0].source_in.toFixed(2);
  $("outInput").value = cs[cs.length - 1].source_out.toFixed(2);
  ["inInput", "outInput", "setInBtn", "setOutBtn", "applyTrimBtn"].forEach((id) => { $(id).disabled = multi; });
  $("segmentsNote").textContent = multi ? `This clip has ${cs.length} segments after cuts. Undo the cuts to change start and end.` : "";

  const ct = p.tracks.captions[0];
  $("capPreset").value = ct.style.preset; $("capPosition").value = ct.style.position; $("capSize").value = ct.style.size;
  renderItemList("capList", ct.items, "caption");
  renderItemList("titleList", p.tracks.motion[0].items, "title");
  for (const [id, f] of [["srtLink", "srt"], ["vttLink", "vtt"], ["txtLink", "txt"]]) {
    $(id).href = P(`/captions.${f}`); $(id).setAttribute("download", `captions.${f}`);
  }

  const a = p.tracks.audio[0];
  $("gain").value = a.gain_db; $("gainText").textContent = `${a.gain_db} dB`;
  $("mute").checked = a.mute; $("normalize").checked = a.normalize;
  $("fadeIn").value = a.fade_in; $("fadeOut").value = a.fade_out;

  const lk = p.look;
  setChip("lookChips", "look", lk.preset);
  $("lkExposure").value = Math.round(lk.exposure * 100); $("lkContrast").value = Math.round(lk.contrast * 100);
  $("lkSaturation").value = Math.round(lk.saturation * 100); $("lkTemperature").value = Math.round(lk.temperature * 100);
  $("lkSharpen").value = Math.round(lk.sharpen * 100);

  const kf = p.tracks.camera[0].keyframes[0];
  $("ratio").value = p.output.ratio; $("resolution").value = String(p.output.resolution); $("fit").value = p.output.fit;
  $("centerX").value = Math.round(kf.center_x * 100); $("centerXText").textContent = `${Math.round(kf.center_x * 100)}%`;
  $("zoom").value = Math.round(kf.zoom * 100); $("zoomText").textContent = `${kf.zoom.toFixed(1)}×`;
  const wm = p.output.watermark;
  $("wmText").value = wm ? wm.text : ""; $("wmPos").value = wm ? wm.position : "bottom_right";

  layoutFrame();
  lookLabels();
  renderTimeline();
  updateOverlays();
}

function renderItemList(listId, items, kind) {
  const list = $(listId);
  list.replaceChildren();
  for (const item of items) {
    const li = el("li");
    const text = el(kind === "caption" ? "textarea" : "input");
    text.value = item.text; text.maxLength = kind === "caption" ? 200 : 120;
    if (kind === "caption") text.rows = 2;
    text.setAttribute("aria-label", `${kind} text`);
    const row = el("div", "item-row");
    const mk = (labelText, value) => {
      const wrap = el("div"); const l = el("label", "", labelText);
      const inp = el("input"); inp.type = "number"; inp.step = "0.1"; inp.min = "0"; inp.value = value.toFixed(2); inp.inputMode = "decimal";
      l.append(inp); wrap.append(l); return [wrap, inp];
    };
    const [sw, start] = mk("Start", item.start);
    const [ew, end] = mk("End", item.end);
    const del = el("button", "", "Delete"); del.type = "button";
    row.append(sw, ew, del);
    const save = el("button", "", "Save changes"); save.type = "button";
    save.addEventListener("click", () => {
      if (kind === "caption") {
        change([{ op: "update_caption", caption_id: item.id, text: text.value, start: parseFloat(start.value), end: parseFloat(end.value) }]);
      } else {
        change([{ op: "remove_motion", item_id: item.id },
          { op: "add_title", text: text.value, start: parseFloat(start.value), end: parseFloat(end.value), position: item.position }]);
      }
    });
    del.addEventListener("click", () => change([kind === "caption"
      ? { op: "remove_caption", caption_id: item.id } : { op: "remove_motion", item_id: item.id }]));
    li.append(text, row, save);
    list.append(li);
  }
}

// ------------------------------------------------------------------ preview
function lookCss(lk) {
  const parts = [`brightness(${(1 + lk.exposure * 0.25).toFixed(3)})`, `contrast(${lk.contrast})`, `saturate(${lk.saturation})`];
  if (lk.temperature > 0) parts.push(`sepia(${(lk.temperature * 0.35).toFixed(2)})`);
  if (lk.temperature < 0) parts.push(`hue-rotate(${Math.round(lk.temperature * 18)}deg)`);
  return parts.join(" ");
}
function currentLookFromInputs() {
  return { exposure: num("lkExposure") / 100, contrast: num("lkContrast", 100) / 100, saturation: num("lkSaturation", 100) / 100,
    temperature: num("lkTemperature") / 100, sharpen: num("lkSharpen") / 100 };
}
function lookLabels() {
  const lk = currentLookFromInputs();
  $("lkExposureT").textContent = lk.exposure.toFixed(2); $("lkContrastT").textContent = `${lk.contrast.toFixed(2)}×`;
  $("lkSaturationT").textContent = `${lk.saturation.toFixed(2)}×`;
  $("lkTemperatureT").textContent = lk.temperature > 0 ? `warmer ${lk.temperature.toFixed(2)}` : lk.temperature < 0 ? `cooler ${(-lk.temperature).toFixed(2)}` : "neutral";
  $("lkSharpenT").textContent = lk.sharpen.toFixed(2);
  $("video").style.filter = lookCss(lk);
}
function layoutFrame() {
  const p = state.plan, frame = $("frame"), video = $("video");
  const ratio = p.output.ratio === "source" ? `${p.source.width} / ${p.source.height}` : p.output.ratio.replace(":", " / ");
  frame.style.aspectRatio = ratio;
  frame.classList.toggle("pad", p.output.fit === "pad");
  const kf = p.tracks.camera[0].keyframes[0];
  video.style.objectPosition = `${kf.center_x * 100}% ${kf.center_y * 100}%`;
  video.style.transform = p.output.fit === "crop" && kf.zoom > 1 ? `scale(${kf.zoom})` : "";
  video.style.transformOrigin = `${kf.center_x * 100}% ${kf.center_y * 100}%`;
  const wm = p.output.watermark, mark = $("markOverlay");
  mark.className = `overlay mark-overlay pos-${wm ? wm.position : "bottom_right"}`;
  mark.textContent = wm ? wm.text : "";
  if (wm) mark.style.opacity = String(wm.opacity);
}
function currentEditTime() { const t = sourceToEdit($("video").currentTime); return t === null ? 0 : t; }
function updateOverlays() {
  if (!state.plan) return;
  const t = currentEditTime();
  const ct = state.plan.tracks.captions[0];
  const cap = ct.items.find((c) => t >= c.start && t < c.end);
  const co = $("captionOverlay");
  co.className = `overlay caption-overlay pos-${ct.style.position} size-${ct.style.size} preset-${ct.style.preset}`;
  co.replaceChildren();
  if (cap) co.append(el("span", "", cap.text));
  const title = state.plan.tracks.motion[0].items.find((m) => t >= m.start && t < m.end);
  const to = $("titleOverlay");
  to.className = `overlay title-overlay pos-${title ? title.position : "top"}`;
  to.replaceChildren();
  if (title) to.append(el("span", "", title.text));
  const d = editDuration();
  $("timeText").textContent = `${fmt(t)} / ${fmt(d)}`;
  if (!state.scrubbing) $("scrub").value = String(Math.round(1000 * t / Math.max(d, 0.001)));
  const ph = document.querySelector("#timeline .playhead-all");
  if (ph) ph.style.left = `calc(64px + .4rem + (100% - 64px - .4rem - 1rem) * ${Math.min(1, t / Math.max(d, 0.001))})`;
  $("sourceScrub").value = String(Math.round(1000 * $("video").currentTime / state.plan.source.duration));
}
function renderTimeline() {
  const p = state.plan, d = editDuration(), tl = $("timeline");
  tl.replaceChildren();
  tl.style.position = "relative";
  const lane = (name, chips) => {
    const row = el("div", "lane");
    const track = el("div", "lane-track");
    for (const [start, end, cls, label] of chips) {
      const c = el("div", `chip ${cls}`, label || "");
      c.style.left = `${100 * start / d}%`; c.style.width = `${Math.max(0.6, 100 * (Math.min(end, d) - start) / d)}%`;
      c.title = label || "";
      track.append(c);
    }
    row.append(el("span", "lane-name", name), track); tl.append(row);
  };
  let acc = 0;
  lane("Video", clips().map((c) => { const s = acc; acc += c.source_out - c.source_in; return [s, acc, "video", `${fmt(c.source_in)}–${fmt(c.source_out)}`]; }));
  lane("Captions", p.tracks.captions[0].items.filter((c) => c.start < d).map((c) => [c.start, c.end, "caption", c.text]));
  lane("Motion", p.tracks.motion[0].items.filter((m) => m.start < d).map((m) => [m.start, m.end, "motion", m.text]));
  const a = p.tracks.audio[0];
  lane("Audio", p.source.has_audio ? [[0, d, `audio${a.mute ? " muted" : ""}`, a.mute ? "muted" : `${a.gain_db} dB${a.normalize ? " · even" : ""}`]] : []);
  const kf = p.tracks.camera[0].keyframes[0];
  lane("Camera", [[0, d, "camera", `${p.output.fit} · x ${Math.round(kf.center_x * 100)}% · ${kf.zoom.toFixed(1)}× · ${p.look.preset}`]]);
  tl.append(el("div", "playhead playhead-all"));
}

const video = $("video");
video.addEventListener("timeupdate", () => {
  if (!state.plan) return;
  if (!video.paused) {
    const cs = clips(), t = video.currentTime;
    const idx = cs.findIndex((c) => t >= c.source_in - 0.05 && t < c.source_out - 0.04);
    if (idx === -1) {
      const next = cs.find((c) => c.source_in > t);
      if (next) video.currentTime = next.source_in;
      else { video.pause(); video.currentTime = cs[0].source_in; }
    }
  }
  updateOverlays();
});
video.addEventListener("play", () => {
  const t = video.currentTime;
  if (sourceToEdit(t) === null) video.currentTime = clips().find((c) => c.source_in > t)?.source_in ?? clips()[0].source_in;
  $("playBtn").textContent = "Pause";
});
video.addEventListener("pause", () => { $("playBtn").textContent = "Play"; });
video.addEventListener("seeked", updateOverlays);
$("playBtn").addEventListener("click", () => (video.paused ? video.play() : video.pause()));
$("scrub").addEventListener("input", () => {
  state.scrubbing = true; video.pause();
  video.currentTime = editToSource(editDuration() * $("scrub").value / 1000);
});
$("scrub").addEventListener("change", () => { state.scrubbing = false; });
$("sourceScrub").addEventListener("input", () => {
  video.pause(); video.currentTime = state.plan.source.duration * $("sourceScrub").value / 1000;
});

// ------------------------------------------------------------------ tools panels
document.querySelectorAll(".tabs [data-tab]").forEach((b) => b.addEventListener("click", () => {
  document.querySelectorAll(".tabs [data-tab]").forEach((x) => x.setAttribute("aria-selected", String(x === b)));
  document.querySelectorAll(".panel").forEach((p) => p.classList.toggle("hidden", p.dataset.panel !== b.dataset.tab));
}));

$("setInBtn").addEventListener("click", () => { $("inInput").value = video.currentTime.toFixed(2); });
$("setOutBtn").addEventListener("click", () => { $("outInput").value = video.currentTime.toFixed(2); });
$("applyTrimBtn").addEventListener("click", () => {
  change([{ op: "set_clip_range", clip_id: clips()[0].id, source_in: num("inInput"), source_out: num("outInput") }], "Trim");
});

$("cutSuggestBtn").addEventListener("click", async () => {
  setError("editorError");
  try {
    const r = await api("GET", P("/cut-suggestions"));
    const list = $("cutList");
    list.replaceChildren();
    state.cutOps = r.ops; state.cutBase = r.base_version;
    if (!r.suggestions.length) list.append(el("li", "muted", "No long pauses or filler words found."));
    for (const s of r.suggestions) {
      const li = el("li", "cut-item");
      li.append(el("span", "", s.type === "filler" ? `Filler “${s.label}”` : `Pause (${s.label})`),
        el("span", "mono small", `${fmt(s.start)}–${fmt(s.end)}`));
      list.append(li);
    }
    $("cutApplyBtn").classList.toggle("hidden", !r.ops.length);
    $("cutApplyBtn").textContent = `Apply cuts (saves ${r.seconds_saved.toFixed(1)} s)`;
  } catch (err) { setError("editorError", err.message); }
});
$("cutApplyBtn").addEventListener("click", async () => {
  if (state.cutBase !== state.version) return setError("editorError", "The clip changed; find pauses again.");
  if (await change(state.cutOps, "Tighten: pauses and fillers")) {
    $("cutList").replaceChildren(); $("cutApplyBtn").classList.add("hidden");
  }
});

$("autoCapBtn").addEventListener("click", async () => {
  if (state.plan.tracks.captions[0].items.length && !confirm("Replace all captions with ones from the transcript?")) return;
  setError("editorError");
  try { applyPayload(await api("POST", P("/auto-captions"), { version: state.version })); }
  catch (err) { setError("editorError", err.message); }
});
for (const id of ["capPreset", "capPosition", "capSize"]) {
  $(id).addEventListener("change", () => change([{ op: "set_caption_style",
    preset: $("capPreset").value, position: $("capPosition").value, size: $("capSize").value }], "Caption style"));
}
$("addCapBtn").addEventListener("click", async () => {
  const text = $("capText").value.trim();
  if (!text) return setError("editorError", "Type the caption text first.");
  const start = Math.min(currentEditTime(), Math.max(0, editDuration() - 0.2));
  const end = Math.min(editDuration(), start + Math.max(0.2, num("capDur", 2)));
  if (await change([{ op: "add_caption", start: +start.toFixed(3), end: +end.toFixed(3), text }], "Add caption")) $("capText").value = "";
});
$("addTitleBtn").addEventListener("click", async () => {
  const text = $("titleText").value.trim();
  if (!text) return setError("editorError", "Type the title first.");
  const start = Math.min(currentEditTime(), Math.max(0, editDuration() - 0.2));
  const end = Math.min(editDuration(), start + Math.max(0.2, num("titleDur", 3)));
  if (await change([{ op: "add_title", text, start: +start.toFixed(3), end: +end.toFixed(3), position: $("titlePos").value }], "Add title")) $("titleText").value = "";
});

chipGroup("lookChips", "look", (preset) => change([{ op: "set_look", preset }], `Look: ${preset}`));
["lkExposure", "lkContrast", "lkSaturation", "lkTemperature", "lkSharpen"].forEach((id) => $(id).addEventListener("input", lookLabels));
$("applyLookBtn").addEventListener("click", () => change([{ op: "set_look", ...currentLookFromInputs() }], "Look"));

$("gain").addEventListener("input", () => { $("gainText").textContent = `${$("gain").value} dB`; });
$("applySoundBtn").addEventListener("click", () => change([{ op: "set_audio", gain_db: num("gain"),
  mute: $("mute").checked, normalize: $("normalize").checked, fade_in: num("fadeIn"), fade_out: num("fadeOut") }], "Sound"));

$("centerX").addEventListener("input", () => { $("centerXText").textContent = `${$("centerX").value}%`; });
$("zoom").addEventListener("input", () => { $("zoomText").textContent = `${(num("zoom", 100) / 100).toFixed(1)}×`; });
$("applyFrameBtn").addEventListener("click", () => {
  const text = $("wmText").value.trim();
  change([
    { op: "set_output", ratio: $("ratio").value, resolution: parseInt($("resolution").value, 10), fit: $("fit").value },
    { op: "set_camera", keyframes: [{ time: 0, center_x: num("centerX", 50) / 100, center_y: 0.5, zoom: num("zoom", 100) / 100 }] },
    { op: "set_watermark", watermark: text ? { text, position: $("wmPos").value, opacity: 0.6 } : null },
  ], "Framing");
});

// ------------------------------------------------------------------ renders, tools and delivery
$("renderBtn").addEventListener("click", async () => {
  setError("editorError");
  askNotify();
  try { startExport(await api("POST", P("/render"), { version: state.version }), `Render v${state.version}`); }
  catch (err) { setError("editorError", err.message); }
});
function startExport(job, title) {
  state.exportJob = job;
  $("renderTitle").textContent = title;
  $("renderCard").classList.remove("hidden");
  $("renderProgress").classList.remove("hidden");
  $("deliveryBox").classList.add("hidden");
  $("renderCard").scrollIntoView({ behavior: "smooth", block: "start" });
  pollExport();
}
$("renderCancel").addEventListener("click", () => state.exportJob && api("POST", `/api/jobs/${state.exportJob.id}/cancel`).catch(() => {}));
$("renderClose").addEventListener("click", () => {
  $("renderCard").classList.add("hidden");
  for (const id of ["resultVideo", "resultAudio"]) $(id).pause();
});
async function pollExport() {
  clearTimeout(state.exportTimer);
  let j;
  try { j = state.exportJob = await api("GET", `/api/jobs/${state.exportJob.id}`); } catch (err) { $("renderText").textContent = err.message; return; }
  $("renderBar").style.width = `${(j.progress * 100).toFixed(0)}%`;
  const labels = { queued: "Waiting for the server (one heavy job at a time)", running: `${j.stage || "Working"} · ${(j.progress * 100).toFixed(0)}%`,
    failed: `Failed: ${j.error || "unknown error"}`, cancelled: "Cancelled" };
  $("renderText").textContent = labels[j.state] || "";
  $("renderCancel").classList.toggle("hidden", !["queued", "running"].includes(j.state));
  if (j.state === "ready") {
    notify(`${$("renderTitle").textContent} is ready to download`);
    const extra = j.result.actual_mb !== undefined ? ` · ${j.result.actual_mb} MB (target ${j.result.target_mb} MB)` : "";
    return showDelivery(j.result.delivery, extra);
  }
  if (["queued", "running"].includes(j.state)) state.exportTimer = setTimeout(pollExport, 1000);
}
function showDelivery(d, extra = "") {
  state.delivery = { ...d, fetchedAt: Date.now(), extra };
  $("renderProgress").classList.add("hidden");
  $("deliveryBox").classList.remove("hidden");
  const kind = d.media_type.split("/")[0];
  const src = `/api/deliveries/${d.token}/file?inline=1`;
  for (const [id, k] of [["resultVideo", "video"], ["resultImage", "image"], ["resultAudio", "audio"]]) {
    $(id).classList.toggle("hidden", kind !== k);
    if (kind === k) $(id).src = src; else $(id).removeAttribute("src");
  }
  $("downloadBtn").href = `/api/deliveries/${d.token}/file`;
  $("downloadBtn").setAttribute("download", d.filename);
  tickDelivery();
}
$("downloadBtn").addEventListener("click", () => {
  setTimeout(async () => {
    try { const d = await api("GET", `/api/deliveries/${state.delivery.token}`); state.delivery = { ...state.delivery, ...d, fetchedAt: Date.now() }; } catch (_) { /* expired */ }
  }, 1500);
});
function tickDelivery() {
  clearTimeout(state.tickTimer);
  const d = state.delivery;
  if (!d) return;
  const left = d.expires_at - d.server_time - (Date.now() - d.fetchedAt) / 1000;
  const mb = (d.size / 1048576).toFixed(1);
  if (left <= 0) {
    $("deliveryText").textContent = "This export has expired and was deleted. Run it again to get a new file.";
    $("downloadBtn").classList.add("hidden");
    return;
  }
  $("downloadBtn").classList.remove("hidden");
  const mins = Math.floor(left / 60), secs = Math.floor(left % 60);
  const clock = `${mins}:${String(secs).padStart(2, "0")}`;
  $("deliveryText").textContent = (d.first_download_at
    ? `${mb} MB · re-download available for ${clock}`
    : `${mb} MB · start the download within ${clock} or it is deleted`) + (d.extra || "");
  state.tickTimer = setTimeout(tickDelivery, 1000);
}

// ------------------------------------------------------------------ settings
$("settingsBtn").addEventListener("click", async () => {
  setError("settingsError");
  try { state.prefs = await api("GET", "/api/preferences"); } catch (err) { return setError("settingsError", err.message); }
  const p = state.prefs;
  $("sRatio").value = p.output.ratio; $("sRes").value = String(p.output.resolution); $("sCap").value = p.caption_style.preset;
  $("sLang").value = p.language || ""; $("sWm").value = p.watermark ? p.watermark.text : ""; $("sHook").checked = p.hook_title;
  $("settingsDialog").showModal();
});
$("settingsSave").addEventListener("click", async () => {
  setError("settingsError");
  const p = structuredClone(state.prefs);
  p.output.ratio = $("sRatio").value; p.output.resolution = parseInt($("sRes").value, 10);
  p.caption_style.preset = $("sCap").value; p.hook_title = $("sHook").checked;
  const lang = $("sLang").value.trim().toLowerCase(); p.language = lang || null;
  const wm = $("sWm").value.trim(); p.watermark = wm ? { text: wm, position: "bottom_right", opacity: 0.6 } : null;
  p.discovery.count = parseInt($("dCount").value, 10); p.discovery.mode = state.mode;
  try { state.prefs = await api("PUT", "/api/preferences", p); $("settingsDialog").close(); }
  catch (err) { setError("settingsError", err.message); }
});
$("prefsExport").addEventListener("click", () => {
  const blob = new Blob([JSON.stringify(state.prefs, null, 2)], { type: "application/json" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob); a.download = "clipstudio-settings.json"; a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 2000);
});
$("prefsImport").addEventListener("change", async () => {
  const f = $("prefsImport").files[0];
  if (!f) return;
  setError("settingsError");
  try {
    state.prefs = await api("PUT", "/api/preferences", JSON.parse(await f.text()));
    $("settingsDialog").close();
  } catch (err) { setError("settingsError", `Could not restore: ${err.message}`); }
  $("prefsImport").value = "";
});

boot().catch((err) => { show("login"); setError("loginError", err.message); });
