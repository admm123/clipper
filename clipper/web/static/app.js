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
  HL = { data, job, stopAt: null };
  $("#hl-facecam").hidden = !data.has_video;
  const w = data.scores?.weights || {};
  $("#hl-legend").innerHTML = "Signals: " + Object.entries(w).map(([k, v]) =>
    `<span class="sig-dot" style="background:${SIG_COLOR[k] || "#888"}"></span>${SIG_LABEL[k] || k} ${Math.round(v * 100)}%`
  ).join(" &nbsp; ") + " &nbsp;·&nbsp; click the chart to listen there";
  drawChart();
  renderCandidates();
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
        <button class="play">▶ Play</button>
        ${link ? `<a class="src" target="_blank" rel="noopener">Open VOD</a>` : ""}
      </div>`;
    $(".hl-t", el).textContent = c.title;
    $(".hl-reason", el).textContent = c.reason;
    $(".hl-text", el).textContent = c.transcript || "(no speech)";
    if (link) $(".src", el).href = link;
    $(".play", el).onclick = () => playRange(c.start - off, c.end - off);
    const sel = $(".layout", el);
    sel.value = c.layout || "blur";
    sel.disabled = !HL.data.has_video;
    sel.onchange = () => rerenderClip(c, sel.value, el);
    return el;
  }));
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
  dlg.addEventListener("close", () => { a.pause(); a.removeAttribute("src"); a.load(); HL = null; });
  a.ontimeupdate = () => {
    if (!HL) return;
    if (HL.stopAt != null && a.currentTime >= HL.stopAt) { a.pause(); HL.stopAt = null; }
    drawChart();
  };
  window.addEventListener("resize", () => HL && drawChart());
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
setupDialog();
