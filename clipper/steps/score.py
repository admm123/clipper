"""Phase 3: find highlights. Combines chat, viewer clips, audio loudness and (optionally)
a local LLM into ranked candidate clips.

Writes:
  scores.json      per-bin curves {t0, bin, chat, clips, audio, llm, combined} for the timeline
  candidates.json  [{rank, start, end, peak, score, title, reason, signals, transcript}]
  llm_cache.json   LLM answers, so rerunning this step after changing weights is instant
"""

from __future__ import annotations

import hashlib
import json

import numpy as np

from .. import llm as llm_mod
from .. import signals as sig
from .base import StepContext, StepError

MIN_CHAT_MESSAGES = 20     # below this, chat is noise and its weight goes to the other signals
MIN_SCORE = 0.05


def _fmt(s: float) -> str:
    s = int(s)
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"


class _Cache:
    """LLM answers keyed by model + prompt, saved after every call."""

    def __init__(self, ctx: StepContext):
        self.ctx = ctx
        self.path = ctx.paths.root / "llm_cache.json"
        self.data: dict = ctx.read_json(self.path) if self.path.exists() else {}

    @staticmethod
    def key(*parts: str) -> str:
        return hashlib.sha1("\x00".join(parts).encode()).hexdigest()

    def get(self, k: str):
        return self.data.get(k)

    def put(self, k: str, v) -> None:
        self.data[k] = v
        self.ctx.write_json(self.path, self.data)


def run(ctx: StepContext) -> None:
    cfg = ctx.config
    sc, lc, cc = cfg.scoring, cfg.llm, cfg.clips
    p = ctx.paths
    if not p.transcript.exists():
        raise StepError("transcript.json is missing. Rerun the transcription step.")
    transcript = ctx.read_json(p.transcript)
    segments: list[dict] = transcript["segments"]
    chat = ctx.read_json(p.chat) if p.chat.exists() else []
    vclips = ctx.read_json(p.viewer_clips) if p.viewer_clips.exists() else []
    offset = float(transcript.get("offset") or 0)
    duration = float(transcript.get("duration") or 0)
    if duration <= 0:
        raise StepError("The transcript has no duration. Rerun the transcription step.")
    grid = sig.Grid(offset, duration, sc.bin_seconds)
    warnings: list[str] = list((ctx.job.get("meta") or {}).get("warnings") or [])
    warnings = [w for w in warnings if not w.startswith("AI:")]

    curves: dict[str, np.ndarray] = {}

    # 1. audio loudness
    ctx.progress(0.02, "Measuring loudness")
    db = sig.loudness_db(p.audio)
    curves["audio"], above_db = sig.audio_curve(db, grid, offset)

    # 2. chat + viewer clips
    ctx.progress(0.10, "Analysing chat")
    chat_stats: dict = {}
    if len(chat) >= MIN_CHAT_MESSAGES:
        curves["chat"], chat_stats = sig.chat_curve(chat, grid, sc.hype_terms, sc.chat_lag_seconds)
    if vclips:
        curves["viewer_clips"] = sig.clips_curve(vclips, grid)

    # 3. LLM window ratings (optional)
    model_name = lc.model.for_device(ctx.system.device)
    client = None
    llm_reasons: dict[int, str] = {}
    if lc.enabled:
        client = llm_mod.Ollama(lc.ollama_host, model_name)
        try:
            client.check()
        except llm_mod.LLMError as e:
            warnings.append(f"AI: {e} Highlights were found without it.")
            client = None
    cache = _Cache(ctx)
    if client and lc.rate_windows:
        try:
            curves["llm"], llm_reasons = _rate_windows(ctx, client, cache, segments, grid, lc.window_seconds)
        except llm_mod.LLMError as e:
            warnings.append(f"AI: window rating stopped ({e}).")

    # 4. combine (missing signals give their weight to the others)
    weights = {k: float(sc.weights.get(k, 0)) for k in curves if sc.weights.get(k, 0) > 0}
    if not weights:
        raise StepError("No usable signal: all weights are 0 for the signals this VOD has.")
    total_w = sum(weights.values())
    raw_combined = np.asarray(sum(curves[k] * (w / total_w) for k, w in weights.items()))
    combined = sig.smooth(raw_combined, 3)
    ctx.log("score: signals used " + ", ".join(f"{k}={w / total_w:.2f}" for k, w in weights.items()))

    # 5. peaks at least min_gap apart
    gap = max(1, int(sc.min_gap_seconds / grid.bin))
    order = np.argsort(-combined, kind="stable")
    taken = np.zeros(grid.n, dtype=bool)
    peaks: list[int] = []
    for i in order:
        if len(peaks) >= sc.max_candidates or combined[i] < MIN_SCORE:
            break
        if taken[max(0, i - gap + 1): i + gap].any():
            continue
        # smoothing can put the peak between two strong bins: move it to the strongest raw bin
        lo, hi = max(0, i - 1), min(grid.n, i + 2)
        j = lo + int(np.argmax(raw_combined[lo:hi]))
        peaks.append(j)
        taken[i] = taken[j] = True

    # 6. candidate windows, refined by the LLM when available
    target = float(np.clip(30, cc.min_seconds, cc.max_seconds))
    cands: list[dict] = []
    for k, i in enumerate(peaks):
        ctx.progress(0.75 + 0.23 * k / max(1, len(peaks)), f"Cutting candidate {k + 1}/{len(peaks)}")
        moment = grid.time(i) + grid.bin / 2
        start = max(offset, moment - target * 0.65)
        end = min(offset + duration, start + target)
        title, reason_llm = None, None
        if client and lc.refine:
            try:
                r = _refine(client, cache, segments, moment, start, end, cc.min_seconds, cc.max_seconds,
                            offset, offset + duration)
                if r:
                    start, end, title, reason_llm = r
            except llm_mod.LLMError as e:
                warnings.append(f"AI: refining stopped ({e}).")
                client = None
        start, end = sig.snap_to_speech(segments, start, end, cc.min_seconds, cc.max_seconds)
        lo, hi = max(0, i - 2), min(grid.n, i + 3)        # ±10 s around the peak
        sigs = {name: round(float(curves[name][lo:hi].max()), 3) for name in curves}
        reasons = _reasons(i, lo, hi, sigs, chat_stats, vclips, above_db, start, end)
        if reason_llm:
            reasons.insert(0, reason_llm)
        elif i in llm_reasons:
            reasons.append("AI: " + llm_reasons[i])
        text = sig.text_between(segments, start, end)
        cands.append({
            "start": round(start, 2), "end": round(end, 2), "peak": round(moment, 2),
            "score": round(float(combined[lo:hi].max()), 3),
            "title": title or _fallback_title(segments, start, end, moment),
            "reason": " · ".join(reasons) or "Stands out from the rest of the stream",
            "signals": sigs, "transcript": text,
        })
    cands.sort(key=lambda c: -c["score"])
    for r, c in enumerate(cands, 1):
        c["rank"] = r

    # 7. save
    ctx.write_json(p.candidates, cands)
    ctx.write_json(p.root / "scores.json", {
        "t0": offset, "bin": grid.bin, "weights": {k: round(w / total_w, 3) for k, w in weights.items()},
        **{k: [round(float(x), 3) for x in v] for k, v in curves.items()},
        "combined": [round(float(x), 3) for x in combined],
    })
    ctx.db.replace_candidates(ctx.job_id, cands)
    ctx.save_meta(candidates=len(cands), signals=list(weights), warnings=warnings,
                  llm_model=model_name if client else None)
    ctx.progress(1, f"{len(cands)} candidates · signals: {', '.join(weights)}")


# ---- LLM helpers ----------------------------------------------------------------
def _rate_windows(ctx: StepContext, client: llm_mod.Ollama, cache: _Cache, segments: list[dict],
                  grid: sig.Grid, window: float) -> tuple[np.ndarray, dict[int, str]]:
    curve = np.zeros(grid.n)
    reasons: dict[int, str] = {}
    t_end = grid.t0 + grid.duration
    starts = list(np.arange(grid.t0, t_end, window))
    import time
    t0 = time.time()
    calls = 0
    for w, a in enumerate(starts):
        b = min(t_end, a + window)
        text = sig.text_between(segments, a, b, stamps=True)
        msg = f"AI rating window {w + 1}/{len(starts)} ({_fmt(a)})"
        if calls and time.time() - t0 > 5:
            per = (time.time() - t0) / calls
            msg += f" · ~{max(1, round(per * (len(starts) - w) / 60))} min left"
        ctx.progress(0.15 + 0.60 * w / len(starts), msg)
        if len(text.split()) < 15:
            continue
        k = cache.key("rate", client.model, f"{a:.1f}", f"{b:.1f}", text)
        ans = cache.get(k)
        if ans is None:
            ans = client.json_chat(
                llm_mod.RATE_SYSTEM,
                f"Transcript window {a:.0f}s to {b:.0f}s (timestamps in seconds):\n{text}\n\n"
                'Reply as {"score": 0-10, "moment_at": seconds of the best moment, "reason": "short"}',
                llm_mod.RATE_SCHEMA, max_tokens=120)
            cache.put(k, ans)
            calls += 1
        try:
            score = float(ans.get("score", 0)) / 10
        except (TypeError, ValueError):
            continue
        score = float(np.clip(score, 0, 1))
        at = ans.get("moment_at")
        at = float(at) if isinstance(at, (int, float)) and a <= at <= b else (a + b) / 2
        ia, ib = max(0, grid.index(a)), min(grid.n, grid.index(b) + 1)
        for i in range(ia, ib):
            near = abs(grid.time(i) + grid.bin / 2 - at) <= 15
            curve[i] = max(curve[i], score if near else score * 0.4)
            if near and ans.get("reason"):
                reasons[i] = str(ans["reason"])[:140]
    return curve, reasons


def _refine(client: llm_mod.Ollama, cache: _Cache, segments: list[dict], moment: float,
            start: float, end: float, min_len: float, max_len: float, lo: float, hi: float):
    a = max(lo, moment - max_len)
    b = min(hi, moment + max_len * 0.6)
    text = sig.text_between(segments, a, b, stamps=True)
    if len(text.split()) < 8:
        return None
    k = cache.key("refine", client.model, f"{moment:.1f}", f"{min_len}-{max_len}", text)
    ans = cache.get(k)
    if ans is None:
        ans = client.json_chat(
            llm_mod.REFINE_SYSTEM,
            f"The highlight peaks around {moment:.0f}s. The clip must be {min_len:.0f}-{max_len:.0f} seconds "
            f"long and lie between {a:.0f}s and {b:.0f}s.\nTranscript:\n{text}",
            llm_mod.REFINE_SCHEMA, max_tokens=200)
        cache.put(k, ans)
    try:
        s, e = float(ans["start"]), float(ans["end"])
    except (KeyError, TypeError, ValueError):
        return None
    title = str(ans.get("title") or "").strip().strip('"')[:80] or None
    reason = str(ans.get("reason") or "").strip()[:160] or None
    if not (a - 1 <= s < e <= b + 1) or not (min_len - 2 <= e - s <= max_len + 2):
        return start, end, title, reason       # bad times: keep our window, use the text
    if not (s - 5 <= moment <= e + 5):
        return start, end, title, reason       # the clip must contain the peak
    return s, e, title, reason


# ---- explanations ----------------------------------------------------------------
def _reasons(i: int, lo: int, hi: int, sigs: dict, chat_stats: dict, vclips: list[dict],
             above_db: np.ndarray, start: float, end: float) -> list[str]:
    out = []
    if sigs.get("chat", 0) >= 0.25 and "rate" in chat_stats:
        k = lo + int(np.argmax(chat_stats["rate"][lo:hi] - chat_stats["base"][lo:hi]))
        rate, base = float(chat_stats["rate"][k]), float(chat_stats["base"][k])
        hype = int(round(float(chat_stats["hype"][k])))
        txt = f"Chat {rate / max(base, 1):.1f}× busier than usual ({rate:.0f} msgs / 10 s)"
        if hype:
            txt += f", {hype} hype messages"
        out.append(txt)
    near = [c for c in vclips if c["t"] < end and c["t"] + c.get("duration", 30) > start]
    if near:
        views = sum(c.get("views", 0) for c in near)
        out.append(f"{len(near)} viewer clip{'s' if len(near) > 1 else ''} ({views:,} views)")
    loud = float(above_db[lo:hi].max())
    if loud >= 3:
        out.append(f"{loud:.0f} dB louder than the minutes around it")
    return out


def _fallback_title(segments: list[dict], start: float, end: float, moment: float) -> str:
    """Without the LLM: the sentence closest to the peak that says something (4+ words)."""
    segs = [s for s in sig.segments_between(segments, start, end) if len(s["text"].split()) >= 4]
    if not segs:
        return f"Highlight at {_fmt(moment)}"
    best = min(segs, key=lambda s: abs((s["start"] + s["end"]) / 2 - moment))
    text = " ".join(best["text"].split())
    return (text[:57].rstrip() + "…") if len(text) > 60 else text
