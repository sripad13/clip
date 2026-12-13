"use strict";
// ClipStudio client. Plain JS, no build step. All user text goes through
// textContent; every plan change is sent as whitelisted operations.

const $ = (id) => document.getElementById(id);
const SID_KEY = "clipstudio.session";
const state = { sid: null, config: null, plan: null, version: 0, canUndo: false, canRedo: false,
  job: null, delivery: null, pollTimer: null, heartbeatTimer: null, xhr: null };

// ------------------------------------------------------------------ helpers
async function api(method, path, body) {
  const opts = { method, credentials: "same-origin", headers: { "x-clipstudio": "1" } };
  if (body !== undefined) { opts.headers["content-type"] = "application/json"; opts.body = JSON.stringify(body); }
  const res = await fetch(path, opts);
  let data = null;
  try { data = await res.json(); } catch (_) { /* empty */ }
  if (res.status === 401 && path !== "/api/login") { show("login"); throw new Error("Please sign in again."); }
  if (!res.ok) throw new Error((data && data.detail) || `Request failed (${res.status})`);
  return data;
}
function fmt(t) {
  if (!isFinite(t) || t < 0) t = 0;
  const m = Math.floor(t / 60), s = t - m * 60;
  return `${m}:${s.toFixed(1).padStart(4, "0")}`;
}
function num(id, fallback = 0) { const v = parseFloat($(id).value); return isFinite(v) ? v : fallback; }
function setError(id, msg) { $(id).textContent = msg || ""; }
function show(view) {
  for (const v of ["login", "home", "editor"]) $(v + "View").classList.toggle("hidden", v !== view);
  $("actionBar").classList.toggle("hidden", view !== "editor");
  $("logoutBtn").classList.toggle("hidden", view === "login");
}

// ------------------------------------------------------------------ boot / auth
async function boot() {
  const me = await api("GET", "/api/me");
  if (!me.authenticated) return show("login");
  state.config = await api("GET", "/api/config");
  $("graceText").textContent = `${Math.round(state.config.recovery_grace_seconds / 60)} minutes`;
  $("limitsText").textContent = `MP4, MOV, M4V, WebM or MKV · up to ${state.config.max_upload_mb} MB · ` +
    `${Math.round(state.config.max_source_seconds / 60)} min`;
  const saved = localStorage.getItem(SID_KEY);
  if (saved) {
    try {
      const s = await api("GET", `/api/sessions/${saved}`);
      state.sid = s.id;
      startHeartbeat();
      if (s.has_source) return openEditor();
    } catch (_) { localStorage.removeItem(SID_KEY); }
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
function startHeartbeat() {
  localStorage.setItem(SID_KEY, state.sid);
  clearInterval(state.heartbeatTimer);
  state.heartbeatTimer = setInterval(() => {
    if (state.sid) api("POST", `/api/sessions/${state.sid}/heartbeat`).catch(() => {});
  }, 30000);
}
window.addEventListener("beforeunload", (e) => {
  if (state.sid && state.plan) { e.preventDefault(); e.returnValue = ""; }
});
$("endBtn").addEventListener("click", async () => {
  if (!confirm("End this session? The uploaded video and edits are deleted now. Finished exports stay downloadable until they expire.")) return;
  try { await api("DELETE", `/api/sessions/${state.sid}`); } catch (_) { /* already gone */ }
  localStorage.removeItem(SID_KEY);
  clearInterval(state.heartbeatTimer);
  Object.assign(state, { sid: null, plan: null });
  $("video").removeAttribute("src"); $("video").load();
  $("renderCard").classList.add("hidden");
  show("home");
});

// ------------------------------------------------------------------ upload
$("fileInput").addEventListener("change", async () => {
  const file = $("fileInput").files[0];
  if (!file) return;
  setError("homeError");
  if (file.size > state.config.max_upload_mb * 1024 * 1024) {
    $("fileInput").value = "";
    return setError("homeError", `That file is larger than ${state.config.max_upload_mb} MB.`);
  }
  try {
    if (!state.sid) { state.sid = (await api("POST", "/api/sessions")).id; startHeartbeat(); }
    await uploadFile(file);
    await openEditor();
  } catch (err) { setError("homeError", err.message); }
  $("fileInput").value = "";
});
// Chunked, resumable upload: each request stays far below proxy body limits,
// and a dropped connection resumes from the server's received offset.
async function uploadFile(file) {
  state.uploadAborted = false;
  const base = `/api/sessions/${state.sid}/upload`;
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
        offset = (await api("GET", base)).received; // resume where the server is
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

// ------------------------------------------------------------------ editor
async function openEditor() {
  const data = await api("GET", `/api/sessions/${state.sid}/plan`);
  const video = $("video");
  video.src = `/api/sessions/${state.sid}/source`;
  applyPayload(data);
  show("editor");
  video.addEventListener("loadedmetadata", () => { video.currentTime = clips()[0].source_in; }, { once: true });
}

function applyPayload(data) {
  state.plan = data.plan; state.version = data.version;
  state.canUndo = data.can_undo; state.canRedo = data.can_redo;
  renderControls();
}

async function change(ops, label) {
  setError("editorError");
  try {
    applyPayload(await api("POST", `/api/sessions/${state.sid}/plan/ops`, { base_version: state.version, ops, label: label || "" }));
  } catch (err) { setError("editorError", err.message); }
}
$("undoBtn").addEventListener("click", async () => {
  try { applyPayload(await api("POST", `/api/sessions/${state.sid}/plan/undo`)); } catch (err) { setError("editorError", err.message); }
});
$("redoBtn").addEventListener("click", async () => {
  try { applyPayload(await api("POST", `/api/sessions/${state.sid}/plan/redo`)); } catch (err) { setError("editorError", err.message); }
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
  const last = clips()[clips().length - 1];
  return last.source_out;
}

function renderControls() {
  const p = state.plan;
  $("versionBadge").textContent = `v${state.version}`;
  $("undoBtn").disabled = !state.canUndo;
  $("redoBtn").disabled = !state.canRedo;
  $("renderBtn").textContent = `Render v${state.version}`;
  $("durationText").textContent = `${fmt(editDuration())} · ${p.output.ratio} · ${p.output.resolution}p`;
  $("sourceInfo").textContent = `${fmt(p.source.duration)} · ${p.source.width}×${p.source.height}${p.source.has_audio ? "" : " · no audio"}`;

  const first = clips()[0];
  $("inInput").value = first.source_in.toFixed(2);
  $("outInput").value = first.source_out.toFixed(2);

  const ct = p.tracks.captions[0];
  $("capPreset").value = ct.style.preset; $("capPosition").value = ct.style.position; $("capSize").value = ct.style.size;
  renderItemList("capList", ct.items, "caption");
  renderItemList("titleList", p.tracks.motion[0].items, "title");

  const a = p.tracks.audio[0];
  $("gain").value = a.gain_db; $("gainText").textContent = `${a.gain_db} dB`;
  $("mute").checked = a.mute; $("fadeIn").value = a.fade_in; $("fadeOut").value = a.fade_out;

  const kf = p.tracks.camera[0].keyframes[0];
  $("ratio").value = p.output.ratio; $("resolution").value = String(p.output.resolution); $("fit").value = p.output.fit;
  $("centerX").value = Math.round(kf.center_x * 100); $("centerXText").textContent = `${Math.round(kf.center_x * 100)}%`;
  $("zoom").value = Math.round(kf.zoom * 100); $("zoomText").textContent = `${kf.zoom.toFixed(1)}×`;

  layoutFrame();
  renderTimeline();
  updateOverlays();
}

function renderItemList(listId, items, kind) {
  const list = $(listId);
  list.replaceChildren();
  for (const item of items) {
    const li = document.createElement("li");
    const text = document.createElement(kind === "caption" ? "textarea" : "input");
    text.value = item.text; text.maxLength = kind === "caption" ? 200 : 120;
    if (kind === "caption") text.rows = 2;
    text.setAttribute("aria-label", `${kind} text`);
    const row = document.createElement("div"); row.className = "item-row";
    const mk = (labelText, value) => {
      const wrap = document.createElement("div");
      const l = document.createElement("label"); l.textContent = labelText;
      const inp = document.createElement("input"); inp.type = "number"; inp.step = "0.1"; inp.min = "0"; inp.value = value.toFixed(2);
      inp.inputMode = "decimal"; l.appendChild(inp); wrap.appendChild(l); return [wrap, inp];
    };
    const [sw, start] = mk("Start", item.start);
    const [ew, end] = mk("End", item.end);
    const del = document.createElement("button"); del.type = "button"; del.textContent = "Delete";
    row.append(sw, ew, del);
    const save = document.createElement("button"); save.type = "button"; save.textContent = "Save changes";
    save.addEventListener("click", () => {
      if (kind === "caption") {
        change([{ op: "update_caption", caption_id: item.id, text: text.value, start: parseFloat(start.value), end: parseFloat(end.value) }]);
      } else { // titles: replace (remove + add keeps the op list small)
        change([{ op: "remove_motion", item_id: item.id },
          { op: "add_title", text: text.value, start: parseFloat(start.value), end: parseFloat(end.value), position: item.position }]);
      }
    });
    del.addEventListener("click", () => change([kind === "caption"
      ? { op: "remove_caption", caption_id: item.id } : { op: "remove_motion", item_id: item.id }]));
    li.append(text, row, save);
    list.appendChild(li);
  }
}

// ------------------------------------------------------------------ preview
function layoutFrame() {
  const p = state.plan, frame = $("frame"), video = $("video");
  const ratio = p.output.ratio === "source" ? `${p.source.width} / ${p.source.height}` : p.output.ratio.replace(":", " / ");
  frame.style.aspectRatio = ratio;
  frame.classList.toggle("pad", p.output.fit === "pad");
  const kf = p.tracks.camera[0].keyframes[0];
  video.style.objectPosition = `${kf.center_x * 100}% ${kf.center_y * 100}%`;
  video.style.transform = p.output.fit === "crop" && kf.zoom > 1 ? `scale(${kf.zoom})` : "";
  video.style.transformOrigin = `${kf.center_x * 100}% ${kf.center_y * 100}%`;
}

function currentEditTime() {
  const t = sourceToEdit($("video").currentTime);
  return t === null ? 0 : t;
}

function updateOverlays() {
  if (!state.plan) return;
  const t = currentEditTime();
  const ct = state.plan.tracks.captions[0];
  const cap = ct.items.find((c) => t >= c.start && t < c.end);
  const co = $("captionOverlay");
  co.className = `overlay caption-overlay pos-${ct.style.position} size-${ct.style.size} preset-${ct.style.preset}`;
  co.replaceChildren();
  if (cap) { const s = document.createElement("span"); s.textContent = cap.text; co.appendChild(s); }
  const title = state.plan.tracks.motion[0].items.find((m) => t >= m.start && t < m.end);
  const to = $("titleOverlay");
  to.className = `overlay title-overlay pos-${title ? title.position : "top"}`;
  to.replaceChildren();
  if (title) { const s = document.createElement("span"); s.textContent = title.text; to.appendChild(s); }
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
    const row = document.createElement("div"); row.className = "lane";
    const n = document.createElement("span"); n.className = "lane-name"; n.textContent = name;
    const track = document.createElement("div"); track.className = "lane-track";
    for (const [start, end, cls, label] of chips) {
      const c = document.createElement("div"); c.className = `chip ${cls}`;
      c.style.left = `${100 * start / d}%`; c.style.width = `${Math.max(0.6, 100 * (Math.min(end, d) - start) / d)}%`;
      c.textContent = label || ""; c.title = label || "";
      track.appendChild(c);
    }
    row.append(n, track); tl.appendChild(row);
  };
  let acc = 0;
  lane("Video", clips().map((c) => { const s = acc; acc += c.source_out - c.source_in; return [s, acc, "video", `${fmt(c.source_in)}–${fmt(c.source_out)}`]; }));
  lane("Captions", p.tracks.captions[0].items.filter((c) => c.start < d).map((c) => [c.start, c.end, "caption", c.text]));
  lane("Motion", p.tracks.motion[0].items.filter((m) => m.start < d).map((m) => [m.start, m.end, "motion", m.text]));
  const a = p.tracks.audio[0];
  lane("Audio", p.source.has_audio ? [[0, d, `audio${a.mute ? " muted" : ""}`, a.mute ? "muted" : `${a.gain_db} dB`]] : []);
  const kf = p.tracks.camera[0].keyframes[0];
  lane("Camera", [[0, d, "camera", `${p.output.fit} · x ${Math.round(kf.center_x * 100)}% · ${kf.zoom.toFixed(1)}×`]]);
  const ph = document.createElement("div"); ph.className = "playhead playhead-all"; tl.appendChild(ph);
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

// ------------------------------------------------------------------ tools
document.querySelectorAll(".tabs button").forEach((b) => b.addEventListener("click", () => {
  document.querySelectorAll(".tabs button").forEach((x) => x.setAttribute("aria-selected", String(x === b)));
  document.querySelectorAll(".panel").forEach((p) => p.classList.toggle("hidden", p.dataset.panel !== b.dataset.tab));
}));

$("setInBtn").addEventListener("click", () => { $("inInput").value = video.currentTime.toFixed(2); });
$("setOutBtn").addEventListener("click", () => { $("outInput").value = video.currentTime.toFixed(2); });
$("applyTrimBtn").addEventListener("click", () => {
  const first = clips()[0];
  change([{ op: "set_clip_range", clip_id: first.id, source_in: num("inInput"), source_out: num("outInput") }], "Trim");
});

for (const id of ["capPreset", "capPosition", "capSize"]) {
  $(id).addEventListener("change", () => change([{ op: "set_caption_style",
    preset: $("capPreset").value, position: $("capPosition").value, size: $("capSize").value }], "Caption style"));
}
$("addCapBtn").addEventListener("click", () => {
  const text = $("capText").value.trim();
  if (!text) return setError("editorError", "Type the caption text first.");
  const start = Math.min(currentEditTime(), Math.max(0, editDuration() - 0.2));
  const end = Math.min(editDuration(), start + Math.max(0.2, num("capDur", 2)));
  change([{ op: "add_caption", start: +start.toFixed(3), end: +end.toFixed(3), text }], "Add caption")
    .then(() => { if (!$("editorError").textContent) $("capText").value = ""; });
});
$("addTitleBtn").addEventListener("click", () => {
  const text = $("titleText").value.trim();
  if (!text) return setError("editorError", "Type the title first.");
  const start = Math.min(currentEditTime(), Math.max(0, editDuration() - 0.2));
  const end = Math.min(editDuration(), start + Math.max(0.2, num("titleDur", 3)));
  change([{ op: "add_title", text, start: +start.toFixed(3), end: +end.toFixed(3), position: $("titlePos").value }], "Add title")
    .then(() => { if (!$("editorError").textContent) $("titleText").value = ""; });
});

$("gain").addEventListener("input", () => { $("gainText").textContent = `${$("gain").value} dB`; });
$("applySoundBtn").addEventListener("click", () => change([{ op: "set_audio", gain_db: num("gain"),
  mute: $("mute").checked, fade_in: num("fadeIn"), fade_out: num("fadeOut") }], "Sound"));

$("centerX").addEventListener("input", () => { $("centerXText").textContent = `${$("centerX").value}%`; });
$("zoom").addEventListener("input", () => { $("zoomText").textContent = `${(num("zoom", 100) / 100).toFixed(1)}×`; });
$("applyFrameBtn").addEventListener("click", () => change([
  { op: "set_output", ratio: $("ratio").value, resolution: parseInt($("resolution").value, 10), fit: $("fit").value },
  { op: "set_camera", keyframes: [{ time: 0, center_x: num("centerX", 50) / 100, center_y: 0.5, zoom: num("zoom", 100) / 100 }] },
], "Framing"));

// ------------------------------------------------------------------ render & delivery
$("renderBtn").addEventListener("click", async () => {
  setError("editorError");
  try {
    state.job = await api("POST", `/api/sessions/${state.sid}/render`, { version: state.version });
    $("renderCard").classList.remove("hidden");
    $("renderProgress").classList.remove("hidden");
    $("deliveryBox").classList.add("hidden");
    $("renderCard").scrollIntoView({ behavior: "smooth", block: "start" });
    pollJob();
  } catch (err) { setError("editorError", err.message); }
});
$("renderCancel").addEventListener("click", () => state.job && api("POST", `/api/jobs/${state.job.id}/cancel`).catch(() => {}));

async function pollJob() {
  clearTimeout(state.pollTimer);
  try { state.job = await api("GET", `/api/jobs/${state.job.id}`); } catch (err) { $("renderText").textContent = err.message; return; }
  const j = state.job;
  $("renderBar").style.width = `${(j.progress * 100).toFixed(0)}%`;
  const labels = { queued: "Waiting for the renderer (one render at a time)", rendering: `Rendering v${j.version} · ${(j.progress * 100).toFixed(0)}%`,
    failed: `Render failed: ${j.error || "unknown error"}`, cancelled: "Render cancelled" };
  $("renderText").textContent = labels[j.state] || "";
  $("renderCancel").classList.toggle("hidden", !["queued", "rendering"].includes(j.state));
  if (j.state === "ready") return showDelivery(j.delivery);
  if (["queued", "rendering"].includes(j.state)) state.pollTimer = setTimeout(pollJob, 1000);
}

function showDelivery(d) {
  state.delivery = { ...d, fetchedAt: Date.now() };
  $("renderProgress").classList.add("hidden");
  $("deliveryBox").classList.remove("hidden");
  $("resultVideo").src = `/api/deliveries/${d.token}/file?inline=1`;
  $("downloadBtn").href = `/api/deliveries/${d.token}/file`;
  $("downloadBtn").setAttribute("download", d.filename);
  tickDelivery();
}
$("downloadBtn").addEventListener("click", () => {
  setTimeout(async () => {
    try { const d = await api("GET", `/api/deliveries/${state.delivery.token}`); state.delivery = { ...d, fetchedAt: Date.now() }; } catch (_) { /* expired */ }
  }, 1500);
});
function tickDelivery() {
  clearTimeout(state.tickTimer);
  const d = state.delivery;
  if (!d) return;
  const left = d.expires_at - d.server_time - (Date.now() - d.fetchedAt) / 1000;
  const mb = (d.size / 1048576).toFixed(1);
  if (left <= 0) {
    $("deliveryText").textContent = "This export has expired and was deleted. Render again to get a new file.";
    $("downloadBtn").classList.add("hidden");
    return;
  }
  $("downloadBtn").classList.remove("hidden");
  const mins = Math.floor(left / 60), secs = Math.floor(left % 60);
  $("deliveryText").textContent = d.first_download_at
    ? `${mb} MB · re-download available for ${mins}:${String(secs).padStart(2, "0")}`
    : `${mb} MB · start the download within ${mins}:${String(secs).padStart(2, "0")} or it is deleted`;
  state.tickTimer = setTimeout(tickDelivery, 1000);
}

boot().catch((err) => { show("login"); setError("loginError", err.message); });
