"""Face detection (OpenCV YuNet) for the face-tracking crop and the facecam guess.

The YuNet model (230 KB) is downloaded once from the official OpenCV model zoo on GitHub."""

from __future__ import annotations

import hashlib
import subprocess
import threading
import urllib.request
from pathlib import Path

import numpy as np

YUNET_URL = ("https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/"
             "face_detection_yunet_2023mar.onnx")
YUNET_SHA256 = "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4"
SAMPLE_W, SAMPLE_H = 640, 360

_lock = threading.Lock()


class FaceError(Exception):
    pass


def ensure_model(models_dir: Path) -> Path:
    path = models_dir / "face_detection_yunet_2023mar.onnx"
    with _lock:
        if path.exists():
            return path
        try:
            req = urllib.request.Request(YUNET_URL, headers={"User-Agent": "clipper"})
            with urllib.request.urlopen(req, timeout=60) as r:
                data = r.read()
        except Exception as e:
            raise FaceError(f"Could not download the face detection model from GitHub ({e}).") from e
        if hashlib.sha256(data).hexdigest() != YUNET_SHA256:
            raise FaceError("The downloaded face detection model has the wrong checksum.")
        models_dir.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".part")
        tmp.write_bytes(data)
        tmp.replace(path)
    return path


def sample_frames(video: Path, start: float, duration: float, fps: float = 3.0):
    """Yield (t, BGR frame at 640x360) every 1/fps seconds, decoded by ffmpeg."""
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin",
           "-ss", f"{max(0, start):.3f}", "-i", str(video), "-t", f"{duration:.3f}",
           "-vf", f"fps={fps},scale={SAMPLE_W}:{SAMPLE_H}", "-f", "rawvideo", "-pix_fmt", "bgr24", "-"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    size = SAMPLE_W * SAMPLE_H * 3
    i = 0
    try:
        while True:
            buf = proc.stdout.read(size)  # type: ignore[union-attr]
            if len(buf) < size:
                break
            yield i / fps, np.frombuffer(buf, np.uint8).reshape(SAMPLE_H, SAMPLE_W, 3)
            i += 1
    finally:
        proc.kill()
        proc.wait()


def detect(model_path: Path, frames) -> list[tuple[float, list[tuple[float, float, float, float, float]]]]:
    """[(t, [(x, y, w, h, score), ...])] with boxes normalised to 0..1."""
    import cv2

    det = cv2.FaceDetectorYN.create(str(model_path), "", (SAMPLE_W, SAMPLE_H), 0.6, 0.3, 50)
    out = []
    for t, frame in frames:
        _, faces = det.detect(frame)
        boxes = []
        if faces is not None:
            for f in faces:
                x, y, w, h, score = float(f[0]), float(f[1]), float(f[2]), float(f[3]), float(f[-1])
                boxes.append((x / SAMPLE_W, y / SAMPLE_H, w / SAMPLE_W, h / SAMPLE_H, score))
        out.append((t, boxes))
    return out


def track_x(detections, duration: float, step: float = 0.1, dead_zone: float = 0.06) -> list[tuple[float, float]]:
    """Smoothed horizontal face centre (0..1) every `step` seconds.

    Holds still while the face stays within a dead zone (a static shot looks better than a
    crop that follows every head movement) and eases to a new position when it moves away."""
    pts = []
    for t, boxes in detections:
        if boxes:
            x, y, w, h, s = max(boxes, key=lambda b: b[2] * b[3] * b[4])   # biggest, most confident
            pts.append((t, x + w / 2))
    if not pts:
        return [(0.0, 0.5)]
    ts = np.array([p[0] for p in pts])
    xs = np.array([p[1] for p in pts])
    # median over ~1 s removes single wrong detections
    k = 3
    med = np.array([np.median(xs[max(0, i - k): i + k + 1]) for i in range(len(xs))])
    out = []
    target = cur = float(med[0])
    t = 0.0
    while t <= duration + 1e-6:
        j = int(np.searchsorted(ts, t, side="right")) - 1
        want = float(med[max(0, j)])
        if abs(want - target) > dead_zone:
            target = want
        cur += (target - cur) * 0.12           # ease: ~1 s to settle at 10 steps/s
        out.append((round(t, 2), round(cur, 4)))
        t += step
    return out


def guess_facecam(detections, frames: list[np.ndarray] | None = None,
                  min_share: float = 0.5) -> list[float] | None:
    """If a face sits in the same small area in most frames, it's a facecam overlay.
    Return its box [x, y, w, h] (0..1). The box edges are found as straight edges that
    stay in place across frames (the overlay border); without them, the box is estimated
    from the face size."""
    boxes = [max(b, key=lambda b: b[4]) for _, b in detections if b]
    if len(boxes) < max(3, min_share * len(detections)):
        return None
    arr = np.array([b[:4] for b in boxes])
    cx = float(np.median(arr[:, 0] + arr[:, 2] / 2))
    cy = float(np.median(arr[:, 1] + arr[:, 3] / 2))
    fw = float(np.median(arr[:, 2]))
    fh = float(np.median(arr[:, 3]))
    spread = float(np.std(arr[:, 0] + arr[:, 2] / 2))
    if fh > 0.45 or spread > 0.08:
        return None          # face fills the screen or moves around: not a facecam overlay
    if frames:
        box = _box_from_edges(frames, cx, cy, fw, fh)
        if box:
            return box
    h = min(1.0, fh * 2.6)
    w = h                    # 16:9 webcam in a 16:9 frame: equal fractions
    x = min(max(0.0, cx - w / 2), 1 - w)
    y = min(max(0.0, cy - h * 0.45), 1 - h)
    return [round(x, 4), round(y, 4), round(w, 4), round(h, 4)]


def _box_from_edges(frames: list[np.ndarray], cx: float, cy: float, fw: float, fh: float):
    import cv2

    acc_x = np.zeros((SAMPLE_H, SAMPLE_W), np.float32)
    acc_y = np.zeros((SAMPLE_H, SAMPLE_W), np.float32)
    for f in frames:
        g = cv2.cvtColor(f, cv2.COLOR_BGR2GRAY).astype(np.float32)
        acc_x += np.abs(cv2.Sobel(g, cv2.CV_32F, 1, 0, ksize=3))
        acc_y += np.abs(cv2.Sobel(g, cv2.CV_32F, 0, 1, ksize=3))
    # a border is strong on average AND present in most frames; moving content averages out
    gx, gy = acc_x / len(frames), acc_y / len(frames)
    W, H = SAMPLE_W, SAMPLE_H
    fx0, fx1 = int((cx - fw / 2) * W), int((cx + fw / 2) * W)
    fy0, fy1 = int((cy - fh / 2) * H), int((cy + fh / 2) * H)
    band_y = slice(max(0, fy0 - int(fh * H)), min(H, fy1 + int(fh * H * 0.5)))
    band_x = slice(max(0, fx0 - int(fw * W)), min(W, fx1 + int(fw * W)))

    def strongest(profile: np.ndarray, lo: int, hi: int, frame_edge: int,
                  at_least: float = 0.0) -> tuple[int, float]:
        """(index, strength) of the strongest line in [lo, hi), or (frame_edge, 0) if none
        stands out. Overlays often touch the frame edge and have no border there."""
        lo, hi = max(0, lo), min(len(profile), hi)
        if hi - lo < 3:
            return frame_edge, 0.0
        seg = profile[lo:hi]
        k = int(np.argmax(seg))
        v = float(seg[k])
        if v > 2.5 * (np.median(profile) + 1e-3) and v >= at_least:
            return lo + k, v
        return frame_edge, 0.0

    col = gx[band_y].mean(axis=0)            # vertical lines near the face's rows
    right, rs = strongest(col, fx1 + 4, int((cx + 0.45) * W), W)
    left, ls = strongest(col, int((cx - 0.45) * W), fx0 - 4, 0, 0.6 * rs)
    if not rs and ls:                        # border only on the left side: re-check right
        right, _ = strongest(col, fx1 + 4, int((cx + 0.45) * W), W, 0.6 * ls)
    row = gy[:, max(0, left): max(left + 1, right)].mean(axis=1)
    bottom, bs = strongest(row, fy1 + 4, int((cy + 0.5) * H), H)
    top, ts = strongest(row, int((cy - 0.5) * H), fy0 - 4, 0, 0.6 * bs)
    if not bs and ts:
        bottom, _ = strongest(row, fy1 + 4, int((cy + 0.5) * H), H, 0.6 * ts)
    w, h = (right - left) / W, (bottom - top) / H
    # sanity: a facecam is bigger than the face and smaller than ~60% of the screen
    if not (fw * 1.5 < w < 0.6 and fh * 1.5 < h < 0.7):
        return None
    return [round(left / W, 4), round(top / H, 4), round(w, 4), round(h, 4)]
