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

  const hlDone = job.steps.some(s => s.step === "score" && s.status === "done");
  $(".highlights", el).hidden = !hlDone;
  $(".highlights", el).onclick = () => openHighlights(job);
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

// ---- highlights -------------------------------------------------------------
let HL = null;   // {data, job, stopAt}
const SIG_LABEL = { chat: "chat", viewer_clips: "viewer clips", audio: "loudness", llm: "AI" };
const SIG_COLOR = { chat: "#a78bfa", viewer_clips: "#f472b6", audio: "#38bdf8", llm: "#facc15" };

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

async function openHighlights(job) {
  const dlg = $("#hl-dialog");
  $("#hl-title").textContent = job.title || job.id;
  $("#hl-list").textContent = "Loading…";
  $("#hl-audio").src = `/api/jobs/${job.id}/audio`;
  dlg.showModal();
  let data;
  try { data = await api(`/api/jobs/${job.id}/highlights`); }
  catch (e) { $("#hl-list").textContent = e.message; return; }
  HL = { data, job, stopAt: null, sel: 0 };
  $("#hl-facecam").hidden = !data.has_video;
  $("#hl-export-status").textContent = "";
  pollExport();
  const w = data.scores?.weights || {};
  $("#hl-legend").innerHTML = "Signals: " + Object.entries(w).map(([k, v]) =>
    `<span class="sig-dot" style="background:${SIG_COLOR[k] || "#888"}"></span>${SIG_LABEL[k] || k} ${Math.round(v * 100)}%`
  ).join(" &nbsp; ") + " &nbsp;·&nbsp; click the chart to listen there";
  drawChart();
  renderCandidates();
  selectRow(0, false);
}

function drawChart() {
  const cv = $("#hl-chart");
  const s = HL?.data.scores;
  if (!s) { cv.hidden = true; return; }
  cv.hidden = false;
  const dpr = window.devicePixelRatio || 1;
  const W = cv.clientWidth, H = 110;
  cv.width = W * dpr; cv.height = H * dpr;
  const g = cv.getContext("2d");
  g.scale(dpr, dpr);
  g.clearRect(0, 0, W, H);
  const n = s.combined.length;
  const x = i => (i / Math.max(1, n - 1)) * W;
  const y = v => H - 14 - v * (H - 24);
  const max = Math.max(...s.combined, 0.01);
  // individual signals, faint
  for (const k of Object.keys(s.weights || {})) {
    if (!s[k]) continue;
    g.strokeStyle = (SIG_COLOR[k] || "#888") + "55";
    g.lineWidth = 1;
    g.beginPath();
    s[k].forEach((v, i) => (i ? g.lineTo(x(i), y(v)) : g.moveTo(x(i), y(v))));
    g.stroke();
  }
  // combined, filled
  g.fillStyle = "#8b5cf633";
  g.strokeStyle = "#8b5cf6";
  g.lineWidth = 1.5;
  g.beginPath();
  g.moveTo(0, y(0));
  s.combined.forEach((v, i) => g.lineTo(x(i), y(v / max)));
  g.lineTo(W, y(0));
  g.closePath();
  g.fill();
  g.beginPath();
  s.combined.forEach((v, i) => (i ? g.lineTo(x(i), y(v / max)) : g.moveTo(x(i), y(v / max))));
  g.stroke();
  // candidates
  const tx = t => ((t - s.t0) / (n * s.bin)) * W;
  g.font = "10px system-ui";
  g.textAlign = "center";
  for (const c of HL.data.candidates) {
    g.fillStyle = "#22c55e44";
    g.fillRect(tx(c.start), 0, Math.max(2, tx(c.end) - tx(c.start)), H - 14);
    g.fillStyle = "#e6e8ec";
    g.fillText(String(c.rank), tx(c.peak), 10);
  }
  // time axis
  g.fillStyle = "#8b919c";
  const total = n * s.bin;
  for (let k = 0; k <= 6; k++) {
    const t = s.t0 + (total * k) / 6;
    g.textAlign = k === 0 ? "left" : k === 6 ? "right" : "center";
    g.fillText(fmtDur(t), (k / 6) * W, H - 2);
  }
  // playhead
  const a = $("#hl-audio");
  if (!isNaN(a.currentTime) && a.currentTime > 0) {
    g.fillStyle = "#ef4444";
    g.fillRect(tx(a.currentTime + s.t0), 0, 1.5, H - 14);
  }
  cv.onclick = (ev) => {
    const r = cv.getBoundingClientRect();
    const t = s.t0 + ((ev.clientX - r.left) / r.width) * total;
    playRange(t - s.t0, null);
  };
}

function playRange(audioStart, audioEnd) {
  const a = $("#hl-audio");
  HL.stopAt = audioEnd;
  a.currentTime = Math.max(0, audioStart);
  a.play();
}

function renderCandidates() {
  const list = $("#hl-list");
  const cands = HL.data.candidates;
  if (!cands.length) { list.textContent = "No highlights found."; return; }
  const top = Math.max(...cands.map(c => c.score), 0.001);
  const off = HL.data.scores?.t0 || 0;
  updateExportButton();
  list.replaceChildren(...cands.map(c => {
    const el = document.createElement("div");
    el.className = "hl-row";
    const link = sourceLink(HL.job, c.start);
    const chips = Object.entries(c.signals).filter(([, v]) => v >= 0.2).map(([k, v]) =>
      `<span class="chip" style="border-color:${SIG_COLOR[k]}88">${SIG_LABEL[k] || k} ${Math.round(v * 100)}</span>`).join("");
    el.innerHTML = `
      <div class="hl-rank">${c.rank}</div>
      <div class="hl-video">${c.preview
        ? `<video src="${c.preview}" controls playsinline preload="metadata"></video>`
        : `<div class="no-preview muted small">${HL.data.has_video ? "Not rendered yet" : "Video not downloaded yet"}</div>`}
        <select class="layout" title="Layout">
          <option value="blur">Blurred fill</option><option value="split">Split screen</option><option value="face">Follow face</option>
        </select>
      </div>
      <div class="hl-main">
        <div class="hl-top"><b class="hl-t"></b><span class="spacer"></span>
          <span class="muted small">${fmtDur(c.start)} – ${fmtDur(c.end)} · ${Math.round(c.end - c.start)} s</span></div>
        <div class="hl-reason muted"></div>
        <div class="hl-meta"><span class="score-bar"><i style="width:${Math.round((c.score / top) * 100)}%"></i></span>${chips}</div>
        <details><summary>Transcript</summary><p class="hl-text"></p></details>
      </div>
      <div class="hl-actions">
        <span class="pill st-${c.status}">${STATUS_LABEL[c.status] || c.status}</span>
        <button class="approve ok" title="Approve (A)">✓ Approve</button>
        <button class="reject bad" title="Reject (R)">✕ Reject</button>
        <button class="edit" title="Edit (E)">✎ Edit</button>
        ${c.exported_to ? `<button class="upload primary" title="Copy the text and open YouTube / TikTok / Instagram (U)">Upload${postedMarks(c)}</button>` : ""}
        <button class="play">▶ Audio</button>
        ${link ? `<a class="src" target="_blank" rel="noopener">Open VOD</a>` : ""}
      </div>`;
    $(".hl-t", el).textContent = c.title;
    $(".hl-reason", el).textContent = c.reason;
    $(".hl-text", el).textContent = c.transcript || "(no speech)";
    if (link) $(".src", el).href = link;
    $(".play", el).onclick = () => playRange(c.start - off, c.end - off);
    $(".approve", el).onclick = () => setStatus(c, c.status === "approved" ? "candidate" : "approved");
    $(".reject", el).onclick = () => setStatus(c, c.status === "rejected" ? "candidate" : "rejected");
    $(".edit", el).onclick = () => openEditor(c.id);
    if (c.exported_to) $(".upload", el).onclick = () => openUpload(c.id);
    el.classList.add(`st-${c.status}`);
    el.onclick = (ev) => { if (!ev.target.closest("button, select, video, a, details")) selectRow(HL.data.candidates.indexOf(c)); };
    const sel = $(".layout", el);
    sel.value = c.layout || "blur";
    sel.disabled = !HL.data.has_video;
    sel.onchange = () => rerenderClip(c, sel.value, el);
    return el;
  }));
}

const STATUS_LABEL = { candidate: "New", approved: "Approved", rejected: "Rejected" };

async function setStatus(c, status) {
  try {
    await api(`/api/clips/${c.id}`, { method: "PATCH", body: JSON.stringify({ status }) });
    c.status = status;
  } catch (e) { alert(e.message); return; }
  const i = HL.data.candidates.indexOf(c);
  renderCandidates();
  selectRow(i, false);
}

function selectRow(i, scroll = true) {
  const rows = [...document.querySelectorAll("#hl-list .hl-row")];
  if (!rows.length) return;
  HL.sel = Math.max(0, Math.min(rows.length - 1, i));
  rows.forEach((r, k) => r.classList.toggle("sel", k === HL.sel));
  if (scroll) rows[HL.sel].scrollIntoView({ block: "nearest" });
}

function updateExportButton() {
  const n = HL.data.candidates.filter(c => c.status === "approved").length;
  const b = $("#hl-export");
  b.hidden = !HL.data.has_video;
  b.disabled = !n;
  b.textContent = `Export approved (${n})`;
}

async function startExport() {
  try { await api(`/api/jobs/${HL.job.id}/export`, { method: "POST" }); }
  catch (e) { alert(e.message); return; }
  pollExport();
}

async function pollExport() {
  if (!HL) return;
  let st;
  try { st = await api(`/api/jobs/${HL.job.id}/export`); } catch { return; }
  const box = $("#hl-export-status");
  const bar = $("#hl-export-bar");
  if (st.state === "running") {
    const secs = Math.max(0, Math.round(Date.now() / 1000 - st.started_at));
    box.textContent = `${st.message} · ${Math.floor(secs / 60)}:${String(secs % 60).padStart(2, "0")}`;
    bar.hidden = false;
    $("progress", bar).value = (st.done + (st.clip_progress || 0)) / st.total;
    $("#hl-export").disabled = true;
    $("#hl-export").textContent = `Exporting ${st.done + 1}/${st.total}…`;
    setTimeout(pollExport, 1000);
  } else if (st.state === "done" || st.state === "failed" || st.state === "cancelled") {
    bar.hidden = true;
    box.textContent = st.message + (st.folder ? ` → ${st.folder}` : "") + (st.errors?.length ? ` (${st.errors.join("; ")})` : "");
    box.title = (st.files || []).join("\n");
    updateExportButton();
    if (st.state === "done" && HL.exportSeen !== st.finished_at) {
      // refresh rows so exported clips get their Upload button
      HL.exportSeen = st.finished_at;
      try {
        const fresh = await api(`/api/jobs/${HL.job.id}/highlights`);
        HL.data.candidates = fresh.candidates;
        renderCandidates();
        selectRow(HL.sel ?? 0, false);
      } catch { /* keep the old list */ }
    }
  } else {
    box.textContent = "";
    bar.hidden = true;
  }
}

function hlKeys(ev) {
  if (!HL || !$("#hl-dialog").open || $("#ed-dialog").open || $("#fc-dialog").open) return;
  if (ev.target.closest("input, textarea, select")) return;
  const c = HL.data.candidates[HL.sel ?? 0];
  const k = ev.key.toLowerCase();
  if (k === "arrowdown" || k === "j") { selectRow((HL.sel ?? -1) + 1); ev.preventDefault(); }
  else if (k === "arrowup" || k === "k") { selectRow((HL.sel ?? 1) - 1); ev.preventDefault(); }
  else if (!c) return;
  else if (k === "a") setStatus(c, c.status === "approved" ? "candidate" : "approved");
  else if (k === "r") setStatus(c, c.status === "rejected" ? "candidate" : "rejected");
  else if (k === "e" || k === "enter") { openEditor(c.id); ev.preventDefault(); }
  else if (k === "u" && c.exported_to) openUpload(c.id);
  else if (k === " ") {
    const v = document.querySelectorAll("#hl-list .hl-row")[HL.sel ?? 0]?.querySelector("video");
    if (v) { v.paused ? v.play() : v.pause(); ev.preventDefault(); }
  }
}

async function rerenderClip(c, layout, el) {
  if (layout === "split" && !HL.data.preset?.facecam) {
    alert("Draw the facecam box first (Facecam… button at the top).");
    $(".layout", el).value = c.layout || "blur";
    return;
  }
  const box = $(".hl-video", el);
  box.classList.add("busy");
  $(".layout", el).disabled = true;
  try {
    const updated = await api(`/api/clips/${c.id}/render`, { method: "POST", body: JSON.stringify({ layout }) });
    Object.assign(c, updated);
    const old = $("video, .no-preview", box);
    const v = document.createElement("video");
    v.src = updated.preview; v.controls = true; v.playsInline = true; v.preload = "metadata";
    old.replaceWith(v);
  } catch (e) {
    alert(e.message);
    $(".layout", el).value = c.layout || "blur";
  } finally {
    box.classList.remove("busy");
    $(".layout", el).disabled = false;
  }
}

// ---- facecam box editor ----------------------------------------------------
let FC = null;   // {facecam, gameplay}

function openFacecam() {
  const top = HL.data.candidates[0];
  if (!top) return;
  FC = { facecam: HL.data.preset?.facecam || null, gameplay: HL.data.preset?.gameplay || null };
  $("#fc-msg").textContent = "";
  $("#fc-note").textContent = HL.data.preset?.auto && FC.facecam
    ? "This box was guessed automatically. Check that it covers the whole webcam." : "";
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
    Object.assign(el.style, {
      left: `${b[0] * img.clientWidth}px`, top: `${b[1] * img.clientHeight}px`,
      width: `${b[2] * img.clientWidth}px`, height: `${b[3] * img.clientHeight}px`,
    });
  }
}

function setupFacecam() {
  const stage = $("#fc-stage"), img = $("#fc-img");
  let start = null;
  const pos = (ev) => {
    const r = img.getBoundingClientRect();
    return [Math.min(1, Math.max(0, (ev.clientX - r.left) / r.width)),
            Math.min(1, Math.max(0, (ev.clientY - r.top) / r.height))];
  };
  const mode = () => document.querySelector('input[name="fc-mode"]:checked').value;
  stage.onpointerdown = (ev) => { start = pos(ev); stage.setPointerCapture(ev.pointerId); };
  stage.onpointermove = (ev) => {
    if (!start) return;
    const p = pos(ev);
    FC[mode()] = [Math.min(start[0], p[0]), Math.min(start[1], p[1]),
                  Math.abs(p[0] - start[0]), Math.abs(p[1] - start[1])].map(v => +v.toFixed(4));
    drawBoxes();
  };
  stage.onpointerup = () => {
    start = null;
    const b = FC[mode()];
    if (b && (b[2] < 0.02 || b[3] < 0.02)) { FC[mode()] = null; drawBoxes(); }
  };
  $("#fc-clear-game").onclick = () => { FC.gameplay = null; drawBoxes(); };
  $("#fc-close").onclick = () => $("#fc-dialog").close();
  window.addEventListener("resize", () => FC && drawBoxes());
  $("#fc-save").onclick = async () => {
    if (!FC.facecam) { $("#fc-msg").textContent = "Draw the facecam box first."; return; }
    try {
      HL.data.preset = await api(`/api/jobs/${HL.job.id}/preset`, { method: "PUT", body: JSON.stringify(FC) });
    } catch (e) { $("#fc-msg").textContent = e.message; return; }
    $("#fc-dialog").close();
    // re-render every clip that uses split screen
    const rows = [...document.querySelectorAll(".hl-row")];
    for (const [i, c] of HL.data.candidates.entries()) {
      if (c.layout === "split" && rows[i]) await rerenderClip(c, "split", rows[i]);
    }
  };
}

function setupHighlights() {
  const dlg = $("#hl-dialog");
  const a = $("#hl-audio");
  $("#hl-close").onclick = () => dlg.close();
  $("#hl-facecam").onclick = openFacecam;
  $("#hl-export").onclick = startExport;
  $("#hl-export-cancel").onclick = async () => {
    if (!confirm("Stop the export? Clips already exported stay in the folder.")) return;
    try { await api(`/api/jobs/${HL.job.id}/export/cancel`, { method: "POST" }); } catch (e) { alert(e.message); }
  };
  document.addEventListener("keydown", hlKeys);
  dlg.addEventListener("close", () => { a.pause(); a.removeAttribute("src"); a.load(); HL = null; });
  a.ontimeupdate = () => {
    if (!HL) return;
    if (HL.stopAt != null && a.currentTime >= HL.stopAt) { a.pause(); HL.stopAt = null; }
    drawChart();
  };
  window.addEventListener("resize", () => HL && drawChart());
}

// ---- clip editor ------------------------------------------------------------
let ED = null;      // {clip, edit, words, wordsDirty, styles}
let CAP_STYLES = null;

async function openEditor(clipId) {
  if (!CAP_STYLES) CAP_STYLES = await api("/api/caption_styles");
  let clip;
  try { clip = await api(`/api/clips/${clipId}`); } catch (e) { alert(e.message); return; }
  ED = { clip, edit: structuredClone(clip.edit), words: structuredClone(clip.words), wordsDirty: false,
         start: clip.start, end: clip.end, layout: clip.layout || "blur" };
  const sel = $("#ed-cap-style");
  sel.replaceChildren(...[...CAP_STYLES.styles.map(s => [s.id, s.label]), ["none", "No captions"]].map(([v, l]) => {
    const o = document.createElement("option"); o.value = v; o.textContent = l; return o;
  }));
  fillEditor();
  if (!$("#ed-dialog").open) $("#ed-dialog").showModal();
}

function fillEditor() {
  const c = ED.clip;
  const idx = HL ? HL.data.candidates.findIndex(x => x.id === c.id) : -1;
  $("#ed-h").textContent = `Edit clip #${c.rank}` + (idx >= 0 ? ` (${idx + 1}/${HL.data.candidates.length})` : "");
  const st = $("#ed-status");
  st.textContent = STATUS_LABEL[c.status] || c.status;
  st.className = `pill st-${c.status}`;
  $("#ed-title").value = c.title || "";
  $("#ed-layout").value = ED.layout;
  $("#ed-cap-style").value = ED.edit.captions.style || "none";
  $("#ed-cap-pos").value = ED.edit.captions.position;
  const v = $("#ed-video");
  if (c.preview && v.getAttribute("src") !== c.preview) v.src = c.preview;
  if (!c.preview) v.removeAttribute("src");
  $("#ed-msg").textContent = c.preview ? "" : "Not rendered yet: Save & re-render.";
  updateTrim();
  updateCropInfo();
  renderWords();
  renderTexts();
  drawOverlay();
}

function updateTrim() {
  $("#ed-start").textContent = fmtDur(ED.start) + "." + String(Math.round((ED.start % 1) * 10) % 10);
  $("#ed-end").textContent = fmtDur(ED.end) + "." + String(Math.round((ED.end % 1) * 10) % 10);
  const len = ED.end - ED.start;
  $("#ed-len").textContent = `· ${len.toFixed(1)} s`;
  const L = ED.clip.limits;
  $("#ed-limits").textContent = `Downloaded video: ${fmtDur(L.min)} – ${fmtDur(L.max)}. `
    + (len < ED.clip.clip_limits.min_s || len > ED.clip.clip_limits.max_s
       ? `Outside your usual ${ED.clip.clip_limits.min_s}–${ED.clip.clip_limits.max_s} s length.` : "");
}

function trim(which, delta) {
  const L = ED.clip.limits;
  if (which === "start") ED.start = Math.min(ED.end - 1, Math.max(L.min, +(ED.start + delta).toFixed(2)));
  else ED.end = Math.max(ED.start + 1, Math.min(L.max, +(ED.end + delta).toFixed(2)));
  updateTrim();
  renderWords();
}

function updateCropInfo() {
  const c = ED.edit.crop;
  const lay = ED.layout;
  $("#ed-crop-btn").disabled = !(lay === "blur" || lay === "crop");
  $("#ed-crop-clear").disabled = !c;
  $("#ed-crop-info").textContent =
    lay === "crop" ? (c ? "Your 9:16 window fills the screen." : "Click Crop… and place the 9:16 window.")
    : lay === "blur" ? (c ? "Only the cropped area is shown, with a blurred copy behind it." : "Whole frame. Crop… to show only part of it.")
    : lay === "split" ? "Facecam and gameplay boxes are set per streamer (Facecam… in Highlights)."
    : "The window follows the biggest face automatically.";
}

// words: inline editable chips
function renderWords() {
  const box = $("#ed-words");
  const src = ED.wordsDirty ? "edited (unsaved)" : ({ fast: "quick transcript", edited: "corrected by you" }[ED.clip.words_source]
              || (ED.clip.words_source || "").replace("accurate:", "accurate · "));
  $("#ed-words-src").textContent = `Words: ${src}`;
  const vis = ED.words.filter(w => w.end > ED.start && w.start < ED.end);
  box.replaceChildren(...vis.map(w => {
    const i = document.createElement("input");
    i.value = w.word;
    i.size = Math.max(2, w.word.length);
    i.title = `${fmtDur(w.start)} (${(w.start - ED.start).toFixed(1)} s)`;
    i.oninput = () => { w.word = i.value; i.size = Math.max(2, i.value.length); ED.wordsDirty = true; };
    i.onfocus = () => { const v = $("#ed-video"); if (v.src) { v.currentTime = Math.max(0, w.start - ED.clip.start); } };
    return i;
  }));
  if (!vis.length) box.textContent = "No speech in this clip.";
}

// text overlays
function renderTexts() {
  const box = $("#ed-texts");
  box.replaceChildren(...ED.edit.texts.map((t, i) => {
    const row = document.createElement("div");
    row.className = "text-row";
    row.innerHTML = `
      <input class="t-text" placeholder="Your text">
      <div class="t-opts">
        <select class="t-font">${CAP_STYLES.fonts.map(f => `<option>${f}</option>`).join("")}</select>
        <label class="inline small">Size <input class="t-size" type="number" min="20" max="300" step="2"></label>
        <input class="t-color" type="color">
        <select class="t-style"><option value="outline">Outline</option><option value="box">Box</option><option value="plain">Plain</option></select>
        <label class="inline small">from <input class="t-start" type="number" min="0" step="0.5"> s</label>
        <label class="inline small">to <input class="t-end" type="number" min="0" step="0.5" placeholder="end"> s</label>
        <button type="button" class="t-del bad" title="Remove">✕</button>
      </div>`;
    const bind = (sel, key, conv = v => v) => {
      const el = $(sel, row);
      el.value = t[key] ?? "";
      el.oninput = () => { t[key] = conv(el.value); drawOverlay(); };
    };
    bind(".t-text", "text");
    bind(".t-font", "font");
    bind(".t-size", "size", Number);
    bind(".t-color", "color");
    bind(".t-style", "style");
    bind(".t-start", "start", Number);
    bind(".t-end", "end", v => (v === "" ? null : Number(v)));
    $(".t-del", row).onclick = () => { ED.edit.texts.splice(i, 1); renderTexts(); drawOverlay(); };
    return row;
  }));
}

function addText(text) {
  ED.edit.texts.push({ text, x: 0.5, y: 0.18, size: 80, color: "#FFFFFF", style: "box", font: "Anton", start: 0, end: null });
  renderTexts();
  drawOverlay();
}

// overlay on the preview: draggable texts + caption line (approximate; the render is exact)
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
    makeDraggable(line, (x, y) => { ED.edit.captions.position = +Math.min(0.92, Math.max(0.08, y)).toFixed(3);
                                     $("#ed-cap-pos").value = ED.edit.captions.position; line.style.top = `${y * 100}%`; }, true);
    ov.append(line);
  }
  ED.edit.texts.forEach(t => {
    if (!t.text) return;
    const d = document.createElement("div");
    d.className = "ov-text" + (t.style === "box" ? " box" : t.style === "plain" ? " plain" : "");
    d.textContent = t.text;
    Object.assign(d.style, { left: `${t.x * 100}%`, top: `${t.y * 100}%`, fontFamily: `"${t.font}"`,
                             fontSize: `${t.size * k}px`, color: t.color });
    makeDraggable(d, (x, y) => { t.x = +x.toFixed(3); t.y = +y.toFixed(3);
                                 d.style.left = `${x * 100}%`; d.style.top = `${y * 100}%`; });
    ov.append(d);
  });
}

function makeDraggable(el, onMove, vertical = false) {
  el.onpointerdown = (ev) => {
    ev.preventDefault();
    el.setPointerCapture(ev.pointerId);
    const r = $("#ed-overlay").getBoundingClientRect();
    const move = (e) => {
      const x = Math.min(1, Math.max(0, (e.clientX - r.left) / r.width));
      const y = Math.min(1, Math.max(0, (e.clientY - r.top) / r.height));
      onMove(vertical ? 0.5 : x, y);
    };
    el.onpointermove = move;
    el.onpointerup = () => { el.onpointermove = null; };
  };
}

async function saveEditor(render = true) {
  const c = ED.clip;
  const body = { title: $("#ed-title").value, start: ED.start, end: ED.end, layout: ED.layout,
                 edit: { captions: { style: $("#ed-cap-style").value, position: Number($("#ed-cap-pos").value) },
                         texts: ED.edit.texts, crop: ED.edit.crop } };
  if (ED.wordsDirty) body.words = ED.words;
  $("#ed-msg").textContent = "Saving…";
  try {
    ED.clip = await api(`/api/clips/${c.id}`, { method: "PATCH", body: JSON.stringify(body) });
    ED.words = structuredClone(ED.clip.words);
    ED.wordsDirty = false;
    if (render) {
      $("#ed-msg").textContent = "Rendering preview…";
      $("#ed-render").disabled = true;
      const view = await api(`/api/clips/${c.id}/render`, { method: "POST", body: "{}" });
      ED.clip = { ...ED.clip, ...view };
      $("#ed-video").src = view.preview;
    }
    $("#ed-msg").textContent = render ? "Saved and rendered." : "Saved.";
    syncListClip();
  } catch (e) {
    $("#ed-msg").textContent = e.message;
  } finally {
    $("#ed-render").disabled = false;
  }
  renderWords();
}

function syncListClip() {
  if (!HL) return;
  const i = HL.data.candidates.findIndex(x => x.id === ED.clip.id);
  if (i < 0) return;
  const c = ED.clip;
  Object.assign(HL.data.candidates[i], { title: c.title, start: c.start, end: c.end, layout: c.layout,
    status: c.status, preview: c.preview, words_source: c.words_source, edited: c.edited });
  renderCandidates();
  selectRow(i, false);
}

async function editorStatus(status) {
  try {
    ED.clip = await api(`/api/clips/${ED.clip.id}`, { method: "PATCH",
      body: JSON.stringify({ status: ED.clip.status === status ? "candidate" : status }) });
  } catch (e) { alert(e.message); return; }
  fillEditor();
  syncListClip();
}

function editorStep(d) {
  if (!HL) return;
  const i = HL.data.candidates.findIndex(x => x.id === ED.clip.id) + d;
  if (i >= 0 && i < HL.data.candidates.length) openEditor(HL.data.candidates[i].id);
}

async function makeAccurate() {
  if (ED.wordsDirty && !confirm("Replace your unsaved word fixes with the accurate transcription?")) return;
  if (ED.clip.words_source === "edited" && !confirm("You corrected words by hand. Replace them?")) return;
  if (ED.clip.words_source === "edited") {
    // drop the manual words so the accurate pass runs
    await api(`/api/clips/${ED.clip.id}`, { method: "PATCH", body: JSON.stringify({ words: [] }) });
  }
  const b = $("#ed-accurate");
  b.disabled = true;
  $("#ed-words-src").textContent = "Transcribing with the accurate model… (about a minute on CPU)";
  try {
    ED.clip = await api(`/api/clips/${ED.clip.id}/accurate`, { method: "POST" });
    ED.words = structuredClone(ED.clip.words);
    ED.wordsDirty = false;
  } catch (e) { alert(e.message); }
  b.disabled = false;
  renderWords();
}

// crop dialog
let CROP = null;
function openCrop() {
  const top = ED.clip;
  CROP = { box: ED.edit.crop ? [...ED.edit.crop] : null, lock: ED.layout === "crop" };
  $("#crop-help").textContent = CROP.lock
    ? "Drag to place a 9:16 window: exactly this area fills the phone screen."
    : "Drag to choose the area to show. It is placed in the middle with a blurred copy behind it.";
  const img = $("#crop-img");
  img.onload = drawCropBox;
  img.src = `/api/clips/${top.id}/frame?ts=${Date.now()}`;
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
  const pos = (ev) => {
    const r = img.getBoundingClientRect();
    return [Math.min(1, Math.max(0, (ev.clientX - r.left) / r.width)), Math.min(1, Math.max(0, (ev.clientY - r.top) / r.height))];
  };
  stage.onpointerdown = (ev) => { start = pos(ev); stage.setPointerCapture(ev.pointerId); };
  stage.onpointermove = (ev) => {
    if (!start) return;
    const p = pos(ev);
    let w = Math.abs(p[0] - start[0]), h = Math.abs(p[1] - start[1]);
    if (CROP.lock) {
      // 9:16 in pixels -> width fraction = height fraction * (9/16) * (frameH / frameW)
      const ratio = (9 / 16) * (img.naturalHeight / img.naturalWidth);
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
  $("#crop-close").onclick = () => $("#crop-dialog").close();
  $("#crop-ok").onclick = () => {
    if (CROP.box && (CROP.box[2] < 0.02 || CROP.box[3] < 0.02)) CROP.box = null;
    ED.edit.crop = CROP.box;
    $("#crop-dialog").close();
    updateCropInfo();
  };
  window.addEventListener("resize", () => CROP && $("#crop-dialog").open && drawCropBox());
}

function setupEditor() {
  $("#ed-close").onclick = () => $("#ed-dialog").close();
  $("#ed-dialog").addEventListener("close", () => { $("#ed-video").pause(); });
  $("#ed-render").onclick = () => saveEditor(true);
  $("#ed-approve").onclick = () => editorStatus("approved");
  $("#ed-reject").onclick = () => editorStatus("rejected");
  $("#ed-prev").onclick = () => editorStep(-1);
  $("#ed-next").onclick = () => editorStep(1);
  $("#ed-accurate").onclick = makeAccurate;
  $("#ed-add-text").onclick = () => addText("YOUR TEXT");
  $("#ed-add-title").onclick = () => addText($("#ed-title").value || "Title");
  $("#ed-layout").onchange = () => {
    ED.layout = $("#ed-layout").value;
    if (ED.layout === "split" && !(ED.clip.preset || {}).facecam) {
      alert("Set the facecam first: Facecam… in the Highlights window.");
    }
    if (ED.layout === "crop") openCrop();
    updateCropInfo();
  };
  $("#ed-crop-btn").onclick = openCrop;
  $("#ed-crop-clear").onclick = () => { ED.edit.crop = null; updateCropInfo(); };
  $("#ed-cap-style").onchange = () => { ED.edit.captions.style = $("#ed-cap-style").value; drawOverlay(); };
  $("#ed-cap-pos").oninput = () => { ED.edit.captions.position = Number($("#ed-cap-pos").value); drawOverlay(); };
  for (const b of document.querySelectorAll("[data-trim]")) {
    const [which, d] = b.dataset.trim.split(":");
    b.onclick = () => trim(which, Number(d));
  }
  $("#ed-video").addEventListener("loadedmetadata", drawOverlay);
  window.addEventListener("resize", () => ED && $("#ed-dialog").open && drawOverlay());
  document.addEventListener("keydown", (ev) => {
    if (!$("#ed-dialog").open || $("#crop-dialog").open || ev.target.closest("input, textarea, select")) return;
    const k = ev.key.toLowerCase();
    if (k === "a") editorStatus("approved");
    else if (k === "r") editorStatus("rejected");
    else if (k === "arrowleft") editorStep(-1);
    else if (k === "arrowright") editorStep(1);
  });
  setupCrop();
}


// ---- upload helper (manual upload: copy text + open the platform's upload page) ----
const PLATFORM_ICON = { youtube: "▶", tiktok: "♪", instagram: "◎" };

function postedMarks(c) {
  const p = Object.keys(c.posted || {});
  return p.length ? ` <span class="posted-marks">${p.map(k => PLATFORM_ICON[k] || "✓").join("")}</span>` : "";
}

let UP = null;

async function openUpload(clipId) {
  try { UP = await api(`/api/clips/${clipId}/upload`); } catch (e) { alert(e.message); return; }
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
      <div class="row tight">
        <h3>${PLATFORM_ICON[p.id] || ""} ${p.label}</h3>
        <span class="spacer"></span>
        <label class="inline small"><input type="checkbox" class="up-posted"> Posted</label>
      </div>
      <p class="muted small">${p.hint}</p>
      <div class="up-fields"></div>
      <div class="row tight">
        <button type="button" class="primary up-go">Copy ${p.fields[0].label.toLowerCase()} &amp; open ${p.label.split(" ")[0]}</button>
      </div>`;
    $(".up-posted", sec).checked = !!p.posted;
    $(".up-posted", sec).onchange = async (ev) => {
      try {
        UP = await api(`/api/clips/${UP.id}/posted`, { method: "POST",
                       body: JSON.stringify({ platform: p.id, posted: ev.target.checked }) });
        fillUpload();
        syncPosted();
      } catch (e) { alert(e.message); }
    };
    const box = $(".up-fields", sec);
    for (const f of p.fields) {
      const wrap = document.createElement("div");
      wrap.className = "up-field";
      wrap.innerHTML = `<div class="row tight"><span class="small">${f.label}</span>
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
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    // clipboard API refused: fall back to a hidden textarea
    const t = document.createElement("textarea");
    t.value = text;
    document.body.append(t);
    t.select();
    document.execCommand("copy");
    t.remove();
  }
  if (btn) {
    const old = btn.textContent;
    btn.textContent = done;
    setTimeout(() => { btn.textContent = old; }, 1800);
  }
}

function syncPosted() {
  if (!HL) return;
  const c = HL.data.candidates.find(x => x.id === UP.id);
  if (!c) return;
  c.posted = Object.fromEntries(UP.platforms.filter(p => p.posted).map(p => [p.id, p.posted]));
  renderCandidates();
  selectRow(HL.sel ?? 0, false);
}

async function saveUploadText() {
  const body = { title: $("#up-title").value, description: $("#up-desc").value,
                 hashtags: $("#up-tags").value.split(/[\s,]+/).filter(Boolean) };
  try {
    UP = await api(`/api/clips/${UP.id}/upload`, { method: "PUT", body: JSON.stringify(body) });
    fillUpload();
    $("#up-msg").textContent = "Saved.";
  } catch (e) { $("#up-msg").textContent = e.message; }
}

function setupUpload() {
  $("#up-close").onclick = () => $("#up-dialog").close();
  $("#up-save").onclick = saveUploadText;
  $("#up-reveal").onclick = async () => {
    try {
      await api(`/api/clips/${UP.id}/reveal`, { method: "POST" });
      $("#up-msg").textContent = "Opened the folder: drag the video into the upload page.";
    } catch (e) { $("#up-msg").textContent = e.message + " Use Download instead."; }
  };
}

// ---- settings ---------------------------------------------------------------
let ST = null;   // last GET /api/settings

async function openSettings() {
  $("#st-error").hidden = true;
  $("#st-saved").textContent = "";
  $("#st-body").textContent = "Loading…";
  $("#settings-dialog").showModal();
  try { ST = await api("/api/settings"); } catch (e) { $("#st-body").textContent = e.message; return; }
  renderSettings();
}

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
    if (value != null && value !== "" && !opts.some(o => String(o[0]) === String(value)))
      opts.push([value, String(value)]);   // keep a custom value from config.yaml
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
      input.after(dl);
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

function renderSettings() {
  const body = $("#st-body");
  body.replaceChildren();
  $("#st-file").textContent = `Saved to ${ST.config_file}. Most changes apply immediately; ones marked “restart” need a restart.`;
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
      if (f.restart) {
        const tag = document.createElement("span");
        tag.className = "tag";
        tag.textContent = "restart";
        label.append(" ", tag);
      }
      const input = fieldInput(f, ST.values[f.key]);
      input.id = "st-" + f.key;
      label.htmlFor = input.id;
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
      if (f.key === "hardware.device")
        text = `Detected: ${ST.detected.gpu ? "GPU · " + ST.detected.gpu : "no NVIDIA GPU, CPU"} · ${text}`;
      if (f.key === "llm.model.cpu")
        text = (ST.ollama_models ? `Installed in Ollama: ${ST.ollama_models.join(", ") || "none"}`
                                 : "Ollama is not reachable at the address above") + ` · ${text}`;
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
  const box = $("#st-restart");
  box.hidden = !pending.length;
  $("#st-restart-text").textContent = `Restart needed for: ${pending.join(", ")}. `;
}

async function saveSettings(ev) {
  ev.preventDefault();
  $("#st-error").hidden = true;
  for (const e of document.querySelectorAll(".field-error")) e.hidden = true;
  const changes = {};
  for (const input of document.querySelectorAll("#st-body [data-key]")) {
    if (!input.dataset.type) continue;
    const v = readInput(input);
    const old = ST.values[input.dataset.key];
    if (JSON.stringify(v ?? "") !== JSON.stringify(old ?? "") && String(v ?? "") !== String(old ?? ""))
      changes[input.dataset.key] = v;
  }
  if (!Object.keys(changes).length) { $("#st-saved").textContent = "Nothing changed."; return; }
  const res = await fetch("/api/settings", {
    method: "PUT", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ values: changes }),
  });
  const data = await res.json();
  if (!res.ok) {
    const d = data.detail || {};
    $("#st-error").textContent = d.message || d || "Could not save.";
    $("#st-error").hidden = false;
    for (const [k, msg] of Object.entries(d.errors || {})) {
      const el = document.querySelector(`.st-row[data-key="${k}"] .field-error`);
      if (el) { el.textContent = msg; el.hidden = false; }
    }
    return;
  }
  ST = data;
  renderSettings();
  $("#st-saved").textContent = `Saved ${Object.keys(changes).length} setting(s).`;
  loadSystem();
}

async function restartApp() {
  try { await api("/api/restart", { method: "POST" }); }
  catch (e) { alert(e.message); return; }
  $("#st-restart-text").textContent = "Restarting… ";
  $("#st-restart-btn").disabled = true;
  await new Promise(r => setTimeout(r, 1500));
  for (let i = 0; i < 60; i++) {
    try { await api("/api/system"); location.reload(); return; } catch {}
    await new Promise(r => setTimeout(r, 1000));
  }
  alert("Clipper did not come back. Check the terminal where it runs.");
}

function setupSettings() {
  $("#open-settings").onclick = openSettings;
  $("#st-close").onclick = () => $("#settings-dialog").close();
  $("#st-advanced").onchange = () => ST && renderSettings();
  $("#settings-form").onsubmit = saveSettings;
  $("#st-restart-btn").onclick = restartApp;
  $("#data-dir").onclick = openSettings;
}

loadSystem().then(refresh);
setupTranscript();
setupSettings();
setupHighlights();
setupFacecam();
setupEditor();
setupUpload();
setupDialog();
