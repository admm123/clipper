"""Clip operations shared by the pipeline steps and the UI: find a clip's video segment,
facecam presets per streamer, and rendering a preview in a chosen layout."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Callable

from . import captions, faces, media, video, whisper
from .steps.base import Cancelled, JobPaths, StepError

LAYOUTS = ("blur", "split", "face", "crop")


# ---- segments -----------------------------------------------------------------
def segments_file(paths: JobPaths) -> Path:
    return paths.root / "segments.json"


def load_segments(paths: JobPaths) -> list[dict]:
    f = segments_file(paths)
    if not f.exists():
        return []
    return [s for s in json.loads(f.read_text(encoding="utf-8")) if Path(s["path"]).exists()]


def find_segment(paths: JobPaths, start: float, end: float) -> dict | None:
    """A downloaded segment (or the local source file) that covers [start, end]."""
    best = None
    for s in load_segments(paths):
        if s["t0"] <= start + 0.05 and s["t1"] >= end - 0.05:
            if best is None or (s["t1"] - s["t0"]) < (best["t1"] - best["t0"]):
                best = s
    return best


# ---- presets (facecam box per streamer) ---------------------------------------
_preset_lock = threading.Lock()


def preset_key(job: dict) -> str:
    m = job.get("meta") or {}
    if job.get("source_type") == "file":
        return "local"
    who = m.get("streamer_login") or m.get("streamer") or "unknown"
    return f"{job.get('platform')}:{who}".lower()


def _presets_path(data_dir: Path) -> Path:
    return data_dir / "presets.json"


def load_presets(data_dir: Path) -> dict:
    p = _presets_path(data_dir)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def get_preset(data_dir: Path, key: str) -> dict:
    return load_presets(data_dir).get(key) or {}


def save_preset(data_dir: Path, key: str, preset: dict) -> dict:
    with _preset_lock:
        allp = load_presets(data_dir)
        allp[key] = {**allp.get(key, {}), **preset, "updated": time.time()}
        p = _presets_path(data_dir)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(allp, indent=1), encoding="utf-8")
        tmp.replace(p)
        return allp[key]


def validate_box(box) -> list[float] | None:
    if box is None:
        return None
    if not (isinstance(box, (list, tuple)) and len(box) == 4):
        raise ValueError("A box is [x, y, width, height] with values from 0 to 1.")
    x, y, w, h = (float(v) for v in box)
    if not (0 <= x < 1 and 0 <= y < 1 and 0.02 <= w <= 1 and 0.02 <= h <= 1 and x + w <= 1.001 and y + h <= 1.001):
        raise ValueError("The box must lie inside the frame and be at least 2% wide and tall.")
    return [round(x, 4), round(y, 4), round(w, 4), round(h, 4)]


def detect_facecam(seg_path: Path, start: float, duration: float, models_dir: Path) -> list[float] | None:
    model = faces.ensure_model(models_dir)
    frames = list(faces.sample_frames(seg_path, start, min(duration, 20), fps=2))
    dets = faces.detect(model, frames)
    return faces.guess_facecam(dets, [f for _, f in frames][::2])


# ---- edit state ------------------------------------------------------------------
def edit_state(cfg, clip: dict) -> dict:
    """The clip's editable settings with defaults filled in."""
    e = dict((clip.get("meta") or {}).get("edit") or {})
    cap = {"style": cfg.render.caption_style, "position": cfg.render.caption_position, **(e.get("captions") or {})}
    return {"captions": cap, "texts": list(e.get("texts") or []), "crop": e.get("crop")}


def clip_words(cfg, paths: JobPaths, clip: dict) -> tuple[list[dict], str]:
    """(words, source) for the clip's captions: corrected/accurate words if present,
    otherwise the fast-pass transcript."""
    m = clip.get("meta") or {}
    start, end = float(clip["start_s"]), float(clip["end_s"])
    if m.get("words"):
        ws = [w for w in m["words"] if w["end"] > start and w["start"] < end]
        return ws, m.get("words_source", "accurate")
    if not paths.transcript.exists():
        return [], "none"
    tr = json.loads(paths.transcript.read_text(encoding="utf-8"))
    return captions.words_from_transcript(tr, start, end), "fast"


def accurate_words(cfg, system, db, job: dict, clip: dict, paths: JobPaths,
                   cancel: threading.Event | None = None,
                   on_progress: Callable[[float, str], None] | None = None) -> dict:
    """Second, accurate transcription of just this clip (plus the trim padding) with the
    caption model. Skipped if the words were corrected by hand."""
    m = clip.get("meta") or {}
    if m.get("words_source") == "edited":
        return clip
    tc = cfg.transcribe
    name = tc.caption_model.for_device(system.device)
    pad = cfg.download.segment_padding
    a = max(0.0, float(clip["start_s"]) - pad)
    b = float(clip["end_s"]) + pad
    if m.get("words_source") == f"accurate:{name}" and m.get("words_range", [1e9, 0])[0] <= a + 0.5 \
            and m.get("words_range", [1e9, 0])[1] >= b - 0.5:
        return clip
    model_path = whisper.ensure_model(name, cfg.paths.models_dir, tc.model_source,
                                      on_progress=on_progress, cancel=cancel)
    if on_progress:
        on_progress(0, f"Accurate captions ({name})")
    model, _ = whisper.load_model(model_path, system.device)
    tr = json.loads(paths.transcript.read_text(encoding="utf-8")) if paths.transcript.exists() else {}
    offset = float(tr.get("offset") or (job.get("meta") or {}).get("audio_offset") or 0)
    audio = whisper.read_wav(paths.audio, a - offset, b - offset)
    lang = tr.get("language") or tc.language
    def seg_done(t: float) -> None:
        if on_progress:
            f = min(1.0, max(0.0, t / max(1e-6, b - a)))
            on_progress(f, f"Accurate captions ({name}) {f * 100:.0f}%")
    segs, _, _ = whisper.transcribe_array(model, audio, lang, offset=a, beam_size=tc.caption_beam_size,
                                         on_segment=seg_done, cancel=cancel)
    words = [{"start": w["start"], "end": w["end"], "word": w["word"].strip()}
             for s in segs for w in s["words"] if w["word"].strip()]
    meta = {**m, "words": words, "words_source": f"accurate:{name}", "words_range": [a, b]}
    db.update_clip(clip["id"], meta=meta)
    return db.get_clip(clip["id"])  # type: ignore[return-value]


# ---- rendering ------------------------------------------------------------------
def choose_layout(clip: dict, preset: dict, default: str) -> str:
    meta = clip.get("meta") or {}
    if meta.get("layout_by_user") and clip.get("layout") in LAYOUTS:
        return clip["layout"]
    if default != "auto":
        return default if (default != "split" or preset.get("facecam")) else "blur"
    return "split" if preset.get("facecam") else "blur"


def render_preview(cfg, system, db, job: dict, clip: dict, paths: JobPaths, *, layout: str | None = None,
                   final: bool = False, cancel: threading.Event | None = None,
                   log: Callable[[str], None] | None = None,
                   on_progress: Callable[[float], None] | None = None,
                   on_status: Callable[[str], None] | None = None) -> dict:
    """Render one clip (preview by default) and record it on the clip row."""
    start, end = float(clip["start_s"]), float(clip["end_s"])
    seg = find_segment(paths, start, end)
    if not seg:
        raise StepError("The video for this clip isn't downloaded yet. Run (or rerun) “Download clip video”.")
    src = Path(seg["path"])
    info = media.probe(src)
    if not info["width"]:
        raise StepError(f"{src.name} has no video stream.")
    key = preset_key(job)
    preset = get_preset(cfg.paths.data_dir, key)
    layout = layout or choose_layout(clip, preset, cfg.render.default_layout)
    edit = edit_state(cfg, clip)
    if layout == "split" and not preset.get("facecam"):
        layout = "blur"
    if layout == "crop" and not edit["crop"]:
        layout = "blur"
    track = None
    if layout == "face":
        model = faces.ensure_model(cfg.paths.models_dir)
        dets = faces.detect(model, faces.sample_frames(src, start - seg["t0"], end - start, fps=3))
        track = faces.track_x(dets, end - start)
        if not any(b for _, b in dets):
            layout = "blur"            # no face to follow
    clips_dir = paths.clips_dir
    clips_dir.mkdir(exist_ok=True)
    out = clips_dir / (f"{clip['id']:04d}_final.mp4" if final else f"{clip['id']:04d}_preview.mp4")
    # captions + text overlays -> one .ass file
    style = edit["captions"].get("style")
    style = None if style in (None, "", "none") else style
    words, _ = clip_words(cfg, paths, clip) if style else ([], "none")
    ass_path = None
    if style or edit["texts"]:
        ass_path = clips_dir / f"{clip['id']:04d}.ass"
        ass_path.write_text(captions.build_ass(words, start, end, style=style,
                                               position=float(edit["captions"].get("position") or 0.62),
                                               texts=edit["texts"]), encoding="utf-8")
    # one render at a time (CPU); say so instead of looking stuck while waiting
    if not video.render_lock.acquire(timeout=0.5):
        if on_status:
            on_status("waiting for another render to finish")
        elif log:
            log("waiting for another render to finish")
        while not video.render_lock.acquire(timeout=1):
            if cancel is not None and cancel.is_set():
                raise Cancelled()
    try:
        video.render(src, seg["t0"], start, end, out, layout=layout,
                     size=video.FINAL if final else video.PREVIEW, encoder=system.encoder,
                     loudness=cfg.render.loudness_lufs, src_w=info["width"], src_h=info["height"],
                     facecam=preset.get("facecam"), gameplay=preset.get("gameplay"), face_track=track,
                     crop=edit["crop"], subtitles=ass_path, fonts_dir=captions.FONTS_DIR,
                     final=final, cancel=cancel, log=log, on_progress=on_progress)
    finally:
        video.render_lock.release()
    meta = {**(clip.get("meta") or {}), "rendered_layout": layout,
            ("final_rendered_at" if final else "rendered_at"): time.time()}
    fields = {"meta": meta, "layout": layout}
    fields["final_path" if final else "preview_path"] = str(out)
    db.update_clip(clip["id"], **fields)
    return db.get_clip(clip["id"])  # type: ignore[return-value]
