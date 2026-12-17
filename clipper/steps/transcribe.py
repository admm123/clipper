"""Phase 2: fast whisper pass over the whole audio, with word timestamps.

The audio is cut into ~10 minute chunks at quiet points. Each finished chunk is saved to
transcript_parts/, so a crash or cancel at hour 2 resumes at hour 2. Parts are tied to
the audio file and the model: rerunning fetch or changing the model starts fresh.

Writes transcript.json:
  {model, language, language_probability, duration, segments: [{start, end, text,
   words: [{start, end, word, p}]}]}     (times are seconds into the original VOD)
"""

from __future__ import annotations

import shutil
import time

from .. import whisper
from .base import StepContext, StepError



def _fmt(s: float) -> str:
    s = int(s)
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"


def run(ctx: StepContext) -> None:
    cfg = ctx.config.transcribe
    audio = ctx.paths.audio
    if not audio.exists():
        raise StepError("audio.wav is missing. Rerun the download step.")

    device = ctx.system.device
    name = cfg.fast_model.for_device(device)

    # 1. model (one-time download)
    try:
        path = whisper.ensure_model(name, ctx.config.paths.models_dir, cfg.model_source,
                                    on_progress=lambda f, m: ctx.progress(f, m), cancel=ctx._cancel)
        ctx.progress(0, f"Loading {name} model on {device.upper()}")
        model, used = whisper.load_model(path, device)
    except whisper.ModelError as e:
        raise StepError(str(e)) from e
    if used != device:
        ctx.log(f"WARNING could not use {device}; running on {used}")

    # 2. chunk plan (reused on resume if audio + model are unchanged)
    total = whisper.wav_duration(audio)
    offset = float((ctx.job.get("meta") or {}).get("audio_offset") or 0)
    st = audio.stat()
    fingerprint = {"audio_size": st.st_size, "audio_mtime": int(st.st_mtime), "model": name,
                   "language": cfg.language, "beam": cfg.fast_beam_size}
    parts_dir = ctx.paths.root / "transcript_parts"
    plan_file = parts_dir / "plan.json"
    plan = ctx.read_json(plan_file) if plan_file.exists() else None
    if not plan or plan.get("fingerprint") != fingerprint:
        shutil.rmtree(parts_dir, ignore_errors=True)
        parts_dir.mkdir()
        bounds = [0.0]
        step = max(60.0, cfg.chunk_minutes * 60)
        while total - bounds[-1] > step * 1.3:
            bounds.append(round(whisper.quiet_point(audio, bounds[-1] + step), 2))
        bounds.append(total)
        plan = {"fingerprint": fingerprint, "bounds": bounds, "language": cfg.language}
        ctx.write_json(plan_file, plan)
    bounds: list[float] = plan["bounds"]
    n = len(bounds) - 1
    ctx.log(f"transcribe: {name} on {used}, {_fmt(total)} of audio in {n} chunk(s)")

    # 3. transcribe chunk by chunk
    t0 = time.time()
    processed_now = 0.0   # audio seconds transcribed in this run (for speed / ETA)
    lang_prob = plan.get("language_probability")
    for i in range(n):
        part = parts_dir / f"{i:04d}.json"
        a, b = bounds[i], bounds[i + 1]
        if part.exists():
            continue

        def on_seg(seg_end: float, a=a, i=i) -> None:
            pos = a + seg_end
            done_now = processed_now + seg_end
            elapsed = time.time() - t0
            msg = f"{_fmt(pos)} / {_fmt(total)} · chunk {i + 1}/{n}"
            if elapsed > 5 and done_now > 0:
                speed = done_now / elapsed
                msg += f" · {speed:.1f}× realtime · ~{max(1, round((total - pos) / speed / 60))} min left"
            ctx.progress(pos / total, msg)

        ctx.progress(a / total, f"{_fmt(a)} / {_fmt(total)} · chunk {i + 1}/{n}")
        segs, lang, prob = whisper.transcribe_array(
            model, whisper.read_wav(audio, a, b), plan.get("language"),
            offset=offset + a, beam_size=cfg.fast_beam_size, on_segment=on_seg, cancel=ctx._cancel,
        )
        if not plan.get("language") and segs:
            # lock the language after the first chunk with speech, so a stream doesn't
            # flip between languages chunk to chunk
            plan["language"], plan["language_probability"] = lang, round(prob, 3)
            lang_prob = plan["language_probability"]
            ctx.write_json(plan_file, plan)
            ctx.log(f"language: {lang} (p={prob:.2f})")
        ctx.write_json(part, segs)
        processed_now += b - a

    # 4. merge
    segments: list[dict] = []
    for i in range(n):
        segments.extend(ctx.read_json(parts_dir / f"{i:04d}.json"))
    words = sum(len(s["words"]) for s in segments)
    ctx.write_json(ctx.paths.transcript, {
        "model": name, "device": used, "language": plan.get("language"),
        "language_probability": lang_prob, "duration": total, "offset": offset,
        "segments": segments,
    })
    ctx.save_meta(language=plan.get("language"), transcript_words=words, transcript_model=name)
    took = time.time() - t0
    ctx.log(f"transcribe: {len(segments)} segments, {words} words in {took:.0f}s")
    ctx.progress(1, f"{words:,} words · language {plan.get('language') or '?'} · {name}")
