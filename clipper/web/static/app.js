// Clipper UI: jobs list with per-step progress. Polls the API while anything is active.
"use strict";

const $ = (sel, root = document) => root.querySelector(sel);
let PIPELINE = [];
let pollTimer = null;

async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...opts,
  });
  if (!res.ok) {
    let detail = res.statusText;
    try { detail = (await res.json()).detail || detail; } catch {}
    throw new Error(detail);
  }
  return res.status === 204 ? null : res.json();
}

// ---- system / header ------------------------------------------------------
async function loadSystem() {
  const info = await api("/api/system");
  PIPELINE = info.pipeline;
  const s = info.system;
  const badge = $("#device");
  if (s.device === "cuda") {
    badge.textContent = `GPU · ${s.gpu_name || "NVIDIA"}`;
    badge.className = "badge gpu";
  } else {
    badge.textContent = "CPU mode";
    badge.className = "badge cpu";
  }
  if (info.paths) {
    $("#data-dir").textContent = `Saving to ${info.paths.data_dir}  ·  models in ${info.paths.models_dir}`;
    $("#data-dir").title = "Change paths.data_dir in config.yaml";
  }
  badge.title = `Encoder: ${s.encoder} · ffmpeg ${s.ffmpeg_version || "missing"} · ${s.os}`;

  const box = $("#warnings");
  box.replaceChildren();
  const notes = [...s.warnings];
  if (info.yt_dlp && info.yt_dlp.message) notes.push(info.yt_dlp.message);
  for (const w of notes) {
    const div = document.createElement("div");
    div.className = "warning" + (w.startsWith("ffmpeg") ? " bad" : "");
    div.textContent = w;
    box.append(div);
  }
}

function fmtDur(s) {
  s = Math.floor(s);
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), sec = s % 60;
  return `${h}:${String(m).padStart(2, "0")}:${String(sec).padStart(2, "0")}`;
}

// ---- jobs -----------------------------------------------------------------
const STATUS_TEXT = {
  queued: "Queued", running: "Running", done: "Done", failed: "Failed",
  blocked: "Paused", cancelled: "Cancelled",
};

function renderJob(job) {
  const el = $("#job-tpl").content.firstElementChild.cloneNode(true);
  el.dataset.id = job.id;
  const plat = $(".platform", el);
  plat.textContent = job.platform || "?";
  plat.classList.add(job.platform || "");
  $(".title", el).textContent = job.title || job.id;
  const st = $(".status", el);
  st.textContent = STATUS_TEXT[job.status] || job.status;
  st.classList.add(job.status);
  $(".source", el).textContent = job.source;

  const m = job.meta || {};
  const bits = [];
  if (m.streamer) bits.push(m.streamer);
  if (m.date) bits.push(new Date(m.date).toLocaleDateString());
  if (m.duration) bits.push(fmtDur(m.duration));
  const o = job.options || {};
  if (o.start != null || o.end != null)
    bits.push(`range ${fmtDur(o.start || 0)}–${o.end != null ? fmtDur(o.end) : "end"}`);
  if (m.chat_messages != null) bits.push(`${m.chat_messages.toLocaleString()} chat msgs`);
  if (m.viewer_clips != null && job.platform === "twitch") bits.push(`${m.viewer_clips} viewer clips`);
  $(".meta", el).textContent = bits.join(" · ");
  const wl = $(".warns", el);
  for (const w of m.warnings || []) {
    const li = document.createElement("li");
    li.textContent = w;
    wl.append(li);
  }

  const active = job.status === "queued" || job.status === "running";
  $(".resume", el).hidden = active || job.status === "done";
  $(".cancel", el).hidden = !active;
  $(".delete", el).hidden = active;

  const labels = Object.fromEntries(PIPELINE.map(p => [p.name, p.label]));
  const ol = $(".steps", el);
  for (const s of job.steps) {
    const li = document.createElement("li");
    li.className = `step ${s.status}`;
    li.innerHTML = `<div class="name"><span class="dot"></span><span class="lbl"></span></div>
                    <div class="msg"></div><div class="bar"><i></i></div>`;
    $(".lbl", li).textContent = labels[s.step] || s.step;
    $(".msg", li).textContent = s.message || (s.status === "running" ? `${Math.round(s.progress * 100)}%` : "");
    $(".bar > i", li).style.width = `${Math.round((s.status === "done" ? 1 : s.progress) * 100)}%`;
    if (!active && (s.status === "done" || s.status === "failed")) {
      const b = document.createElement("button");
      b.className = "rerun";
      b.textContent = "↻";
      b.title = "Rerun this step and everything after it";
      b.onclick = () => act(() => api(`/api/jobs/${job.id}/rerun/${s.step}`, { method: "POST" }));
      li.append(b);
    }
    ol.append(li);
  }
  if (job.error) {
    const p = $(".error", el);
    p.hidden = false;
    p.textContent = job.error;
    if (job.status === "blocked") p.style.color = "var(--warn)";
  }

  const trDone = job.steps.some(s => s.step === "transcribe" && s.status === "done");
  $(".transcript", el).hidden = !trDone;
  $(".transcript", el).onclick = () => openTranscript(job);
  $(".resume", el).onclick = () => act(() => api(`/api/jobs/${job.id}/resume`, { method: "POST" }));
  $(".cancel", el).onclick = () => act(() => api(`/api/jobs/${job.id}/cancel`, { method: "POST" }));
  $(".delete", el).onclick = () => {
    if (confirm("Delete this job and all its downloaded files?"))
      act(() => api(`/api/jobs/${job.id}`, { method: "DELETE" }));
  };
  return el;
}

async function act(fn) {
  try { await fn(); } catch (e) { alert(e.message); }
  refresh();
}

async function refresh() {
  clearTimeout(pollTimer);
  let jobs = [];
  try {
    jobs = await api("/api/jobs");
  } catch (e) {
    console.error(e);
  }
  $("#jobs").replaceChildren(...jobs.map(renderJob));
  $("#empty").hidden = jobs.length > 0;
  const anyActive = jobs.some(j => j.status === "queued" || j.status === "running");
  pollTimer = setTimeout(refresh, anyActive ? 1000 : 5000);
}

// ---- new job dialog -------------------------------------------------------
function setupDialog() {
  const dlg = $("#new-job-dialog");
  const err = $("#form-error");
  $("#new-job").onclick = () => {
    err.hidden = true;
    $("#source").value = "";
    $("#range-start").value = "";
    $("#range-end").value = "";
    dlg.showModal();
  };
  $("#cancel-new").onclick = () => dlg.close();
  $("#new-job-form").onsubmit = async (ev) => {
    ev.preventDefault();
    err.hidden = true;
    try {
      await api("/api/jobs", { method: "POST", body: JSON.stringify({
        source: $("#source").value,
        start: $("#range-start").value || null,
        end: $("#range-end").value || null,
      }) });
      dlg.close();
      refresh();
    } catch (e) {
      err.textContent = e.message;
      err.hidden = false;
    }
  };
}

// ---- transcript viewer ----------------------------------------------------
let TR = null;   // {segments, offset, els}

function escapeHtml(s) {
  return s.replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

async function openTranscript(job) {
  const dlg = $("#tr-dialog");
  const audio = $("#tr-audio");
  $("#tr-title").textContent = job.title || job.id;
  $("#tr-list").textContent = "Loading…";
  $("#tr-q").value = "";
  audio.src = `/api/jobs/${job.id}/audio`;
  dlg.showModal();
  let data;
  try { data = await api(`/api/jobs/${job.id}/transcript`); }
  catch (e) { $("#tr-list").textContent = e.message; return; }
  TR = { segments: data.segments, offset: data.offset || 0, els: [] };
  $("#tr-title").textContent = `${job.title || job.id} · ${data.language || "?"} · ${data.model}`;
  renderTranscript("");
}

function renderTranscript(q) {
  const list = $("#tr-list");
  const needle = q.trim().toLowerCase();
  const frag = document.createDocumentFragment();
  TR.els = [];
  let hits = 0;
  for (const seg of TR.segments) {
    if (needle && !seg.text.toLowerCase().includes(needle)) continue;
    hits++;
    const row = document.createElement("div");
    row.className = "tr-row";
    row.dataset.start = seg.start;
    row.dataset.end = seg.end;
    let html = escapeHtml(seg.text);
    if (needle) {
      const re = new RegExp(needle.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"), "gi");
      html = html.replace(re, m => `<mark>${m}</mark>`);
    }
    row.innerHTML = `<span class="tr-t">${fmtDur(seg.start)}</span><span>${html}</span>`;
    row.onclick = () => {
      const a = $("#tr-audio");
      a.currentTime = Math.max(0, seg.start - TR.offset - 0.3);
      a.play();
    };
    frag.append(row);
    TR.els.push(row);
  }
  list.replaceChildren(frag);
  $("#tr-count").textContent = needle ? `${hits} match${hits === 1 ? "" : "es"}` : `${TR.segments.length} lines`;
}

function setupTranscript() {
  const dlg = $("#tr-dialog");
  const audio = $("#tr-audio");
  $("#tr-close").onclick = () => dlg.close();
  dlg.addEventListener("close", () => { audio.pause(); audio.removeAttribute("src"); audio.load(); });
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

loadSystem().then(refresh);
setupTranscript();
setupDialog();
