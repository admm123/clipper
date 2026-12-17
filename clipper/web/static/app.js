// Clipper UI ("Creator"): hash-routed pages: Home, Job, Review, Editor, Exports, Settings.
// Vanilla JS, no build step. Talks to the FastAPI backend in clipper/web/app.py.
"use strict";

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
let PIPELINE = [];
let SYS = null;
let JOBS = [];
let CAP_STYLES = null;
let pollTimer = null;

async function api(path, opts = {}) {
  const res = await fetch(path, { headers: { "Content-Type": "application/json" }, ...opts });
  if (!res.ok) {
    let detail = res.statusText;
    try { const d = (await res.json()).detail; detail = typeof d === "string" ? d : (d?.message || detail); } catch {}
    throw new Error(detail);
  }
  return res.status === 204 ? null : res.json();
}

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
function fmtDur(s) {
  s = Math.max(0, Math.floor(s || 0));
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), sec = s % 60;
  return `${h}:${String(m).padStart(2, "0")}:${String(sec).padStart(2, "0")}`;
}
function fmtTenth(s) { return fmtDur(s) + "." + (Math.floor(((s % 1) + 1e-6) * 10) % 10); }
function plural(n, one, many = one + "s") { return `${n} ${n === 1 ? one : many}`; }

function toast(msg, kind = "") {
  const t = document.createElement("div");
  t.className = "toast " + kind;
  t.textContent = msg;
  $("#toasts").append(t);
  setTimeout(() => { t.style.transition = "opacity .3s"; t.style.opacity = "0"; setTimeout(() => t.remove(), 300); },
             kind === "bad" ? 7000 : 3500);
}

function confirmBox(text, okLabel = "OK", danger = false) {
  const d = $("#confirm-dialog");
  $("#cf-text").textContent = text;
  const yes = $("#cf-yes");
  yes.textContent = okLabel;
  yes.style.background = danger ? "var(--danger)" : "";
  d.showModal();
  return new Promise(resolve => {
    const done = (v) => { d.close(); yes.onclick = null; $("#cf-no").onclick = null; resolve(v); };
    yes.onclick = () => done(true);
    $("#cf-no").onclick = () => done(false);
    d.oncancel = () => done(false);
  });
}

async function act(fn, okMsg) {
  try { await fn(); if (okMsg) toast(okMsg, "ok"); } catch (e) { toast(e.message, "bad"); }
  refreshJobs();
}

const STATUS_TEXT = { queued: "Queued", running: "Running", done: "Done", failed: "Failed", blocked: "Paused", cancelled: "Cancelled" };
const STATUS_LABEL = { candidate: "New", approved: "Approved", rejected: "Rejected" };
const LAYOUTS = [["blur", "Blur"], ["split", "Split"], ["face", "Face"], ["crop", "Crop"]];
const SIG_LABEL = { chat: "Chat", viewer_clips: "Viewer clips", audio: "Loudness", llm: "AI" };
// validated categorical slots for the dark surface (dataviz validator: all checks pass on #181226)
const SIG_COLOR = { chat: "#338ced", viewer_clips: "#e76624", audio: "#00a888", llm: "#d28e05" };

function whyText(c) {
  const s = Object.entries(c.signals || {}).sort((a, b) => b[1] - a[1])[0];
  if (!s || s[1] < 0.2) return "";
  return { chat: "Chat spike", viewer_clips: "Viewer clips", audio: "Loud moment", llm: "AI pick" }[s[0]] || s[0];
}

function sourceLink(job, t) {
  const m = job.meta || {};
  const url = m.webpage_url;
  if (!url || job.source_type === "file") return null;
  t = Math.max(0, Math.floor(t));
  if (job.platform === "twitch") {
    const h = Math.floor(t / 3600), mi = Math.floor((t % 3600) / 60), s = t % 60;
    return `${url.split("?")[0]}?t=${h}h${mi}m${s}s`;
  }
  if (job.platform === "youtube") return `${url}${url.includes("?") ? "&" : "?"}t=${t}s`;
  return url;
}

function jobProgress(job) {
  const n = job.steps.length || 1;
  let done = 0;
  for (const s of job.steps) done += s.status === "done" ? 1 : s.status === "running" ? (s.progress || 0) : 0;
  return done / n;
}
function currentStep(job) {
  const labels = Object.fromEntries(PIPELINE.map(p => [p.name, p.label]));
  const s = job.steps.find(x => x.status === "running") || job.steps.find(x => x.status === "failed" || x.status === "blocked")
         || job.steps.find(x => x.status !== "done");
  return s ? { ...s, label: labels[s.step] || s.step } : null;
}
const isActive = j => j.status === "queued" || j.status === "running";

// ===========================================================================
// system / rail
// ===========================================================================
async function loadSystem() {
  const info = await api("/api/system");
  SYS = info;
  PIPELINE = info.pipeline;
  const s = info.system;
  const gpu = s.device === "cuda";
  const devText = gpu ? `GPU · ${s.gpu_name || "NVIDIA"}` : "CPU mode";
  const devTitle = `${gpu ? "Using the GPU" : "No NVIDIA GPU found: running on the CPU (slower)"} · encoder ${s.encoder} · ffmpeg ${s.ffmpeg_version || "missing"} · ${s.os}`;
  const rc = $("#rail-device");
  rc.textContent = gpu ? "GPU" : "CPU";
  rc.className = "rail-chip" + (gpu ? " gpu" : "");
  rc.title = devTitle;
  $("#chip-device").innerHTML = `<span class="dot ${gpu ? "on" : ""}"></span>${esc(devText)}`;
  $("#chip-device").title = devTitle;
  const llm = info.llm || {};
  const ai = $("#chip-ai");
  if (!llm.enabled) { ai.innerHTML = `<span class="dot"></span>AI off`; ai.title = "AI scoring is turned off in Settings → AI. Highlights use chat, viewer clips and loudness."; }
  else if (llm.ready) { ai.innerHTML = `<span class="dot on"></span>AI on · ${esc(llm.model)}`; ai.title = "Ollama is running: the AI rates moments and writes titles."; }
  else if (llm.reachable) { ai.innerHTML = `<span class="dot off"></span>AI: model missing`; ai.title = `Ollama runs, but ${llm.model} is not installed. Run: ollama pull ${llm.model}`; }
  else { ai.innerHTML = `<span class="dot off"></span>AI offline`; ai.title = "Ollama is not reachable. Highlights fall back to chat, viewer clips and loudness."; }
  if (info.paths) {
    $("#data-dir").textContent = `Saved in ${info.paths.data_dir}`;
    $("#data-dir").title = "Change it in Settings";
  }
  const box = $("#warnings");
  box.replaceChildren();
  const notes = [...s.warnings];
  if (info.yt_dlp && info.yt_dlp.message) notes.push(info.yt_dlp.message);
  for (const w of notes) {
    const div = document.createElement("div");
    div.className = "banner " + (w.startsWith("ffmpeg") ? "bad" : "info");
    div.textContent = w;
    box.append(div);
  }
}

function updateRail() {
  const waiting = JOBS.reduce((n, j) => n + ((j.clips || {}).candidate || 0), 0);
  const b = $("#nav-waiting");
  b.hidden = !waiting;
  b.textContent = waiting > 99 ? "99+" : waiting;
}

async function refreshJobs() {
  clearTimeout(pollTimer);
  try { JOBS = await api("/api/jobs"); } catch (e) { console.error(e); }
  updateRail();
  if (ROUTE.view === "home") renderHomeJobs();
  if (ROUTE.view === "job" && J) {
    const job = JOBS.find(j => j.id === J.id);
    if (job) updateJobPage(job);
  }
  pollTimer = setTimeout(refreshJobs, JOBS.some(isActive) ? 1000 : 5000);
}

// ===========================================================================
// router
// ===========================================================================
let ROUTE = { view: null, args: [] };
const VIEWS = {};

function parseHash() {
  const parts = location.hash.replace(/^#\/?/, "").split("/").filter(Boolean).map(decodeURIComponent);
  const map = { "": "home", job: "job", review: "review", clip: "editor", exports: "exports", settings: "settings" };
  const view = map[parts[0] || ""] || "home";
  return { view, args: parts.slice(1) };
}

async function route() {
  const next = parseHash();
  const prev = ROUTE;
  if (prev.view && VIEWS[prev.view]?.leave) VIEWS[prev.view].leave(next);
  ROUTE = next;
  for (const s of $$(".view")) s.hidden = s.dataset.view !== next.view;
  const navKey = { editor: "review", job: "home" }[next.view] || next.view;
  for (const a of $$(".nav")) a.classList.toggle("on", a.dataset.nav === navKey);
  if (next.view !== prev.view || next.view !== "editor") $("#app").scrollTop = 0;
  try { await VIEWS[next.view]?.enter(next.args, prev); }
  catch (e) { console.error(e); toast(e.message, "bad"); }
}

function go(hash) {
  if (location.hash === hash) route(); else location.hash = hash;
}

// ===========================================================================
// HOME
// ===========================================================================
let HOME_SIG = "";

VIEWS.home = {
  enter() { renderHomeJobs(); loadHomeClips(); },
  leave() { $$("#top-grid video, #waiting-stack video").forEach(v => v.pause()); },
};

// thumbnails that 404ed, keyed by job id -> pipeline state; retried when the job moves on
const THUMB_FAIL = new Map();
const thumbKey = job => job.steps.map(s => s.status[0]).join("");
function jobThumb(job) {
  return `/api/jobs/${encodeURIComponent(job.id)}/thumb?s=${thumbKey(job)}`;
}
function thumbImg(img, job, onFail) {
  if (THUMB_FAIL.get(job.id) === thumbKey(job)) { onFail(img); return; }
  img.onerror = () => { THUMB_FAIL.set(job.id, thumbKey(job)); onFail(img); };
  img.src = jobThumb(job);
}

function renderHomeJobs() {
  const running = JOBS.filter(isActive);
  $("#running-jobs").replaceChildren(...running.map(job => {
    const a = document.createElement("a");
    a.className = "run-card";
    a.href = `#/job/${encodeURIComponent(job.id)}`;
    const st = currentStep(job);
    const pct = Math.round(jobProgress(job) * 100);
    a.innerHTML = `<img alt="">
      <div class="run-main"><b></b><div class="bar"><i style="width:${pct}%"></i></div></div>
      <div class="run-side"><div class="pct">${pct}%</div><div class="what"></div></div>`;
    thumbImg($("img", a), job, img => img.replaceWith(Object.assign(document.createElement("div"), { className: "ph" })));
    $("b", a).textContent = job.title || job.source;
    $(".what", a).textContent = job.status === "queued" ? "Waiting to start" : st ? `${st.label}${st.message ? " · " + st.message : ""}` : "";
    return a;
  }));

  $("#empty").hidden = JOBS.length > 0;
  $("#jobs").replaceChildren(...JOBS.map(job => {
    const a = document.createElement("a");
    a.className = "job-card lift";
    a.href = `#/job/${encodeURIComponent(job.id)}`;
    const m = job.meta || {};
    const c = job.clips || {};
    const bits = [];
    if (m.streamer) bits.push(m.streamer);
    if (m.date) bits.push(new Date(m.date).toLocaleDateString());
    if (m.duration) bits.push(fmtDur(m.duration));
    a.innerHTML = `<div class="th"><img alt="" loading="lazy">
        <span class="plat ${esc(job.platform || "")}">${esc(job.platform || "?")}</span>
        <span class="pill ${esc(job.status)}">${esc(STATUS_TEXT[job.status] || job.status)}</span>
        ${isActive(job) ? `<div class="bar"><i style="width:${Math.round(jobProgress(job) * 100)}%"></i></div>` : ""}</div>
      <div class="bd"><div class="tt"></div><div class="mm"></div>
        <div class="counts">
          ${c.candidate ? `<span class="cnt new">${c.candidate} to review</span>` : ""}
          ${c.approved ? `<span class="cnt ok">${c.approved} approved</span>` : ""}
          ${c.rejected ? `<span class="cnt">${c.rejected} rejected</span>` : ""}
        </div></div>`;
    thumbImg($("img", a), job, img => img.remove());
    $(".tt", a).textContent = job.title || job.source;
    $(".mm", a).textContent = bits.join(" · ");
    return a;
  }));

  // clips appear or change status: reload the review card and top moments
  const sig = JOBS.map(j => `${j.id}:${JSON.stringify(j.clips || {})}:${j.steps.map(s => s.status[0]).join("")}`).join("|");
  if (sig !== HOME_SIG) { HOME_SIG = sig; loadHomeClips(); }
}

function clipThumbVideo(c, t = 1) {
  if (!c.preview) return `<div class="ph">${esc(c.title)}</div>`;
  return `<video src="${esc(c.preview)}#t=${t}" preload="metadata" muted playsinline loop></video>`;
}

async function loadHomeClips() {
  let waiting = [];
  try { waiting = await api("/api/clips?status=candidate&limit=300"); } catch { return; }
  const n = waiting.length;
  const card = $("#waiting-card");
  card.classList.toggle("none", !n);
  $("#waiting-n").textContent = n ? plural(n, "clip") : "No clips";
  card.querySelector(".wc-title").lastChild.textContent = n ? "waiting for you" : "waiting right now";
  const withPrev = waiting.filter(c => c.preview).slice(0, 2);
  $("#waiting-stack").innerHTML = withPrev.reverse().map(c => clipThumbVideo(c, 2)).join("");
  card.href = n ? "#/review" : "#/";

  const top = waiting.slice(0, 6);
  $("#top-block").hidden = !top.length;
  $("#top-grid").replaceChildren(...top.map((c, i) => {
    const a = document.createElement("a");
    a.className = "moment lift";
    a.href = `#/review/all/${c.id}`;
    const best = waiting[0]?.score || 1;
    a.innerHTML = `${clipThumbVideo(c)}<span class="rank">#${i + 1}</span>
      <div class="foot"><div class="t"></div><div class="src"></div>
      <div class="score"><i style="width:${Math.round((c.score / best) * 100)}%"></i></div></div>`;
    $(".t", a).textContent = c.title;
    $(".src", a).textContent = c.job?.title || "";
    const v = $("video", a);
    if (v) { a.onmouseenter = () => v.play().catch(() => {}); a.onmouseleave = () => v.pause(); }
    return a;
  }));
}

function setupHome() {
  const form = $("#new-job-form");
  const err = $("#form-error");
  $("#range-toggle").onclick = () => { $("#range-box").hidden = !$("#range-box").hidden; };
  $("#data-dir").onclick = () => go("#/settings");
  form.onsubmit = async (ev) => {
    ev.preventDefault();
    err.hidden = true;
    const src = $("#source").value.trim();
    if (!src) { err.textContent = "Paste a link, or drop a video file here."; err.hidden = false; return; }
    await createJob(src);
  };
  $("#file-input").onchange = (ev) => { const f = ev.target.files[0]; if (f) uploadAndStart(f); ev.target.value = ""; };
  // drag & drop anywhere on the home page
  let depth = 0;
  const home = $('[data-view="home"]');
  home.addEventListener("dragenter", (e) => { if (e.dataTransfer?.types.includes("Files")) { depth++; form.classList.add("drag"); e.preventDefault(); } });
  home.addEventListener("dragover", (e) => { if (e.dataTransfer?.types.includes("Files")) e.preventDefault(); });
  home.addEventListener("dragleave", () => { if (--depth <= 0) { depth = 0; form.classList.remove("drag"); } });
  home.addEventListener("drop", (e) => {
    e.preventDefault(); depth = 0; form.classList.remove("drag");
    const f = e.dataTransfer?.files?.[0];
    if (f) uploadAndStart(f);
  });
}

async function createJob(source) {
  const err = $("#form-error");
  const btn = $("#find-btn");
  btn.disabled = true;
  try {
    const job = await api("/api/jobs", { method: "POST", body: JSON.stringify({
      source, start: $("#range-start").value || null, end: $("#range-end").value || null }) });
    $("#source").value = ""; $("#range-start").value = ""; $("#range-end").value = "";
    toast("Started. Clipper is fetching the stream.", "ok");
    await refreshJobs();
    if (job?.id) go(`#/job/${encodeURIComponent(job.id)}`);
  } catch (e) {
    err.textContent = e.message;
    err.hidden = false;
  } finally { btn.disabled = false; }
}

function uploadAndStart(file) {
  const box = $("#upload-progress"), err = $("#form-error");
  err.hidden = true;
  box.hidden = false;
  const bar = $(".bar > i", box), txt = $("span", box);
  const xhr = new XMLHttpRequest();
  xhr.open("PUT", `/api/upload?name=${encodeURIComponent(file.name)}`);
  xhr.upload.onprogress = (e) => {
    if (!e.lengthComputable) return;
    bar.style.width = `${(e.loaded / e.total) * 100}%`;
    txt.textContent = `Copying ${file.name}: ${Math.round((e.loaded / e.total) * 100)}% of ${(e.total / 1e9).toFixed(2)} GB`;
  };
  xhr.onload = async () => {
    box.hidden = true;
    if (xhr.status >= 300) {
      let msg = xhr.statusText;
      try { msg = JSON.parse(xhr.responseText).detail || msg; } catch {}
      err.textContent = msg; err.hidden = false; return;
    }
    await createJob(JSON.parse(xhr.responseText).path);
  };
  xhr.onerror = () => { box.hidden = true; err.textContent = "Upload failed. You can also paste the file's path."; err.hidden = false; };
  txt.textContent = `Copying ${file.name}…`;
  bar.style.width = "0";
  xhr.send(file);
}

// ===========================================================================
// JOB PAGE
// ===========================================================================
let J = null;   // {id, job, hl, sig, sel, filter, tab, trLoaded}

VIEWS.job = {
  async enter(args) {
    const id = args[0];
    const tab = args[1] || (J?.id === id ? J.tab : "clips");
    if (!J || J.id !== id) {
      J = { id, job: null, hl: null, sig: "", sel: 0, filter: "all", tab, trLoaded: false };
      $("#clip-grid").replaceChildren();
      $("#tl-list").replaceChildren();
      $("#tr-list").replaceChildren();
      $("#jb-log").textContent = "";
      $("#jb-export-done").hidden = true;
      for (const b of $$("#clip-filter button")) b.classList.toggle("on", b.dataset.f === "all");
    }
    let job = JOBS.find(j => j.id === id);
    if (!job) { try { job = await api(`/api/jobs/${encodeURIComponent(id)}`); } catch { toast("That job no longer exists.", "bad"); go("#/"); return; } }
    J.sig = "";
    updateJobPage(job);
    showTab(tab);
    pollJobExport();
  },
  leave(next) {
    $$("#clip-grid video").forEach(v => v.pause());
    for (const id of ["#hl-audio", "#tr-audio"]) $(id).pause();
    clearTimeout(J?.logTimer);
    if (next.view !== "editor" && next.view !== "review") { /* keep J so coming back is instant */ }
  },
};

function updateJobPage(job) {
  J.job = job;
  const m = job.meta || {};
  $("#jb-title").textContent = job.title || job.source;
  const plat = $("#jb-platform");
  plat.textContent = job.platform || "?";
  plat.className = `plat ${job.platform || ""}`;
  const st = $("#jb-status");
  st.textContent = STATUS_TEXT[job.status] || job.status;
  st.className = `pill ${job.status}`;
  const bits = [];
  if (m.streamer) bits.push(m.streamer);
  if (m.date) bits.push(new Date(m.date).toLocaleDateString());
  if (m.duration) bits.push(fmtDur(m.duration));
  const o = job.options || {};
  if (o.start != null || o.end != null) bits.push(`range ${fmtDur(o.start || 0)}–${o.end != null ? fmtDur(o.end) : "end"}`);
  if (m.chat_messages != null) bits.push(`${m.chat_messages.toLocaleString()} chat messages`);
  if (m.viewer_clips != null && job.platform === "twitch") bits.push(`${m.viewer_clips} viewer clips`);
  $("#jb-meta").textContent = bits.join(" · ");

  const active = isActive(job);
  $("#jb-resume").hidden = active || job.status === "done";
  $("#jb-cancel").hidden = !active;
  $("#jb-delete").hidden = active;
  const vod = sourceLink(job, (m.audio_offset || 0));
  $("#jb-vod").hidden = !vod;
  if (vod) $("#jb-vod").href = vod;
  const counts = job.clips || {};
  const nClips = (counts.candidate || 0) + (counts.approved || 0) + (counts.rejected || 0);
  $("#jb-review").hidden = !nClips;
  $("#jb-review").href = `#/review/${encodeURIComponent(job.id)}`;
  $("#jb-review").textContent = counts.candidate ? `Review ${plural(counts.candidate, "clip")}` : "Review clips";
  $("#jb-nclips").textContent = nClips || "";

  // pipeline
  const labels = Object.fromEntries(PIPELINE.map(p => [p.name, p.label]));
  $("#jb-steps").replaceChildren(...job.steps.map((s, i) => {
    const li = document.createElement("li");
    li.className = `pstep ${s.status}`;
    const pct = Math.round((s.status === "done" ? 1 : s.progress || 0) * 100);
    li.innerHTML = `<div class="nm"><span class="num">${s.status === "done" ? "✓" : s.status === "failed" ? "!" : i + 1}</span><span></span></div>
      <div class="msg"></div><div class="bar"><i style="width:${pct}%"></i></div>`;
    $(".nm span:last-child", li).textContent = labels[s.step] || s.step;
    const msg = s.message || (s.status === "running" ? `${pct}%` : s.status === "pending" ? "Waiting" : "");
    $(".msg", li).textContent = msg;
    $(".msg", li).title = msg;
    if (!active && (s.status === "done" || s.status === "failed")) {
      const b = document.createElement("button");
      b.className = "rerun";
      b.textContent = "↻";
      b.title = `Run “${labels[s.step] || s.step}” again, and everything after it`;
      b.onclick = async () => {
        if (await confirmBox(`Run “${labels[s.step] || s.step}” and the steps after it again?`, "Rerun"))
          act(() => api(`/api/jobs/${job.id}/rerun/${s.step}`, { method: "POST" }), "Rerunning");
      };
      li.append(b);
    }
    return li;
  }));

  // error + warnings
  const alerts = [];
  if (job.error) alerts.push(`<div class="banner ${job.status === "blocked" ? "warn" : "bad"}">${esc(job.error)}</div>`);
  for (const w of m.warnings || []) alerts.push(`<div class="banner warn">${esc(w)}</div>`);
  $("#jb-alert").innerHTML = alerts.join("");

  // reload clips when the pipeline moves past scoring / rendering, or clip counts change
  const sig = job.steps.map(s => s.step + s.status).join() + JSON.stringify(counts);
  if (sig !== J.sig) {
    J.sig = sig;
    loadJobClips();
    const th = $("#jb-thumb");
    th.style.visibility = "";
    if (th.dataset.key !== job.id + thumbKey(job)) { th.dataset.key = job.id + thumbKey(job); thumbImg(th, job, img => { img.style.visibility = "hidden"; }); }
  }
}

async function loadJobClips() {
  const job = J.job;
  const scored = job.steps.some(s => s.step === "score" && s.status === "done");
  if (!scored) {
    J.hl = null;
    $("#clip-grid").innerHTML = `<p class="empty">Clips appear here once “${esc(PIPELINE.find(p => p.name === "score")?.label || "Find highlights")}” is done.</p>`;
    $("#jb-export").hidden = true; $("#jb-facecam").hidden = true;
    return;
  }
  let data;
  try { data = await api(`/api/jobs/${encodeURIComponent(J.id)}/highlights`); } catch (e) { $("#clip-grid").textContent = e.message; return; }
  if (!J || J.id !== job.id) return;
  J.hl = data;
  $("#jb-facecam").hidden = !data.has_video;
  updateExportButton();
  renderClipGrid();
  if (J.tab === "timeline") renderTimeline();
}

function updateExportButton() {
  if (!J?.hl) return;
  const n = J.hl.candidates.filter(c => c.status === "approved").length;
  const b = $("#jb-export");
  b.hidden = !J.hl.has_video || !n;
  if (!b.dataset.busy) { b.disabled = !n; b.textContent = `Export ${n} approved`; }
}

function visibleClips() {
  if (!J?.hl) return [];
  return J.hl.candidates.filter(c => J.filter === "all" || c.status === J.filter);
}

function clipCard(c, { onStatus, onEdit, onUpload, extra = "" } = {}) {
  const el = document.createElement("div");
  el.className = `ccard st-${c.status}`;
  el.tabIndex = -1;
  const len = Math.round(c.end - c.start);
  el.innerHTML = `
    <div class="vid">${c.preview ? `<video src="${esc(c.preview)}#t=1" preload="metadata" muted playsinline loop></video>`
      : `<div class="ph">${J?.hl && !J.hl.has_video ? "Video not downloaded yet" : "Not rendered yet"}</div>`}
      <span class="rank">#${c.rank}</span><span class="pill st-${c.status}">${STATUS_LABEL[c.status] || c.status}</span>
      <span class="len">${len} s</span></div>
    <div class="bd"><div class="tt"></div><div class="why"></div>${extra}
      <div class="acts">
        <button class="btn-no a-no" title="Reject (R)">✕</button>
        <button class="btn-yes a-yes" title="Approve (A)">✓</button>
        <button class="btn-ghost a-edit" title="Edit (E)">Edit</button>
        ${c.exported_to ? `<button class="btn-accent a-up" title="Upload (U)">Upload${postedMarks(c)}</button>` : ""}
      </div></div>`;
  $(".tt", el).textContent = c.title;
  $(".why", el).textContent = c.reason || c.transcript || "";
  $(".a-no", el).classList.toggle("on", c.status === "rejected");
  $(".a-yes", el).classList.toggle("on", c.status === "approved");
  const v = $("video", el);
  if (v) {
    el.onmouseenter = () => v.play().catch(() => {});
    el.onmouseleave = () => v.pause();
  }
  $(".vid", el).onclick = onEdit;
  $(".a-edit", el).onclick = onEdit;
  $(".a-yes", el).onclick = () => onStatus(c.status === "approved" ? "candidate" : "approved");
  $(".a-no", el).onclick = () => onStatus(c.status === "rejected" ? "candidate" : "rejected");
  if (c.exported_to && onUpload) $(".a-up", el).onclick = onUpload;
  return el;
}

function renderClipGrid() {
  const grid = $("#clip-grid");
  const list = visibleClips();
  if (!J.hl.candidates.length) { grid.innerHTML = `<p class="empty">No highlights found in this stream.</p>`; return; }
  if (!list.length) { grid.innerHTML = `<p class="empty">No clips with this status.</p>`; return; }
  const top = Math.max(...J.hl.candidates.map(c => c.score), 0.001);
  grid.replaceChildren(...list.map((c, i) => {
    const sigs = Object.entries(c.signals).filter(([, v]) => v >= 0.2)
      .map(([k]) => `<span class="sig"><i style="background:${SIG_COLOR[k] || "#888"}"></i>${SIG_LABEL[k] || k}</span>`).join("");
    const el = clipCard(c, {
      onStatus: (s) => setClipStatus(c, s),
      onEdit: () => openEditorFrom(c.id),
      onUpload: () => openUpload(c.id),
      extra: `<div class="score"><i style="width:${Math.round((c.score / top) * 100)}%"></i></div><div class="sigs">${sigs}</div>`,
    });
    el.onclick = (ev) => { if (!ev.target.closest("button, .vid")) selectCard(i); };
    return el;
  }));
  selectCard(Math.min(J.sel, list.length - 1), false);
}

function selectCard(i, scroll = true) {
  const cards = $$("#clip-grid .ccard");
  if (!cards.length) return;
  J.sel = Math.max(0, Math.min(cards.length - 1, i));
  cards.forEach((c, k) => c.classList.toggle("sel", k === J.sel));
  if (scroll) cards[J.sel].scrollIntoView({ block: "nearest", behavior: "smooth" });
}

async function setClipStatus(c, status) {
  try {
    await api(`/api/clips/${c.id}`, { method: "PATCH", body: JSON.stringify({ status }) });
    c.status = status;
  } catch (e) { toast(e.message, "bad"); return; }
  const counts = { candidate: 0, approved: 0, rejected: 0 };
  for (const x of J.hl.candidates) counts[x.status]++;
  if (J.job) { J.job.clips = counts; const g = JOBS.find(j => j.id === J.id); if (g) g.clips = counts; J.sig = J.job.steps.map(s => s.step + s.status).join() + JSON.stringify(counts); }
  updateRail();
  updateExportButton();
  renderClipGrid();
}

function openEditorFrom(clipId) {
  NAV = { ids: J.hl.candidates.map(c => c.id), back: `#/job/${encodeURIComponent(J.id)}/clips` };
  go(`#/clip/${clipId}`);
}

function showTab(tab) {
  J.tab = tab;
  for (const b of $$(".tab[data-tab]")) b.classList.toggle("on", b.dataset.tab === tab);
  for (const p of $$(".tab-pane")) p.hidden = p.dataset.pane !== tab;
  clearTimeout(J.logTimer);
  if (tab === "timeline") renderTimeline();
  if (tab === "transcript" && !J.trLoaded) loadTranscript();
  if (tab === "log") loadLog();
}

function jobKeys(ev) {
  if (ROUTE.view !== "job" || !J?.hl || J.tab !== "clips" || document.querySelector("dialog[open]")) return;
  if (ev.target.closest("input, textarea, select") || ev.ctrlKey || ev.metaKey || ev.altKey) return;
  const list = visibleClips();
  const c = list[J.sel];
  const cards = $$("#clip-grid .ccard");
  const cols = cards.length > 1 ? Math.max(1, Math.round($("#clip-grid").clientWidth / (cards[0].offsetWidth + 16))) : 1;
  const k = ev.key.toLowerCase();
  if (k === "arrowright" || k === "l") { selectCard(J.sel + 1); ev.preventDefault(); }
  else if (k === "arrowleft" || k === "h") { selectCard(J.sel - 1); ev.preventDefault(); }
  else if (k === "arrowdown" || k === "j") { selectCard(J.sel + cols); ev.preventDefault(); }
  else if (k === "arrowup" || k === "k") { selectCard(J.sel - cols); ev.preventDefault(); }
  else if (!c) return;
  else if (k === "a") setClipStatus(c, c.status === "approved" ? "candidate" : "approved");
  else if (k === "r") setClipStatus(c, c.status === "rejected" ? "candidate" : "rejected");
  else if (k === "e" || k === "enter") { openEditorFrom(c.id); ev.preventDefault(); }
  else if (k === "u" && c.exported_to) openUpload(c.id);
  else if (k === " ") {
    const v = cards[J.sel]?.querySelector("video");
    if (v) { v.muted = false; v.paused ? v.play() : v.pause(); ev.preventDefault(); }
  }
}

// ---- export (shared by job page and review) ----
async function startExport(jobId) {
  try { await api(`/api/jobs/${encodeURIComponent(jobId)}/export`, { method: "POST" }); }
  catch (e) { toast(e.message, "bad"); return false; }
  toast("Export started: final videos with accurate captions.", "ok");
  if (ROUTE.view === "job" && J?.id === jobId) pollJobExport();
  return true;
}

async function pollJobExport() {
  if (ROUTE.view !== "job" || !J) return;
  const id = J.id;
  let st;
  try { st = await api(`/api/jobs/${encodeURIComponent(id)}/export`); } catch { return; }
  if (ROUTE.view !== "job" || J?.id !== id) return;
  const bar = $("#jb-export-bar"), btn = $("#jb-export"), done = $("#jb-export-done");
  if (st.state === "running") {
    const secs = Math.max(0, Math.round(Date.now() / 1000 - st.started_at));
    bar.hidden = false;
    done.hidden = true;
    $("#jb-export-msg").textContent = st.message;
    $("#jb-export-time").textContent = `Clip ${Math.min(st.done + 1, st.total)} of ${st.total} · ${Math.floor(secs / 60)}:${String(secs % 60).padStart(2, "0")}`;
    $(".bar > i", bar).style.width = `${((st.done + (st.clip_progress || 0)) / st.total) * 100}%`;
    btn.dataset.busy = "1"; btn.disabled = true; btn.textContent = `Exporting ${Math.min(st.done + 1, st.total)}/${st.total}…`;
    J.exportWasRunning = true;
    setTimeout(pollJobExport, 1000);
    return;
  }
  bar.hidden = true;
  delete btn.dataset.busy;
  updateExportButton();
  if (st.state === "done" || st.state === "failed" || st.state === "cancelled") {
    done.hidden = false;
    done.innerHTML = `${esc(st.message)}${st.folder ? ` → <b>${esc(st.folder)}</b>` : ""}${st.errors?.length ? `<br><span class="error">${esc(st.errors.join("; "))}</span>` : ""}`;
    if (J.exportWasRunning) {
      J.exportWasRunning = false;
      toast(st.message, st.state === "done" ? "ok" : "bad");
      loadJobClips();   // exported clips get their Upload button
    }
  }
}

// ---- timeline tab ----
function renderTimeline() {
  if (!J?.hl) { $("#tl-list").innerHTML = `<p class="empty">The timeline appears once highlights are found.</p>`; return; }
  const a = $("#hl-audio");
  const src = `/api/jobs/${encodeURIComponent(J.id)}/audio`;
  if (a.getAttribute("src") !== src) a.src = src;
  const w = J.hl.scores?.weights || {};
  $("#hl-legend").innerHTML = `<span><i style="background:var(--text)"></i>Combined score</span>` +
    Object.entries(w).map(([k, v]) => `<span><i style="background:${SIG_COLOR[k] || "#888"}"></i>${SIG_LABEL[k] || k} ${Math.round(v * 100)}%</span>`).join("") +
    `<span><i class="band"></i>Clips</span><span class="spacer"></span><span>Click the chart to listen there</span>`;
  drawChart();
  const off = J.hl.scores?.t0 || 0;
  $("#tl-list").replaceChildren(...J.hl.candidates.map(c => {
    const r = document.createElement("div");
    r.className = "tl-row";
    r.innerHTML = `<span class="rk">#${c.rank}</span><span class="tm">${fmtDur(c.start)} – ${fmtDur(c.end)}</span>
      <div class="mid"><b></b><div></div></div><span class="pill st-${c.status}">${STATUS_LABEL[c.status]}</span>
      <button class="btn-ghost small">▶ Listen</button>`;
    $(".mid b", r).textContent = c.title;
    $(".mid div", r).textContent = c.reason || c.transcript || "";
    $("button", r).onclick = () => playRange(c.start - off, c.end - off);
    return r;
  }));
}

function drawChart() {
  const cv = $("#hl-chart");
  const s = J?.hl?.scores;
  if (!s || ROUTE.view !== "job" || J.tab !== "timeline") return;
  const dpr = window.devicePixelRatio || 1;
  const W = cv.clientWidth, H = 200;
  if (!W) return;
  cv.width = W * dpr; cv.height = H * dpr;
  const g = cv.getContext("2d");
  g.scale(dpr, dpr);
  g.clearRect(0, 0, W, H);
  const n = s.combined.length;
  const x = i => (i / Math.max(1, n - 1)) * W;
  const y = v => H - 20 - v * (H - 36);
  const max = Math.max(...s.combined, 0.01);
  const total = n * s.bin;
  const tx = t => ((t - s.t0) / total) * W;
  // grid
  g.strokeStyle = "#231C33"; g.lineWidth = 1;
  for (let k = 1; k <= 3; k++) { g.beginPath(); g.moveTo(0, y(k / 4)); g.lineTo(W, y(k / 4)); g.stroke(); }
  // clips
  for (const c of J.hl.candidates) {
    g.fillStyle = c.status === "rejected" ? "#FF5C7A1A" : "#C6F43226";
    g.fillRect(tx(c.start), 14, Math.max(2, tx(c.end) - tx(c.start)), H - 34);
  }
  // signals (thin)
  for (const k of Object.keys(s.weights || {})) {
    if (!s[k]) continue;
    g.strokeStyle = (SIG_COLOR[k] || "#888") + "B0";
    g.lineWidth = 1.2;
    g.beginPath();
    s[k].forEach((v, i) => (i ? g.lineTo(x(i), y(v)) : g.moveTo(x(i), y(v))));
    g.stroke();
  }
  // combined (filled + 2px line)
  g.fillStyle = "#7C3AED40";
  g.beginPath(); g.moveTo(0, y(0));
  s.combined.forEach((v, i) => g.lineTo(x(i), y(v / max)));
  g.lineTo(W, y(0)); g.closePath(); g.fill();
  g.strokeStyle = "#F4F1FA"; g.lineWidth = 2;
  g.beginPath();
  s.combined.forEach((v, i) => (i ? g.lineTo(x(i), y(v / max)) : g.moveTo(x(i), y(v / max))));
  g.stroke();
  // rank labels
  g.font = "600 11px Inter, system-ui"; g.textAlign = "center"; g.fillStyle = "#F4F1FA";
  for (const c of J.hl.candidates) g.fillText(`#${c.rank}`, tx(c.peak ?? (c.start + c.end) / 2), 11);
  // axis
  g.fillStyle = "#A79DBB";
  for (let k = 0; k <= 6; k++) {
    g.textAlign = k === 0 ? "left" : k === 6 ? "right" : "center";
    g.fillText(fmtDur(s.t0 + (total * k) / 6), (k / 6) * W, H - 4);
  }
  // playhead
  const a = $("#hl-audio");
  if (!isNaN(a.currentTime) && a.currentTime > 0) { g.fillStyle = "#C6F432"; g.fillRect(tx(a.currentTime + s.t0) - 1, 14, 2, H - 34); }
}

function setupTimeline() {
  const cv = $("#hl-chart"), tip = $("#chart-tip"), a = $("#hl-audio");
  const timeAt = (ev) => {
    const s = J.hl.scores, r = cv.getBoundingClientRect();
    const f = Math.min(1, Math.max(0, (ev.clientX - r.left) / r.width));
    return { s, f, t: s.t0 + f * s.combined.length * s.bin, i: Math.min(s.combined.length - 1, Math.floor(f * s.combined.length)) };
  };
  cv.onclick = (ev) => { if (!J?.hl?.scores) return; const { s, t } = timeAt(ev); playRange(t - s.t0, null); };
  cv.onmousemove = (ev) => {
    if (!J?.hl?.scores) return;
    const { s, f, t, i } = timeAt(ev);
    const max = Math.max(...s.combined, 0.01);
    const clip = J.hl.candidates.find(c => t >= c.start && t <= c.end);
    tip.hidden = false;
    tip.style.left = `${Math.min(Math.max(f * cv.clientWidth, 90), cv.clientWidth - 90)}px`;
    tip.innerHTML = `<b>${fmtDur(t)}</b> · score ${Math.round((s.combined[i] / max) * 100)}` +
      Object.keys(s.weights || {}).filter(k => s[k]).map(k => ` · ${SIG_LABEL[k] || k} ${Math.round(s[k][i] * 100)}`).join("") +
      (clip ? `<br>#${clip.rank} ${esc(clip.title)}` : "");
  };
  cv.onmouseleave = () => { tip.hidden = true; };
  a.ontimeupdate = () => {
    if (J?.stopAt != null && a.currentTime >= J.stopAt) { a.pause(); J.stopAt = null; }
    drawChart();
  };
  window.addEventListener("resize", drawChart);
}

function playRange(audioStart, audioEnd) {
  const a = $("#hl-audio");
  J.stopAt = audioEnd;
  a.currentTime = Math.max(0, audioStart);
  a.play();
}

// ---- transcript tab ----
let TR = null;

async function loadTranscript() {
  const job = J.job;
  const done = job.steps.some(s => s.step === "transcribe" && s.status === "done");
  if (!done) { $("#tr-list").innerHTML = `<p class="empty">The transcript appears once transcription is done.</p>`; return; }
  $("#tr-list").textContent = "Loading…";
  $("#tr-audio").src = `/api/jobs/${encodeURIComponent(job.id)}/audio`;
  let data;
  try { data = await api(`/api/jobs/${encodeURIComponent(job.id)}/transcript`); }
  catch (e) { $("#tr-list").textContent = e.message; return; }
  J.trLoaded = true;
  TR = { segments: data.segments, offset: data.offset || 0, els: [] };
  $("#tr-info").textContent = `Language ${data.language || "?"} · model ${data.model} · click a line to play from there.`;
  renderTranscript($("#tr-q").value);
}

function renderTranscript(q) {
  if (!TR) return;
  const needle = q.trim().toLowerCase();
  const frag = document.createDocumentFragment();
  TR.els = [];
  let hits = 0;
  const re = needle ? new RegExp(needle.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"), "gi") : null;
  for (const seg of TR.segments) {
    if (needle && !seg.text.toLowerCase().includes(needle)) continue;
    hits++;
    const row = document.createElement("div");
    row.className = "tr-row";
    row.dataset.start = seg.start;
    row.dataset.end = seg.end;
    let html = esc(seg.text);
    if (re) html = html.replace(re, m => `<mark>${m}</mark>`);
    row.innerHTML = `<span class="tr-t">${fmtDur(seg.start)}</span><span>${html}</span>`;
    row.onclick = () => { const a = $("#tr-audio"); a.currentTime = Math.max(0, seg.start - TR.offset - 0.3); a.play(); };
    frag.append(row);
    TR.els.push(row);
  }
  $("#tr-list").replaceChildren(frag);
  $("#tr-count").textContent = needle ? `${hits} match${hits === 1 ? "" : "es"}` : `${TR.segments.length} lines`;
}

function setupTranscript() {
  const audio = $("#tr-audio");
  let t;
  $("#tr-q").oninput = (e) => { clearTimeout(t); t = setTimeout(() => renderTranscript(e.target.value), 150); };
  let last = null;
  audio.ontimeupdate = () => {
    if (!TR) return;
    const now = audio.currentTime + TR.offset;
    const cur = TR.els.find(r => now >= +r.dataset.start && now < +r.dataset.end);
    if (cur && cur !== last) {
      last?.classList.remove("now");
      cur.classList.add("now");
      cur.scrollIntoView({ block: "nearest" });
      last = cur;
    }
  };
}

// ---- log tab ----
async function loadLog() {
  clearTimeout(J.logTimer);
  const pre = $("#jb-log");
  try {
    const res = await fetch(`/api/jobs/${encodeURIComponent(J.id)}/log?lines=400`);
    const text = await res.text();
    const atBottom = pre.scrollTop + pre.clientHeight >= pre.scrollHeight - 30;
    pre.textContent = text || "(empty)";
    if (atBottom) pre.scrollTop = pre.scrollHeight;
  } catch (e) { pre.textContent = e.message; }
  if (ROUTE.view === "job" && J.tab === "log" && isActive(J.job)) J.logTimer = setTimeout(loadLog, 2000);
}

function setupJobPage() {
  for (const b of $$(".tab[data-tab]")) b.onclick = () => showTab(b.dataset.tab);
  for (const b of $$("#clip-filter button")) b.onclick = () => {
    J.filter = b.dataset.f; J.sel = 0;
    for (const x of $$("#clip-filter button")) x.classList.toggle("on", x === b);
    renderClipGrid();
  };
  $("#jb-resume").onclick = () => act(() => api(`/api/jobs/${J.id}/resume`, { method: "POST" }), "Resumed");
  $("#jb-cancel").onclick = async () => { if (await confirmBox("Stop this job? You can resume it later.", "Stop")) act(() => api(`/api/jobs/${J.id}/cancel`, { method: "POST" })); };
  $("#jb-delete").onclick = async () => {
    if (!await confirmBox("Delete this job and all its downloaded files? Exported videos stay.", "Delete", true)) return;
    try { await api(`/api/jobs/${J.id}`, { method: "DELETE" }); } catch (e) { toast(e.message, "bad"); return; }
    J = null; toast("Deleted", "ok"); await refreshJobs(); go("#/");
  };
  $("#jb-export").onclick = () => startExport(J.id);
  $("#jb-export-cancel").onclick = async () => {
    if (!await confirmBox("Stop the export? Clips already exported stay in the folder.", "Stop export")) return;
    try { await api(`/api/jobs/${J.id}/export/cancel`, { method: "POST" }); } catch (e) { toast(e.message, "bad"); }
  };
  $("#jb-facecam").onclick = () => openFacecam(J.id);
  $("#log-refresh").onclick = loadLog;
  document.addEventListener("keydown", jobKeys);
}

// ===========================================================================
// REVIEW DECK
// ===========================================================================
let RV = null;   // {key, jobId|null, list, i, details: Map, muted}
let NAV = null;  // {ids, back} — where the editor's prev/next and Back go

VIEWS.review = {
  async enter(args) {
    // #/review            -> every clip waiting, best first
    // #/review/all/<clip> -> same, starting at that clip
    // #/review/<job>[/<clip>] -> all clips of one job
    const jobId = args[0] && args[0] !== "all" ? args[0] : null;
    const startId = args[1] ? Number(args[1]) : null;
    const key = jobId || "all";
    if (!RV || RV.key !== key || startId) {
      let list = [], title = "Review";
      try {
        if (jobId) {
          const hl = await api(`/api/jobs/${encodeURIComponent(jobId)}/highlights`);
          list = hl.candidates;
          const job = JOBS.find(j => j.id === jobId);
          title = `Review · ${job?.title || jobId}`;
        } else {
          list = await api("/api/clips?status=candidate&limit=500");
          title = "Review · everything waiting";
        }
      } catch (e) { toast(e.message, "bad"); list = []; }
      let i = startId ? list.findIndex(c => c.id === startId) : list.findIndex(c => c.status === "candidate");
      RV = { key, jobId, list, i: Math.max(0, i), details: new Map(), muted: RV?.muted ?? false, title };
    } else {
      // coming back from the editor: refresh the current clip
      const c = RV.list[RV.i];
      if (c) { RV.details.delete(c.id); try { Object.assign(c, await api(`/api/clips/${c.id}`)); } catch {} }
    }
    $("#rv-title").textContent = RV.title;
    $("#rv-back").href = RV.jobId ? `#/job/${encodeURIComponent(RV.jobId)}` : "#/";
    $("#rv-done-back").href = $("#rv-back").href;
    if (!RV.list.length) { showDone(true); return; }
    showCard();
  },
  leave() { $("#rv-video").pause(); },
};

function rvJobId(c) { return RV.jobId || c?.job?.id; }

function showDone(empty = false) {
  $("#rv-done").hidden = false;
  $("#rv-video").pause();
  const ap = RV.list.filter(c => c.status === "approved");
  $("#rv-done-text").textContent = empty ? "Nothing waiting for review right now. New clips appear here when a job finishes."
    : `${plural(ap.length, "clip")} approved, ${RV.list.filter(c => c.status === "rejected").length} rejected.`;
  $(".done-big", $("#rv-done")).textContent = empty ? "All caught up." : "All reviewed.";
  const jobs = [...new Set(ap.map(c => rvJobId(c)))];
  const b = $("#rv-done-export");
  b.hidden = !ap.length;
  b.textContent = jobs.length > 1 ? `Export ${ap.length} approved (${jobs.length} streams)` : `Export ${ap.length} approved`;
  b.onclick = async () => { for (const j of jobs) await startExport(j); if (jobs.length === 1) go(`#/job/${encodeURIComponent(jobs[0])}`); };
  renderDots();
}

async function detailFor(c) {
  if (!RV.details.has(c.id)) RV.details.set(c.id, api(`/api/clips/${c.id}`).catch(() => null));
  return RV.details.get(c.id);
}

function renderDots() {
  const dots = $("#rv-dots");
  dots.replaceChildren(...RV.list.map((c, k) => {
    const s = document.createElement("span");
    s.className = (k === RV.i && $("#rv-done").hidden ? "cur" : c.status === "approved" ? "y" : c.status === "rejected" ? "n" : "");
    s.title = `#${c.rank} ${c.title}`;
    s.onclick = () => { RV.i = k; showCard(); };
    return s;
  }));
  $("#rv-pos").textContent = `${Math.min(RV.i + 1, RV.list.length)} / ${RV.list.length}`;
  const c = RV.list[RV.i];
  const jid = rvJobId(c);
  const n = RV.list.filter(x => x.status === "approved" && rvJobId(x) === jid).length;
  const b = $("#rv-export");
  b.disabled = !n;
  b.textContent = `Export ${n} approved`;
  b.onclick = () => startExport(jid);
}

async function showCard() {
  $("#rv-done").hidden = true;
  const c = RV.list[RV.i];
  if (!c) { showDone(); return; }
  renderDots();
  const v = $("#rv-video");
  const front = $("#rv-front");
  front.className = `deck-front st-${c.status}`;
  $("#rv-deck").classList.remove("fly-yes", "fly-no");
  $("#rv-noprev").hidden = !!c.preview;
  $("#rv-noprev").textContent = "No preview yet: the video for this clip isn't downloaded or rendered.";
  if (c.preview) {
    if (v.getAttribute("src") !== c.preview) v.src = c.preview;
    v.muted = RV.muted;
    v.play().catch(() => { v.muted = true; RV.muted = true; updateSound(); v.play().catch(() => {}); });
  } else { v.pause(); v.removeAttribute("src"); v.load(); }
  updateSound();
  $("#rv-rank").textContent = `#${c.rank}`;
  $("#rv-why").textContent = whyText(c) || `${Math.round(c.end - c.start)} s`;
  $("#rv-why").hidden = false;
  const st = $("#rv-status");
  st.textContent = STATUS_LABEL[c.status];
  st.className = `pill st-${c.status}`;
  // back card: next clip
  const nx = RV.list[RV.i + 1];
  $("#rv-backcard").innerHTML = nx?.preview ? `<video src="${esc(nx.preview)}#t=1" preload="metadata" muted></video>` : "";
  $("#rv-backcard").hidden = !nx;
  // panel
  $("#rv-name").value = c.title || "";
  $("#rv-sub").textContent = `${fmtDur(c.start)} – ${fmtDur(c.end)} · ${Math.round(c.end - c.start)} s` + (c.job?.title && !RV.jobId ? ` · ${c.job.title}` : "") + (c.reason ? ` · ${c.reason}` : "");
  $("#rv-upload").hidden = !c.exported_to;
  $("#rv-msg").textContent = "";
  $("#rv-words").replaceChildren();
  renderRvLayouts(c);
  const d = await detailFor(c);
  if (RV.list[RV.i] !== c || !d) return;
  RV.cur = d;
  renderRvLayouts(c);
  renderRvCaps(d);
  renderRvHooks(d);
  const link = sourceLink(d.job, c.start);
  $("#rv-vod").hidden = !link;
  if (link) $("#rv-vod").href = link;
  buildWordChunks(d);
}

const SND_ON = `<svg viewBox="0 0 24 24"><path d="M4 9v6h4l5 4V5L8 9z"/><path d="M16 9a4 4 0 0 1 0 6M18.5 6.5a8 8 0 0 1 0 11"/></svg>`;
const SND_OFF = `<svg viewBox="0 0 24 24"><path d="M4 9v6h4l5 4V5L8 9z"/><path d="M17 9l5 6M22 9l-5 6"/></svg>`;
function updateSound() { $("#rv-sound").innerHTML = RV.muted ? SND_OFF : SND_ON; $("#rv-sound").title = RV.muted ? "Sound is off (M)" : "Sound is on (M)"; }

function renderRvLayouts(c) {
  $("#rv-layouts").replaceChildren(...LAYOUTS.map(([id, label]) => {
    const b = document.createElement("button");
    b.textContent = label;
    b.classList.toggle("on", (c.layout || "blur") === id);
    b.onclick = () => rvLayout(c, id);
    return b;
  }));
}

function capSample(st, text = "so that") {
  if (!st) return `<span>Off</span>`;
  const words = text.split(" ");
  const t = w => st.upper ? w.toUpperCase() : w;
  const outline = st.box ? "" : `-webkit-text-stroke:${Math.min(2, st.outline_w / 4)}px ${st.outline};paint-order:stroke fill;`;
  const bg = st.box ? `background:${st.box_color?.slice(0, 7) || "#000"};padding:3px 6px;border-radius:4px;` : "";
  return `<span style="font-family:'${st.font}';font-size:${Math.round(st.size / 6.5)}px;color:${st.color};${outline}${bg}">` +
         `${esc(t(words[0]))} <span style="color:${st.highlight}">${esc(t(words[1]))}</span></span>`;
}

function capTiles(container, current, onPick) {
  container.replaceChildren(...[...CAP_STYLES.styles, { id: "none", label: "No captions" }].map(st => {
    const b = document.createElement("button");
    b.className = "cap-tile" + (st.id === "none" ? " off" : "") + (current === st.id ? " on" : "");
    b.title = st.label;
    b.innerHTML = st.id === "none" ? "Off" : capSample(st);
    b.onclick = () => onPick(st.id);
    return b;
  }));
}

function renderRvCaps(d) {
  capTiles($("#rv-caps"), d.edit.captions.style || "none", (id) => rvSaveRender({ edit: { captions: { ...d.edit.captions, style: id } } }, "Captions changed"));
}

function renderRvHooks(d) {
  const box = $("#rv-hooks");
  box.replaceChildren(...d.edit.texts.map((t, i) => {
    const r = document.createElement("div");
    r.className = "hook";
    r.innerHTML = `<input maxlength="200"><button title="Remove">✕</button>`;
    const inp = $("input", r);
    inp.value = t.text;
    inp.onchange = () => { const texts = structuredClone(d.edit.texts); texts[i].text = inp.value; rvSaveRender({ edit: { texts } }, "Text updated"); };
    $("button", r).onclick = () => { const texts = d.edit.texts.filter((_, k) => k !== i); rvSaveRender({ edit: { texts } }, "Text removed"); };
    return r;
  }));
}

async function rvSaveRender(body, msg) {
  const c = RV.list[RV.i];
  const m = $("#rv-msg");
  m.textContent = "Saving & rendering the preview…";
  $("#rv-front").insertAdjacentHTML("beforeend", `<div class="busy-veil" id="rv-busy"><span class="spinner"></span>Rendering…</div>`);
  try {
    let d = RV.cur;
    if (body) { d = await api(`/api/clips/${c.id}`, { method: "PATCH", body: JSON.stringify(body) }); }
    const view = await api(`/api/clips/${c.id}/render`, { method: "POST", body: JSON.stringify(body?.layout ? { layout: body.layout } : {}) });
    Object.assign(c, view);
    d = { ...d, ...view };
    RV.details.set(c.id, Promise.resolve(d));
    m.textContent = "";
    if (msg) toast(msg, "ok");
  } catch (e) { m.textContent = e.message; toast(e.message, "bad"); }
  $("#rv-busy")?.remove();
  if (RV.list[RV.i] === c) { $("#rv-video").removeAttribute("src"); showCard(); }
}

async function rvLayout(c, layout) {
  const d = RV.cur;
  if (layout === "split" && !d?.preset?.facecam) {
    toast("Draw the facecam box first.", "");
    openFacecam(rvJobId(c), () => { RV.details.delete(c.id); rvSaveRender({ layout: "split" }, "Split screen"); });
    return;
  }
  if (layout === "crop" && !d?.edit?.crop) {
    openCrop(c.id, null, true, async (box) => { await rvSaveRender({ layout: "crop", edit: { crop: box } }, "Cropped"); });
    return;
  }
  rvSaveRender({ layout }, `Layout: ${layout}`);
}

async function rvDecide(status) {
  const c = RV.list[RV.i];
  if (!c) return;
  const deck = $("#rv-deck");
  deck.classList.add(status === "approved" ? "fly-yes" : "fly-no");
  const prevStatus = c.status;
  try {
    await api(`/api/clips/${c.id}`, { method: "PATCH", body: JSON.stringify({ status }) });
    c.status = status;
  } catch (e) { deck.classList.remove("fly-yes", "fly-no"); toast(e.message, "bad"); return; }
  const g = JOBS.find(j => j.id === rvJobId(c));
  if (g && prevStatus !== status) {   // optimistic counts for the badge; the next poll brings the real numbers
    g.clips = { ...(g.clips || {}) };
    g.clips[prevStatus] = Math.max(0, (g.clips[prevStatus] || 0) - 1);
    g.clips[status] = (g.clips[status] || 0) + 1;
    updateRail();
  }
  await new Promise(r => setTimeout(r, 220));
  // next undecided after this one, else simply the next
  let k = RV.list.findIndex((x, i) => i > RV.i && x.status === "candidate");
  if (k < 0) k = RV.list.findIndex(x => x.status === "candidate");
  if (k < 0) { RV.i = RV.list.length; showDone(); refreshJobs(); return; }
  RV.i = k;
  showCard();
}

function buildWordChunks(d) {
  const c = RV.list[RV.i];
  const ws = (d.words || []).filter(w => w.end > c.start && w.start < c.end);
  const chunks = [];
  for (let i = 0; i < ws.length; i += 3) {
    const part = ws.slice(i, i + 3);
    chunks.push({ start: part[0].start, end: part[part.length - 1].end, text: part.map(w => w.word).join(" ") });
  }
  RV.chunks = chunks;
  RV.chunkStart = 0;
  drawChunks(0);
}

function drawChunks(now) {
  const box = $("#rv-words");
  const ch = RV?.chunks || [];
  if (!ch.length) { box.innerHTML = `<span class="past">No speech in this clip</span>`; return; }
  const c = RV.list[RV.i];
  const t = c.start + now;
  let cur = ch.findIndex(x => t >= x.start && t < x.end + 0.15);
  if (cur < 0) cur = ch.findIndex(x => x.start > t) - 1;
  const per = 12;
  const from = Math.max(0, Math.min(Math.max(0, cur - 3), ch.length - per));
  const key = `${from}:${cur}`;
  if (box.dataset.key === key) return;
  box.dataset.key = key;
  box.replaceChildren(...ch.slice(from, from + per).map((x, k) => {
    const s = document.createElement("span");
    s.textContent = x.text;
    s.style.flexGrow = String(1 + x.text.length / 10);
    if (from + k === cur) s.className = "now"; else if (from + k < cur) s.className = "past";
    s.onclick = () => { const v = $("#rv-video"); v.currentTime = Math.max(0, x.start - c.start); v.play().catch(() => {}); };
    return s;
  }));
}

async function rvSaveTitle() {
  const c = RV.list[RV.i];
  const t = $("#rv-name").value.trim();
  if (!c || !t || t === c.title) return;
  try {
    await api(`/api/clips/${c.id}`, { method: "PATCH", body: JSON.stringify({ title: t }) });
    c.title = t;
    toast("Title saved", "ok");
  } catch (e) { toast(e.message, "bad"); }
}

function rvToEditor() {
  const c = RV.list[RV.i];
  if (!c) return;
  NAV = { ids: RV.list.map(x => x.id), back: "#/review" + (RV.jobId ? `/${encodeURIComponent(RV.jobId)}` : "") };
  go(`#/clip/${c.id}`);
}

function setupReview() {
  $("#rv-yes").onclick = () => rvDecide("approved");
  $("#rv-no").onclick = () => rvDecide("rejected");
  $("#rv-edit").onclick = rvToEditor;
  $("#rv-upload").onclick = () => openUpload(RV.list[RV.i].id);
  $("#rv-name").onchange = rvSaveTitle;
  $("#rv-name").onkeydown = (e) => { if (e.key === "Enter") e.target.blur(); };
  $("#rv-hook").onclick = () => {
    const d = RV.cur;
    if (!d) return;
    const texts = [...d.edit.texts, { text: (d.title || "WAIT FOR IT").toUpperCase(), x: 0.5, y: 0.16, size: 84, color: "#FFFFFF",
                                      style: "box", font: "Anton", start: 0, end: null }];
    rvSaveRender({ edit: { texts } }, "Hook line added (edit it above)");
  };
  const v = $("#rv-video");
  v.onclick = () => (v.paused ? v.play() : v.pause());
  v.ontimeupdate = () => { if (RV && ROUTE.view === "review") drawChunks(v.currentTime); };
  $("#rv-sound").onclick = () => { RV.muted = !RV.muted; v.muted = RV.muted; updateSound(); if (!RV.muted) v.play().catch(() => {}); };
  document.addEventListener("keydown", (ev) => {
    if (ROUTE.view !== "review" || !RV || document.querySelector("dialog[open]")) return;
    if (ev.target.closest("input, textarea, select") || ev.ctrlKey || ev.metaKey || ev.altKey) return;
    const k = ev.key.toLowerCase();
    if (!$("#rv-done").hidden && k !== "arrowup") return;
    if (k === "arrowright") { rvDecide("approved"); ev.preventDefault(); }
    else if (k === "arrowleft") { rvDecide("rejected"); ev.preventDefault(); }
    else if (k === "arrowup" || k === "backspace") { if (RV.i > 0) { RV.i = Math.min(RV.i, RV.list.length) - 1; showCard(); } ev.preventDefault(); }
    else if (k === "arrowdown") { if (RV.i < RV.list.length - 1) { RV.i++; showCard(); } ev.preventDefault(); }
    else if (k === "e" || k === "enter") { rvToEditor(); ev.preventDefault(); }
    else if (k === "u" && RV.list[RV.i]?.exported_to) openUpload(RV.list[RV.i].id);
    else if (k === "m") $("#rv-sound").click();
    else if (k === " ") { if (v.src) { v.paused ? v.play() : v.pause(); } ev.preventDefault(); }
  });
}

// ===========================================================================
// CLIP EDITOR
// ===========================================================================
let ED = null;   // {clip, edit, words, wordsDirty, start, end, layout, wave}

VIEWS.editor = {
  async enter(args) {
    const id = Number(args[0]);
    if (!CAP_STYLES) CAP_STYLES = await api("/api/caption_styles");
    let clip;
    try { clip = await api(`/api/clips/${id}`); } catch (e) { toast(e.message, "bad"); go("#/"); return; }
    if (!NAV || !NAV.ids.includes(id)) {
      NAV = { ids: [id], back: `#/job/${encodeURIComponent(clip.job.id)}/clips` };
      api(`/api/jobs/${encodeURIComponent(clip.job.id)}/highlights`).then(hl => {
        if (ED?.clip.id === id) { NAV.ids = hl.candidates.map(c => c.id); fillEditorHead(); }
      }).catch(() => {});
    }
    ED = { clip, edit: structuredClone(clip.edit), words: structuredClone(clip.words), wordsDirty: false,
           start: clip.start, end: clip.end, layout: clip.layout || "blur", wave: null };
    $("#ed-back").href = NAV.back;
    fillEditor();
    loadWave();
  },
  leave() { $("#ed-video").pause(); },
};

function fillEditorHead() {
  const c = ED.clip;
  const idx = NAV.ids.indexOf(c.id);
  $("#ed-h").textContent = `Clip #${c.rank}` + (NAV.ids.length > 1 ? ` · ${idx + 1} of ${NAV.ids.length}` : "") + ` · ${c.job.title || ""}`;
  $("#ed-prev").disabled = idx <= 0;
  $("#ed-next").disabled = idx < 0 || idx >= NAV.ids.length - 1;
  const st = $("#ed-status");
  st.textContent = STATUS_LABEL[c.status] || c.status;
  st.className = `pill st-${c.status}`;
  $("#ed-approve").classList.toggle("on", c.status === "approved");
  $("#ed-reject").classList.toggle("on", c.status === "rejected");
}

function fillEditor() {
  const c = ED.clip;
  fillEditorHead();
  $("#ed-title").value = c.title || "";
  $("#ed-cap-pos").value = ED.edit.captions.position;
  const v = $("#ed-video");
  if (c.preview && v.getAttribute("src") !== c.preview) v.src = c.preview;
  if (!c.preview) { v.removeAttribute("src"); v.load(); }
  $("#ed-msg").textContent = c.preview ? "" : "Not rendered yet: press Save & render.";
  renderEdLayouts();
  renderEdCaps();
  updateTrim();
  updateCropInfo();
  renderWords();
  renderTexts();
  drawOverlay();
  const link = sourceLink(c.job, c.start);
  $("#ed-vod").hidden = !link;
  if (link) $("#ed-vod").href = link;
  $("#ed-upload").hidden = !c.exported_to;
  $("#ed-share-info").textContent = c.exported_to
    ? `Exported to ${c.exported_to}` + (Object.keys(c.posted || {}).length ? ` · posted on ${Object.keys(c.posted).join(", ")}` : "")
    : "Approve the clip and press “Export approved” on the stream's page to make the final video. Then you can upload it from here.";
}

function renderEdLayouts() {
  $("#ed-layouts").replaceChildren(...LAYOUTS.map(([id, label]) => {
    const b = document.createElement("button");
    b.textContent = label;
    b.classList.toggle("on", ED.layout === id);
    b.onclick = () => {
      ED.layout = id;
      if (id === "split" && !(ED.clip.preset || {}).facecam) {
        toast("Draw the facecam box first.");
        openFacecam(ED.clip.job.id, async () => { ED.clip = { ...ED.clip, preset: (await api(`/api/clips/${ED.clip.id}`)).preset }; });
      }
      if (id === "crop" && !ED.edit.crop) edCrop();
      renderEdLayouts();
      updateCropInfo();
    };
    return b;
  }));
}

function renderEdCaps() {
  capTiles($("#ed-caps"), ED.edit.captions.style || "none", (id) => { ED.edit.captions.style = id; renderEdCaps(); drawOverlay(); });
}

function updateTrim() {
  $("#ed-start").textContent = fmtTenth(ED.start);
  $("#ed-end").textContent = fmtTenth(ED.end);
  const len = ED.end - ED.start;
  $("#ed-len").textContent = `${len.toFixed(1)} s`;
  const L = ED.clip.limits, CL = ED.clip.clip_limits;
  $("#ed-limits").textContent = `Downloaded video: ${fmtDur(L.min)} – ${fmtDur(L.max)}. Drag the green box or its edges.`
    + (len < CL.min_s || len > CL.max_s ? ` Outside your usual ${CL.min_s}–${CL.max_s} s length.` : "");
  positionTrim();
}

function positionTrim() {
  const L = ED.clip.limits, span = L.max - L.min || 1;
  const sel = $("#trim-sel");
  sel.style.left = `${((ED.start - L.min) / span) * 100}%`;
  sel.style.width = `${((ED.end - ED.start) / span) * 100}%`;
}

function trim(which, delta) {
  const L = ED.clip.limits;
  if (which === "start") ED.start = Math.min(ED.end - 1, Math.max(L.min, +(ED.start + delta).toFixed(2)));
  else ED.end = Math.max(ED.start + 1, Math.min(L.max, +(ED.end + delta).toFixed(2)));
  updateTrim();
  renderWords();
}

async function loadWave() {
  const id = ED.clip.id;
  const cv = $("#trim-wave");
  cv.getContext("2d").clearRect(0, 0, cv.width, cv.height);
  try {
    const w = await api(`/api/clips/${id}/waveform?bins=${Math.min(1600, Math.max(200, Math.round(cv.clientWidth / 2)))}`);
    if (ED?.clip.id === id) { ED.wave = w; drawWave(); }
  } catch { /* no audio: plain track */ }
}

function drawWave() {
  const cv = $("#trim-wave");
  const dpr = window.devicePixelRatio || 1;
  const W = cv.clientWidth, H = cv.clientHeight;
  cv.width = W * dpr; cv.height = H * dpr;
  const g = cv.getContext("2d");
  g.scale(dpr, dpr);
  const w = ED?.wave;
  if (!w || !w.peaks.length) return;
  const L = ED.clip.limits, span = L.max - L.min || 1;
  const n = w.peaks.length, mid = H / 2;
  for (let i = 0; i < n; i++) {
    const t = w.t0 + ((w.t1 - w.t0) * i) / n;
    const x = ((t - L.min) / span) * W;
    const inside = t >= ED.start && t <= ED.end;
    g.fillStyle = inside ? "#C6F432B0" : "#6F658570";
    const h = Math.max(1, w.peaks[i] * (H - 12));
    g.fillRect(x, mid - h / 2, Math.max(1, W / n - 0.6), h);
  }
}

function setupTrimmer() {
  const track = $("#trim-track"), sel = $("#trim-sel");
  let drag = null;
  const tAt = (ev) => { const r = track.getBoundingClientRect(), L = ED.clip.limits;
    return L.min + Math.min(1, Math.max(0, (ev.clientX - r.left) / r.width)) * (L.max - L.min); };
  track.onpointerdown = (ev) => {
    if (!ED) return;
    const h = ev.target.closest(".h");
    const t = tAt(ev);
    if (h) drag = { kind: h.classList.contains("l") ? "start" : "end" };
    else if (ev.target.closest(".trim-sel")) drag = { kind: "move", t0: t, s: ED.start, e: ED.end };
    else {
      // click outside the box: seek the preview if it is inside the rendered clip
      const v = $("#ed-video");
      if (v.src && t >= ED.clip.start && t <= ED.clip.end) { v.currentTime = t - ED.clip.start; }
      return;
    }
    track.setPointerCapture(ev.pointerId);
    sel.style.cursor = "grabbing";
  };
  track.onpointermove = (ev) => {
    if (!drag) return;
    const L = ED.clip.limits, t = tAt(ev);
    if (drag.kind === "start") ED.start = +Math.min(ED.end - 1, Math.max(L.min, t)).toFixed(2);
    else if (drag.kind === "end") ED.end = +Math.max(ED.start + 1, Math.min(L.max, t)).toFixed(2);
    else {
      const len = drag.e - drag.s;
      const s = Math.min(L.max - len, Math.max(L.min, drag.s + (t - drag.t0)));
      ED.start = +s.toFixed(2); ED.end = +(s + len).toFixed(2);
    }
    updateTrim();
    drawWave();
  };
  track.onpointerup = () => { if (drag) { drag = null; sel.style.cursor = ""; renderWords(); } };
  const v = $("#ed-video");
  v.addEventListener("timeupdate", () => {
    if (!ED) return;
    const L = ED.clip.limits;
    $("#trim-head").style.left = `${((ED.clip.start + v.currentTime - L.min) / (L.max - L.min)) * 100}%`;
  });
  window.addEventListener("resize", () => { if (ED && ROUTE.view === "editor") { drawWave(); drawOverlay(); } });
}

function updateCropInfo() {
  const c = ED.edit.crop, lay = ED.layout;
  $("#ed-crop-btn").hidden = !(lay === "blur" || lay === "crop");
  $("#ed-crop-clear").hidden = !c || !(lay === "blur" || lay === "crop");
  $("#ed-facecam").hidden = lay !== "split";
  $("#ed-crop-info").textContent =
    lay === "crop" ? (c ? "Your 9:16 window fills the screen." : "Press Crop… and place the 9:16 window.")
    : lay === "blur" ? (c ? "Only the cropped area is shown, with a blurred copy behind it." : "The whole frame, with a blurred copy behind it. Crop… to show only part.")
    : lay === "split" ? "Facecam on top, gameplay below. The boxes are saved per streamer."
    : "The window follows the biggest face automatically.";
}

function renderWords() {
  const box = $("#ed-words");
  const src = ED.wordsDirty ? "edited (not saved yet)" : ({ fast: "quick transcript", edited: "corrected by you" }[ED.clip.words_source]
              || (ED.clip.words_source || "").replace("accurate:", "accurate · "));
  $("#ed-words-src").textContent = `Words: ${src}`;
  const vis = ED.words.filter(w => w.end > ED.start && w.start < ED.end);
  box.replaceChildren(...vis.map(w => {
    const i = document.createElement("input");
    i.value = w.word;
    i.size = Math.max(2, w.word.length);
    i.title = `${fmtDur(w.start)} (${(w.start - ED.start).toFixed(1)} s)`;
    i.oninput = () => { w.word = i.value; i.size = Math.max(2, i.value.length); ED.wordsDirty = true; };
    i.onfocus = () => { const v = $("#ed-video"); if (v.src) v.currentTime = Math.max(0, w.start - ED.clip.start); };
    return i;
  }));
  if (!vis.length) box.textContent = "No speech in this clip.";
}

function renderTexts() {
  const box = $("#ed-texts");
  box.replaceChildren(...ED.edit.texts.map((t, i) => {
    const row = document.createElement("div");
    row.className = "text-row";
    row.innerHTML = `
      <input class="t-text" placeholder="Your text">
      <div class="t-opts">
        <select class="t-font">${CAP_STYLES.fonts.map(f => `<option>${esc(f)}</option>`).join("")}</select>
        <input class="t-size" type="number" min="20" max="300" step="2" title="Size">
        <input class="t-color" type="color" title="Colour">
        <select class="t-style"><option value="outline">Outline</option><option value="box">Box</option><option value="plain">Plain</option></select>
        <button type="button" class="t-del" title="Remove">✕</button>
      </div>
      <div class="t-opts">
        <label class="inline small">Show from <input class="t-start" type="number" min="0" step="0.5"> s</label>
        <label class="inline small">to <input class="t-end" type="number" min="0" step="0.5" placeholder="end"> s</label>
      </div>`;
    const bind = (sel, key, conv = v => v) => {
      const el = $(sel, row);
      el.value = t[key] ?? "";
      el.oninput = () => { t[key] = conv(el.value); drawOverlay(); };
    };
    bind(".t-text", "text"); bind(".t-font", "font"); bind(".t-size", "size", Number); bind(".t-color", "color");
    bind(".t-style", "style"); bind(".t-start", "start", Number); bind(".t-end", "end", v => (v === "" ? null : Number(v)));
    $(".t-del", row).onclick = () => { ED.edit.texts.splice(i, 1); renderTexts(); drawOverlay(); };
    return row;
  }));
}

function addText(text) {
  ED.edit.texts.push({ text, x: 0.5, y: 0.18, size: 80, color: "#FFFFFF", style: "box", font: "Anton", start: 0, end: null });
  renderTexts();
  drawOverlay();
}

function drawOverlay() {
  const ov = $("#ed-overlay");
  const W = ov.clientWidth || 1;
  const k = W / 1080;
  ov.replaceChildren();
  const capStyle = ED.edit.captions.style;
  if (capStyle && capStyle !== "none") {
    const line = document.createElement("div");
    line.className = "cap-line";
    line.style.top = `${ED.edit.captions.position * 100}%`;
    line.textContent = "captions";
    makeDraggable(line, (x, y) => {
      ED.edit.captions.position = +Math.min(0.92, Math.max(0.08, y)).toFixed(3);
      $("#ed-cap-pos").value = ED.edit.captions.position; line.style.top = `${ED.edit.captions.position * 100}%`;
    }, true);
    ov.append(line);
  }
  ED.edit.texts.forEach(t => {
    if (!t.text) return;
    const d = document.createElement("div");
    d.className = "ov-text" + (t.style === "box" ? " box" : t.style === "plain" ? " plain" : "");
    d.textContent = t.text;
    Object.assign(d.style, { left: `${t.x * 100}%`, top: `${t.y * 100}%`, fontFamily: `"${t.font}"`, fontSize: `${t.size * k}px`, color: t.color });
    makeDraggable(d, (x, y) => { t.x = +x.toFixed(3); t.y = +y.toFixed(3); d.style.left = `${x * 100}%`; d.style.top = `${y * 100}%`; });
    ov.append(d);
  });
}

function makeDraggable(el, onMove, vertical = false) {
  el.onpointerdown = (ev) => {
    ev.preventDefault();
    el.setPointerCapture(ev.pointerId);
    const r = $("#ed-overlay").getBoundingClientRect();
    el.onpointermove = (e) => {
      onMove(vertical ? 0.5 : Math.min(1, Math.max(0, (e.clientX - r.left) / r.width)),
             Math.min(1, Math.max(0, (e.clientY - r.top) / r.height)));
    };
    el.onpointerup = () => { el.onpointermove = null; };
  };
}

async function saveEditor(render = true) {
  const c = ED.clip;
  const body = { title: $("#ed-title").value, start: ED.start, end: ED.end, layout: ED.layout,
                 edit: { captions: { style: ED.edit.captions.style || "none", position: Number($("#ed-cap-pos").value) },
                         texts: ED.edit.texts, crop: ED.edit.crop } };
  if (ED.wordsDirty) body.words = ED.words;
  const busy = $("#ed-busy");
  $("#ed-render").disabled = true;
  busy.hidden = false;
  $("#ed-busy-text").textContent = "Saving…";
  try {
    ED.clip = await api(`/api/clips/${c.id}`, { method: "PATCH", body: JSON.stringify(body) });
    ED.words = structuredClone(ED.clip.words);
    ED.wordsDirty = false;
    if (render) {
      $("#ed-busy-text").textContent = "Rendering the preview…";
      const view = await api(`/api/clips/${c.id}/render`, { method: "POST", body: "{}" });
      ED.clip = { ...ED.clip, ...view };
      $("#ed-video").src = view.preview;
    }
    $("#ed-msg").textContent = "";
    toast(render ? "Saved and rendered" : "Saved", "ok");
    fillEditorHead();
    drawWave();
  } catch (e) {
    toast(e.message, "bad");
  } finally {
    $("#ed-render").disabled = false;
    busy.hidden = true;
  }
  renderWords();
}

async function editorStatus(status) {
  try {
    ED.clip = await api(`/api/clips/${ED.clip.id}`, { method: "PATCH",
      body: JSON.stringify({ status: ED.clip.status === status ? "candidate" : status }) });
  } catch (e) { toast(e.message, "bad"); return; }
  fillEditorHead();
  syncLists(ED.clip);
}

function syncLists(c) {
  // keep the job page / review lists in step with edits made here
  for (const list of [J?.hl?.candidates, RV?.list]) {
    const x = list?.find(y => y.id === c.id);
    if (x) Object.assign(x, { title: c.title, start: c.start, end: c.end, layout: c.layout, status: c.status,
                              preview: c.preview, words_source: c.words_source, edited: c.edited, posted: c.posted });
  }
  if (RV) RV.details.delete(c.id);
  if (J?.hl && J.id === c.job?.id) J.sig = "";
}

function editorStep(d) {
  const i = NAV.ids.indexOf(ED.clip.id) + d;
  if (i < 0 || i >= NAV.ids.length) return;
  if (ED.wordsDirty) toast("Unsaved word fixes were dropped.", "bad");
  go(`#/clip/${NAV.ids[i]}`);
}

async function makeAccurate() {
  if (ED.wordsDirty && !await confirmBox("Replace your unsaved word fixes with the accurate transcription?", "Replace")) return;
  if (ED.clip.words_source === "edited") {
    if (!await confirmBox("You corrected words by hand. Replace them?", "Replace")) return;
    await api(`/api/clips/${ED.clip.id}`, { method: "PATCH", body: JSON.stringify({ words: [] }) });
  }
  const b = $("#ed-accurate");
  b.disabled = true;
  $("#ed-words-src").textContent = "Transcribing with the accurate model… (about a minute on CPU)";
  try {
    ED.clip = await api(`/api/clips/${ED.clip.id}/accurate`, { method: "POST" });
    ED.words = structuredClone(ED.clip.words);
    ED.wordsDirty = false;
    toast("Accurate captions ready. Save & render to see them.", "ok");
  } catch (e) { toast(e.message, "bad"); }
  b.disabled = false;
  renderWords();
}

function edCrop() {
  openCrop(ED.clip.id, ED.edit.crop, ED.layout === "crop", (box) => { ED.edit.crop = box; updateCropInfo(); });
}

function setupEditor() {
  $("#ed-render").onclick = () => saveEditor(true);
  $("#ed-approve").onclick = () => editorStatus("approved");
  $("#ed-reject").onclick = () => editorStatus("rejected");
  $("#ed-prev").onclick = () => editorStep(-1);
  $("#ed-next").onclick = () => editorStep(1);
  $("#ed-accurate").onclick = makeAccurate;
  $("#ed-add-text").onclick = () => addText("YOUR TEXT");
  $("#ed-add-title").onclick = () => addText(($("#ed-title").value || "Title").toUpperCase());
  $("#ed-crop-btn").onclick = edCrop;
  $("#ed-crop-clear").onclick = () => { ED.edit.crop = null; updateCropInfo(); };
  $("#ed-facecam").onclick = () => openFacecam(ED.clip.job.id);
  $("#ed-upload").onclick = () => openUpload(ED.clip.id);
  $("#ed-cap-pos").oninput = () => { ED.edit.captions.position = Number($("#ed-cap-pos").value); drawOverlay(); };
  for (const b of $$("[data-trim]")) {
    const [which, d] = b.dataset.trim.split(":");
    b.onclick = () => { trim(which, Number(d)); drawWave(); };
  }
  for (const b of $$(".tab[data-etab]")) b.onclick = () => {
    for (const x of $$(".tab[data-etab]")) x.classList.toggle("on", x === b);
    for (const p of $$(".etab")) p.hidden = p.dataset.epane !== b.dataset.etab;
  };
  $("#ed-video").addEventListener("loadedmetadata", () => ED && drawOverlay());
  document.addEventListener("keydown", (ev) => {
    if (ROUTE.view !== "editor" || !ED || document.querySelector("dialog[open]")) return;
    if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === "s") { ev.preventDefault(); saveEditor(true); return; }
    if (ev.target.closest("input, textarea, select") || ev.ctrlKey || ev.metaKey || ev.altKey) return;
    const k = ev.key.toLowerCase();
    if (k === "a") editorStatus("approved");
    else if (k === "r") editorStatus("rejected");
    else if (k === "[" || (k === "arrowleft" && ev.target.tagName !== "VIDEO")) editorStep(-1);
    else if (k === "]" || (k === "arrowright" && ev.target.tagName !== "VIDEO")) editorStep(1);
    else if (k === " " && ev.target.tagName !== "VIDEO") { const v = $("#ed-video"); if (v.src) { v.paused ? v.play() : v.pause(); } ev.preventDefault(); }
    else if (k === "escape") go(NAV.back);
  });
  setupTrimmer();
}

// ===========================================================================
// crop + facecam dialogs
// ===========================================================================
let CROP = null;   // {box, lock, onOk}

function openCrop(clipId, box, lock, onOk) {
  CROP = { box: box ? [...box] : null, lock, onOk };
  $("#crop-help").textContent = lock
    ? "Drag to place a 9:16 window: exactly this area fills the phone screen."
    : "Drag to choose the area to show. It is placed in the middle with a blurred copy behind it.";
  const img = $("#crop-img");
  img.onload = drawCropBox;
  img.src = `/api/clips/${clipId}/frame?ts=${Date.now()}`;
  $("#crop-dialog").showModal();
}

function drawCropBox() {
  const img = $("#crop-img"), el = $("#crop-box"), b = CROP.box;
  el.hidden = !b;
  if (!b) return;
  Object.assign(el.style, { left: `${b[0] * img.clientWidth}px`, top: `${b[1] * img.clientHeight}px`,
                            width: `${b[2] * img.clientWidth}px`, height: `${b[3] * img.clientHeight}px` });
}

function setupCrop() {
  const stage = $("#crop-stage"), img = $("#crop-img");
  let start = null;
  const pos = (ev) => { const r = img.getBoundingClientRect();
    return [Math.min(1, Math.max(0, (ev.clientX - r.left) / r.width)), Math.min(1, Math.max(0, (ev.clientY - r.top) / r.height))]; };
  stage.onpointerdown = (ev) => { start = pos(ev); stage.setPointerCapture(ev.pointerId); };
  stage.onpointermove = (ev) => {
    if (!start) return;
    const p = pos(ev);
    let w = Math.abs(p[0] - start[0]), h = Math.abs(p[1] - start[1]);
    if (CROP.lock) {
      const ratio = (9 / 16) * (img.naturalHeight / img.naturalWidth);   // 9:16 in pixels, as fractions of the frame
      h = Math.min(h || w / ratio, w / ratio || h);
      h = Math.max(h, 0.05);
      w = h * ratio;
      if (w > 1) { w = 1; h = w / ratio; }
    }
    let x = p[0] < start[0] ? start[0] - w : start[0];
    let y = p[1] < start[1] ? start[1] - h : start[1];
    x = Math.min(Math.max(0, x), 1 - w);
    y = Math.min(Math.max(0, y), 1 - h);
    CROP.box = [x, y, w, h].map(v => +v.toFixed(4));
    drawCropBox();
  };
  stage.onpointerup = () => { start = null; };
  $("#crop-ok").onclick = () => {
    if (CROP.box && (CROP.box[2] < 0.02 || CROP.box[3] < 0.02)) CROP.box = null;
    $("#crop-dialog").close();
    CROP.onOk?.(CROP.box);
  };
  window.addEventListener("resize", () => CROP && $("#crop-dialog").open && drawCropBox());
}

let FC = null;   // {jobId, facecam, gameplay, mode, after}

async function openFacecam(jobId, after) {
  let hl;
  try { hl = await api(`/api/jobs/${encodeURIComponent(jobId)}/highlights`); } catch (e) { toast(e.message, "bad"); return; }
  const top = hl.candidates[0];
  if (!top || !hl.has_video) { toast("The video isn't downloaded yet.", "bad"); return; }
  FC = { jobId, hl, facecam: hl.preset?.facecam || null, gameplay: hl.preset?.gameplay || null, mode: "facecam", after };
  for (const b of $$("#fc-modes button")) b.classList.toggle("on", b.dataset.mode === "facecam");
  $("#fc-msg").textContent = "";
  $("#fc-note").textContent = hl.preset?.auto && FC.facecam ? "This box was guessed automatically. Check that it covers the whole webcam." : "";
  const img = $("#fc-img");
  img.onload = drawBoxes;
  img.src = `/api/clips/${top.id}/frame?ts=${Date.now()}`;
  $("#fc-dialog").showModal();
}

function drawBoxes() {
  const img = $("#fc-img");
  for (const [k, id] of [["facecam", "#fc-cam"], ["gameplay", "#fc-game"]]) {
    const el = $(id), b = FC[k];
    el.hidden = !b;
    if (!b) continue;
    Object.assign(el.style, { left: `${b[0] * img.clientWidth}px`, top: `${b[1] * img.clientHeight}px`,
                              width: `${b[2] * img.clientWidth}px`, height: `${b[3] * img.clientHeight}px` });
  }
}

function setupFacecam() {
  const stage = $("#fc-stage"), img = $("#fc-img");
  let start = null;
  const pos = (ev) => { const r = img.getBoundingClientRect();
    return [Math.min(1, Math.max(0, (ev.clientX - r.left) / r.width)), Math.min(1, Math.max(0, (ev.clientY - r.top) / r.height))]; };
  for (const b of $$("#fc-modes button")) b.onclick = () => {
    FC.mode = b.dataset.mode;
    for (const x of $$("#fc-modes button")) x.classList.toggle("on", x === b);
  };
  stage.onpointerdown = (ev) => { start = pos(ev); stage.setPointerCapture(ev.pointerId); };
  stage.onpointermove = (ev) => {
    if (!start) return;
    const p = pos(ev);
    FC[FC.mode] = [Math.min(start[0], p[0]), Math.min(start[1], p[1]), Math.abs(p[0] - start[0]), Math.abs(p[1] - start[1])].map(v => +v.toFixed(4));
    drawBoxes();
  };
  stage.onpointerup = () => {
    start = null;
    const b = FC[FC.mode];
    if (b && (b[2] < 0.02 || b[3] < 0.02)) { FC[FC.mode] = null; drawBoxes(); }
  };
  $("#fc-clear-game").onclick = () => { FC.gameplay = null; drawBoxes(); };
  window.addEventListener("resize", () => FC && $("#fc-dialog").open && drawBoxes());
  $("#fc-save").onclick = async () => {
    if (!FC.facecam) { $("#fc-msg").textContent = "Draw the facecam box first."; return; }
    try {
      await api(`/api/jobs/${encodeURIComponent(FC.jobId)}/preset`, { method: "PUT", body: JSON.stringify({ facecam: FC.facecam, gameplay: FC.gameplay }) });
    } catch (e) { $("#fc-msg").textContent = e.message; return; }
    $("#fc-dialog").close();
    const { hl, after, jobId } = FC;
    await after?.();
    // re-render every clip of this stream that uses split screen
    const split = hl.candidates.filter(c => c.layout === "split");
    if (!split.length) { toast("Facecam saved", "ok"); return; }
    toast(`Facecam saved. Re-rendering ${plural(split.length, "split-screen clip")}…`);
    for (const c of split) {
      try { const v = await api(`/api/clips/${c.id}/render`, { method: "POST", body: "{}" }); syncLists({ ...c, ...v, job: { id: jobId } }); }
      catch (e) { toast(e.message, "bad"); }
    }
    toast("Split-screen clips re-rendered", "ok");
    if (ROUTE.view === "job" && J?.id === jobId) loadJobClips();
  };
}

// ===========================================================================
// UPLOAD helper (manual upload: copy text + open the platform's upload page)
// ===========================================================================
const PLATFORM_ICON = { youtube: "▶", tiktok: "♪", instagram: "◎" };

function postedMarks(c) {
  const p = Object.keys(c.posted || {});
  return p.length ? ` <span class="posted-marks">${p.map(k => PLATFORM_ICON[k] || "✓").join("")}</span>` : "";
}

let UP = null;

async function openUpload(clipId) {
  try { UP = await api(`/api/clips/${clipId}/upload`); } catch (e) { toast(e.message, "bad"); return; }
  fillUpload();
  if (!$("#up-dialog").open) $("#up-dialog").showModal();
}

function fillUpload() {
  $("#up-file").textContent = UP.file.split("/").pop();
  $("#up-file").title = UP.file;
  $("#up-download").href = `/api/clips/${UP.id}/file`;
  $("#up-title").value = UP.upload.title || "";
  $("#up-desc").value = UP.upload.description || "";
  $("#up-tags").value = (UP.upload.hashtags || []).join(" ");
  $("#up-msg").textContent = "";
  $("#up-platforms").replaceChildren(...UP.platforms.map(p => {
    const sec = document.createElement("section");
    sec.className = "up-pl" + (p.posted ? " done" : "");
    sec.innerHTML = `
      <div class="row tight" style="margin:0">
        <h3>${PLATFORM_ICON[p.id] || ""} ${esc(p.label)}</h3><span class="spacer"></span>
        <label class="inline small"><input type="checkbox" class="up-posted"> Posted</label>
      </div>
      <p class="muted small">${esc(p.hint)}</p>
      <div class="up-fields"></div>
      <div class="row tight"><button type="button" class="btn-accent small up-go">Copy ${esc(p.fields[0].label.toLowerCase())} &amp; open ${esc(p.label.split(" ")[0])}</button></div>`;
    $(".up-posted", sec).checked = !!p.posted;
    $(".up-posted", sec).onchange = async (ev) => {
      try {
        UP = await api(`/api/clips/${UP.id}/posted`, { method: "POST", body: JSON.stringify({ platform: p.id, posted: ev.target.checked }) });
        fillUpload();
        const posted = Object.fromEntries(UP.platforms.filter(x => x.posted).map(x => [x.id, x.posted]));
        for (const list of [J?.hl?.candidates, RV?.list, EX]) { const x = list?.find(y => y.id === UP.id); if (x) x.posted = posted; }
        if (ROUTE.view === "job" && J?.hl) renderClipGrid();
        if (ROUTE.view === "exports") renderExports();
      } catch (e) { toast(e.message, "bad"); }
    };
    const box = $(".up-fields", sec);
    for (const f of p.fields) {
      const wrap = document.createElement("div");
      wrap.className = "up-field";
      wrap.innerHTML = `<div class="row tight" style="margin:0"><span class="small">${esc(f.label)}</span>
        <span class="muted small">${f.value.length}/${f.max}</span><span class="spacer"></span>
        <button type="button" class="up-copy">Copy</button></div>`;
      const ta = document.createElement(f.name === "title" ? "input" : "textarea");
      ta.readOnly = true;
      ta.value = f.value;
      if (ta.tagName === "TEXTAREA") ta.rows = Math.min(6, f.value.split("\n").length + 1);
      wrap.append(ta);
      $(".up-copy", wrap).onclick = (ev) => copyText(f.value, ev.target);
      box.append(wrap);
    }
    $(".up-go", sec).onclick = async (ev) => {
      await copyText(p.fields[0].value, ev.target, `Copied · ${p.label} opened`);
      window.open(p.url, "_blank", "noopener");
    };
    return sec;
  }));
}

async function copyText(text, btn, done = "Copied ✓") {
  try { await navigator.clipboard.writeText(text); }
  catch {
    const t = document.createElement("textarea");
    t.value = text;
    document.body.append(t);
    t.select();
    document.execCommand("copy");
    t.remove();
  }
  if (btn) { const old = btn.textContent; btn.textContent = done; setTimeout(() => { btn.textContent = old; }, 1800); }
}

function setupUpload() {
  $("#up-save").onclick = async () => {
    const body = { title: $("#up-title").value, description: $("#up-desc").value, hashtags: $("#up-tags").value.split(/[\s,]+/).filter(Boolean) };
    try { UP = await api(`/api/clips/${UP.id}/upload`, { method: "PUT", body: JSON.stringify(body) }); fillUpload(); $("#up-msg").textContent = "Saved."; }
    catch (e) { $("#up-msg").textContent = e.message; }
  };
  $("#up-reveal").onclick = async () => {
    try { await api(`/api/clips/${UP.id}/reveal`, { method: "POST" }); $("#up-msg").textContent = "Opened the folder: drag the video into the upload page."; }
    catch (e) { $("#up-msg").textContent = e.message + " Use Download instead."; }
  };
}

// ===========================================================================
// EXPORTS
// ===========================================================================
let EX = null;

VIEWS.exports = {
  async enter() {
    try { EX = await api("/api/clips?exported=true&limit=500"); } catch (e) { toast(e.message, "bad"); EX = []; }
    renderExports();
  },
  leave() { $$("#ex-grid video").forEach(v => v.pause()); },
};

function renderExports() {
  $("#ex-empty").hidden = EX.length > 0;
  $("#ex-count").textContent = EX.length ? plural(EX.length, "video") : "";
  $("#ex-grid").replaceChildren(...EX.map(c => {
    const el = document.createElement("div");
    el.className = "ccard ex-card";
    el.innerHTML = `<div class="vid">${c.preview ? `<video src="${esc(c.preview)}#t=1" preload="metadata" muted playsinline loop></video>` : `<div class="ph"></div>`}
        <span class="len">${Math.round(c.end - c.start)} s</span></div>
      <div class="bd"><div class="tt"></div><div class="src"></div>
        <div class="acts"><button class="btn-accent a-up">Upload${postedMarks(c)}</button>
          <button class="btn-ghost a-dir" title="Show in folder">Folder</button>
          <a class="btn-ghost" href="/api/clips/${c.id}/file" download title="Download">↓</a></div></div>`;
    $(".tt", el).textContent = c.title;
    $(".src", el).textContent = `${c.job?.title || ""} · ${c.exported_to.split("/").pop()}`;
    $(".src", el).title = c.exported_to;
    const v = $("video", el);
    if (v) { el.onmouseenter = () => v.play().catch(() => {}); el.onmouseleave = () => v.pause(); }
    $(".vid", el).onclick = () => { NAV = { ids: EX.map(x => x.id), back: "#/exports" }; go(`#/clip/${c.id}`); };
    $(".a-up", el).onclick = () => openUpload(c.id);
    $(".a-dir", el).onclick = async () => {
      try { await api(`/api/clips/${c.id}/reveal`, { method: "POST" }); toast("Opened the folder", "ok"); } catch (e) { toast(e.message, "bad"); }
    };
    return el;
  }));
}

// ===========================================================================
// SETTINGS
// ===========================================================================
let ST = null;

VIEWS.settings = {
  async enter() {
    $("#st-error").hidden = true;
    $("#st-saved").textContent = "";
    $("#st-body").textContent = "Loading…";
    try { ST = await api("/api/settings"); } catch (e) { $("#st-body").textContent = e.message; return; }
    renderSettings();
  },
};

function fieldInput(f, value) {
  let input;
  if (f.type === "bool") {
    input = document.createElement("input");
    input.type = "checkbox";
    input.checked = !!value;
  } else if (f.type === "list") {
    input = document.createElement("textarea");
    input.rows = 2;
    input.value = (value || []).join(", ");
  } else if (f.type === "select" || f.type === "model") {
    input = document.createElement("select");
    const opts = f.options.map(o => [...o]);
    if (value != null && value !== "" && !opts.some(o => String(o[0]) === String(value))) opts.push([value, String(value)]);
    for (const [v, label] of opts) {
      const o = document.createElement("option");
      o.value = v;
      const have = f.type === "model" && ST.downloaded_models.includes(String(v));
      o.textContent = label + (have ? "  ✓ downloaded" : "");
      input.append(o);
    }
    input.value = value == null ? "" : String(value);
  } else {
    input = document.createElement("input");
    input.type = f.type === "number" ? "number" : "text";
    for (const k of ["min", "max", "step"]) if (f[k] != null) input[k] = f[k];
    input.value = value == null ? "" : value;
    if (f.suggest === "ollama" && ST.ollama_models) {
      const dl = document.createElement("datalist");
      dl.id = "dl-" + f.key.replace(/\./g, "-");
      for (const m of ST.ollama_models) { const o = document.createElement("option"); o.value = m; dl.append(o); }
      input.setAttribute("list", dl.id);
      input._extra = dl;
    }
  }
  input.dataset.key = f.key;
  input.dataset.type = f.type;
  return input;
}

function readInput(input) {
  if (input.dataset.type === "bool") return input.checked;
  if (input.dataset.type === "number") return input.value === "" ? null : Number(input.value);
  if (input.dataset.type === "list") return input.value.split(",").map(s => s.trim()).filter(Boolean);
  return input.value;
}

function isChanged(input) {
  const v = readInput(input), old = ST.values[input.dataset.key];
  return JSON.stringify(v ?? "") !== JSON.stringify(old ?? "") && String(v ?? "") !== String(old ?? "");
}

function renderSettings() {
  const body = $("#st-body");
  body.replaceChildren();
  $("#st-file").textContent = `Saved to ${ST.config_file}. Most changes apply right away; ones marked “restart” need a restart.`;
  const adv = $("#st-advanced").checked;
  for (const sec of ST.spec) {
    const fields = sec.fields.filter(f => adv || !f.advanced);
    if (!fields.length) continue;
    const fs = document.createElement("fieldset");
    const lg = document.createElement("legend");
    lg.textContent = sec.title;
    fs.append(lg);
    for (const f of fields) {
      const row = document.createElement("div");
      row.className = "st-row" + (f.type === "bool" ? " bool" : "");
      row.dataset.key = f.key;
      const label = document.createElement("label");
      label.textContent = f.label;
      if (f.restart) { const tag = document.createElement("span"); tag.className = "tag"; tag.textContent = "restart"; label.append(" ", tag); }
      const input = fieldInput(f, ST.values[f.key]);
      input.id = "st-" + f.key;
      label.htmlFor = input.id;
      input.addEventListener("input", () => row.classList.toggle("changed", isChanged(input)));
      input.addEventListener("change", () => row.classList.toggle("changed", isChanged(input)));
      const ctl = document.createElement("div");
      ctl.className = "ctl";
      ctl.append(input);
      if (input._extra) ctl.append(input._extra);
      const hint = document.createElement("div");
      hint.className = "hint";
      let text = f.help || "";
      if (f.type === "path") {
        const short = f.key.split(".")[1];
        if (ST.resolved_paths[short]) text = `Now: ${ST.resolved_paths[short]}` + (text ? ` · ${text}` : "");
      }
      if (f.key === "hardware.device") text = `Detected: ${ST.detected.gpu ? "GPU · " + ST.detected.gpu : "no NVIDIA GPU, CPU"} · ${text}`;
      if (f.key === "llm.model.cpu")
        text = (ST.ollama_models ? `Installed in Ollama: ${ST.ollama_models.join(", ") || "none"}` : "Ollama is not reachable at the address above") + ` · ${text}`;
      hint.textContent = text;
      const err = document.createElement("div");
      err.className = "error field-error";
      err.hidden = true;
      ctl.append(err);
      row.append(label, ctl, hint);
      fs.append(row);
    }
    body.append(fs);
  }
  showRestart(ST.restart_pending);
}

function showRestart(pending) {
  $("#st-restart").hidden = !pending.length;
  $("#st-restart-text").textContent = `Restart needed for: ${pending.join(", ")}. `;
}

async function saveSettings(ev) {
  ev.preventDefault();
  $("#st-error").hidden = true;
  for (const e of $$(".field-error")) e.hidden = true;
  const changes = {};
  for (const input of $$("#st-body [data-key]")) {
    if (!input.dataset.type) continue;
    if (isChanged(input)) changes[input.dataset.key] = readInput(input);
  }
  if (!Object.keys(changes).length) { $("#st-saved").textContent = "Nothing changed."; return; }
  const res = await fetch("/api/settings", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ values: changes }) });
  const data = await res.json();
  if (!res.ok) {
    const d = data.detail || {};
    $("#st-error").textContent = d.message || d || "Could not save.";
    $("#st-error").hidden = false;
    for (const [k, msg] of Object.entries(d.errors || {})) {
      const el = document.querySelector(`.st-row[data-key="${k}"] .field-error`);
      if (el) { el.textContent = msg; el.hidden = false; el.closest(".st-row").scrollIntoView({ block: "center" }); }
    }
    return;
  }
  ST = data;
  renderSettings();
  $("#st-saved").textContent = "";
  toast(`Saved ${plural(Object.keys(changes).length, "setting")}`, "ok");
  loadSystem();
}

async function restartApp() {
  try { await api("/api/restart", { method: "POST" }); } catch (e) { toast(e.message, "bad"); return; }
  $("#st-restart-text").textContent = "Restarting… ";
  $("#st-restart-btn").disabled = true;
  await new Promise(r => setTimeout(r, 1500));
  for (let i = 0; i < 60; i++) {
    try { await api("/api/system"); location.reload(); return; } catch {}
    await new Promise(r => setTimeout(r, 1000));
  }
  toast("Clipper did not come back. Check the terminal where it runs.", "bad");
}

function setupSettings() {
  $("#st-advanced").onchange = () => ST && renderSettings();
  $("#settings-form").onsubmit = saveSettings;
  $("#st-reset").onclick = () => { if (ST) { renderSettings(); $("#st-saved").textContent = "Changes undone."; } };
  $("#st-restart-btn").onclick = restartApp;
}

// ===========================================================================
// init
// ===========================================================================
for (const b of $$("dialog [data-close]")) b.onclick = () => b.closest("dialog").close();
setupHome();
setupJobPage();
setupTimeline();
setupTranscript();
setupReview();
setupEditor();
setupCrop();
setupFacecam();
setupUpload();
setupSettings();
window.addEventListener("hashchange", route);
(async () => {
  try { CAP_STYLES = await api("/api/caption_styles"); } catch {}
  try { await loadSystem(); } catch (e) { toast("Clipper's server is not answering: " + e.message, "bad"); }
  await refreshJobs();
  route();
})();
