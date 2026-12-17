"""Highlight signals on a fixed time grid (default 5 s bins). Each returns a 0..1 curve.

All times are VOD seconds. Bin i covers [t0 + i*bin, t0 + (i+1)*bin)."""

from __future__ import annotations

import re
import wave
from dataclasses import dataclass
from pathlib import Path

import numpy as np


@dataclass
class Grid:
    t0: float          # VOD time of the first bin
    duration: float
    bin: float = 5.0

    @property
    def n(self) -> int:
        return max(1, int(np.ceil(self.duration / self.bin)))

    def index(self, t: float) -> int:
        return int((t - self.t0) // self.bin)

    def time(self, i: int) -> float:
        return self.t0 + i * self.bin


def rolling_median(x: np.ndarray, half: int) -> np.ndarray:
    """Median over a window of ±half bins (edges use a shorter window)."""
    if len(x) == 0:
        return x
    pad = np.pad(x, half, mode="reflect") if len(x) > half else np.pad(x, half, mode="edge")
    win = np.lib.stride_tricks.sliding_window_view(pad, 2 * half + 1)
    return np.median(win, axis=1)[: len(x)]


def robust_norm(x: np.ndarray, pct: float = 99.0) -> np.ndarray:
    """Scale so the pct-th percentile of positive values is 1, clip to 0..1."""
    pos = x[x > 0]
    if len(pos) == 0:
        return np.zeros_like(x)
    top = np.percentile(pos, pct)
    return np.clip(x / top, 0, 1) if top > 0 else np.zeros_like(x)


def smooth(x: np.ndarray, k: int = 3) -> np.ndarray:
    if k <= 1 or len(x) < k:
        return x
    return np.convolve(x, np.ones(k) / k, mode="same")


# ---- chat -------------------------------------------------------------------
def _hype_regex(terms: list[str]) -> re.Pattern | None:
    terms = [t.strip() for t in terms if t.strip()]
    if not terms:
        return None
    return re.compile(r"(?<!\w)(" + "|".join(re.escape(t) for t in terms) + r")(?!\w)", re.I)


def chat_curve(chat: list[dict], grid: Grid, hype_terms: list[str], lag: float = 5.0) -> tuple[np.ndarray, dict]:
    """Chat activity vs the stream's own rolling baseline, with a bonus for hype emotes.
    Shifted back by `lag` seconds, because viewers react a few seconds after the moment."""
    n = grid.n
    msgs = np.zeros(n)
    hype = np.zeros(n)
    users: list[set] = [set() for _ in range(n)]
    rx = _hype_regex(hype_terms)
    for m in chat:
        i = grid.index(float(m["t"]) - lag)
        if 0 <= i < n:
            msgs[i] += 1
            users[i].add(m.get("user"))
            text = m.get("text") or ""
            if (rx and rx.search(text)) or m.get("emotes", 0) >= 3:
                hype[i] += 1
    if msgs.sum() == 0:
        return np.zeros(n), {"messages": 0}
    # 10 s windows (2 bins) feel more like "a reaction" than single 5 s bins
    rate = smooth(msgs, 2) * 2
    hyp = smooth(hype, 2) * 2
    uniq = np.array([len(u) for u in users], dtype=float)
    half = max(1, int(300 / grid.bin))            # ±5 min baseline
    base = rolling_median(rate, half)
    excess = (rate - base) / (base + 1.0)          # relative spike; +1 keeps quiet streams sane
    excess = np.clip(excess, 0, None)
    hype_ratio = hyp / np.maximum(rate, 1)
    raw = excess * (1 + 1.5 * hype_ratio) * np.sqrt(np.maximum(uniq, 1) / np.maximum(uniq.mean(), 1))
    stats = {"messages": int(msgs.sum()), "rate": rate, "base": base, "hype": hyp}
    return robust_norm(raw), stats


# ---- viewer clips -------------------------------------------------------------
def clips_curve(clips: list[dict], grid: Grid) -> np.ndarray:
    """Each viewer clip adds log(views) to the bins it covers."""
    x = np.zeros(grid.n)
    for c in clips:
        a = grid.index(float(c["t"]))
        b = grid.index(float(c["t"]) + float(c.get("duration") or 30))
        w = np.log1p(max(0, int(c.get("views") or 0))) + 1
        for i in range(max(0, a), min(grid.n, b + 1)):
            x[i] += w
    return robust_norm(x, 100) if x.any() else x


# ---- audio ------------------------------------------------------------------
def loudness_db(wav_path: Path) -> np.ndarray:
    """RMS loudness in dBFS per second of a 16 kHz mono WAV, read in blocks (3 h is fine)."""
    out: list[float] = []
    with wave.open(str(wav_path), "rb") as w:
        sr = w.getframerate()
        while True:
            raw = w.readframes(sr * 60)
            if not raw:
                break
            a = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
            secs = len(a) // sr
            if secs:
                blocks = a[: secs * sr].reshape(secs, sr)
                rms = np.sqrt((blocks ** 2).mean(axis=1))
                out.extend(20 * np.log10(np.maximum(rms, 1e-5)))
    return np.array(out)


def audio_curve(db_per_sec: np.ndarray, grid: Grid, audio_t0: float) -> tuple[np.ndarray, np.ndarray]:
    """Loudness spikes vs a rolling ±2 min median: +12 dB above normal scores 1.
    Returns (curve, dB above baseline per bin)."""
    n = grid.n
    if len(db_per_sec) == 0:
        return np.zeros(n), np.zeros(n)
    per = int(grid.bin)
    loud = np.full(n, -100.0)
    for i in range(n):
        a = int(grid.time(i) - audio_t0)
        seg = db_per_sec[max(0, a): max(0, a + per)]
        if len(seg):
            loud[i] = seg.max()
    half = max(1, int(120 / grid.bin))
    base = rolling_median(loud, half)
    above = np.clip(loud - base, 0, None)
    above[loud < -55] = 0                    # silence / near-silence never scores
    return np.clip(above / 12.0, 0, 1), above


# ---- transcript helpers --------------------------------------------------------
def segments_between(segments: list[dict], a: float, b: float) -> list[dict]:
    return [s for s in segments if s["end"] > a and s["start"] < b]


def text_between(segments: list[dict], a: float, b: float, stamps: bool = False) -> str:
    parts = []
    for s in segments_between(segments, a, b):
        parts.append(f"[{s['start']:.0f}] {s['text']}" if stamps else s["text"])
    return ("\n" if stamps else " ").join(parts)


def snap_to_speech(segments: list[dict], start: float, end: float,
                   min_len: float, max_len: float) -> tuple[float, float]:
    """Move start/end to sentence (segment) boundaries, never inside a word."""
    segs = segments_between(segments, start - 8, end + 8)
    if not segs:
        return start, end
    starts = [s["start"] for s in segs]
    ends = [s["end"] for s in segs]
    # start: the nearest segment start within -6 s .. +3 s
    cand = [x for x in starts if start - 6 <= x <= start + 3]
    new_start = min(cand, key=lambda x: abs(x - start)) if cand else start
    # end: the nearest segment end within -3 s .. +6 s
    cand = [x for x in ends if end - 3 <= x <= end + 6]
    new_end = min(cand, key=lambda x: abs(x - end)) if cand else end
    # still inside a word? move outward to the word boundary
    words = [w for s in segs for w in s.get("words", [])]
    for w in words:
        if w["start"] < new_start < w["end"]:
            new_start = w["start"]
        if w["start"] < new_end < w["end"]:
            new_end = w["end"]
    new_start = max(0.0, new_start - 0.25)
    new_end += 0.35
    if new_end - new_start < min_len or new_end - new_start > max_len:
        return start, end            # snapping broke the length rule: keep the original
    return round(new_start, 2), round(new_end, 2)
