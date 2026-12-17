"""Manual upload helpers: per-platform text (title / caption within each platform's limits),
the upload page to open, and showing the exported file in the system file manager.

Direct API upload is deliberately not used: YouTube and TikTok keep videos uploaded by
unaudited API apps private, and Instagram needs a Meta business app."""

from __future__ import annotations

import os
import platform
import subprocess
import sys
from pathlib import Path

PLATFORMS = {
    "youtube": {
        "label": "YouTube Shorts",
        "url": "https://www.youtube.com/upload",
        "hint": "Opens YouTube Studio's upload window. Drop the video in, paste the title and description. "
                "Vertical videos up to 3 minutes become Shorts automatically.",
    },
    "tiktok": {
        "label": "TikTok",
        "url": "https://www.tiktok.com/tiktokstudio/upload",
        "hint": "Opens TikTok Studio's upload page. Drop the video in and paste the caption.",
    },
    "instagram": {
        "label": "Instagram Reels",
        "url": "https://www.instagram.com/",
        "hint": "Opens Instagram. Click '+ Create', then Post, drop the video in (it is posted as a Reel) and paste the caption.",
    },
}


def _tags(upload: dict, limit: int) -> list[str]:
    tags, seen = [], set()
    for t in upload.get("hashtags") or []:
        t = "#" + str(t).lstrip("#").replace(" ", "")
        if len(t) > 1 and t.lower() not in seen:
            seen.add(t.lower())
            tags.append(t)
    return tags[:limit]


def _cut(text: str, n: int) -> str:
    text = (text or "").strip()
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def fields(upload: dict) -> dict[str, list[dict]]:
    """Ready-to-paste text per platform. Limits: YouTube title 100 / description 5000,
    TikTok caption 2200, Instagram caption 2200 with at most 30 hashtags."""
    title = (upload.get("title") or "").strip()
    desc = (upload.get("description") or "").strip()
    yt_tags = _tags(upload, 15)
    if not any(t.lower() == "#shorts" for t in yt_tags):
        yt_tags.insert(0, "#Shorts")
    tt_tags = [t for t in _tags(upload, 10) if t.lower() != "#shorts"]
    ig_tags = [t for t in _tags(upload, 30) if t.lower() != "#shorts"]
    return {
        "youtube": [
            {"name": "title", "label": "Title", "value": _cut(title, 100), "max": 100},
            {"name": "description", "label": "Description",
             "value": _cut("\n\n".join(x for x in (desc, " ".join(yt_tags)) if x), 5000), "max": 5000},
        ],
        "tiktok": [
            {"name": "caption", "label": "Caption",
             "value": _cut(" ".join(x for x in (title, " ".join(tt_tags)) if x), 2200), "max": 2200},
        ],
        "instagram": [
            {"name": "caption", "label": "Caption",
             "value": _cut("\n\n".join(x for x in (title, desc, " ".join(ig_tags)) if x), 2200), "max": 2200},
        ],
    }


def is_wsl() -> bool:
    try:
        return "microsoft" in Path("/proc/version").read_text().lower()
    except OSError:
        return False


def reveal(path: Path) -> None:
    """Open the file manager with the file selected (Windows Explorer when running under WSL)."""
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"{path} no longer exists. Export the clip again.")
    if is_wsl():
        win = subprocess.run(["wslpath", "-w", str(path)], capture_output=True, text=True, check=True).stdout.strip()
        subprocess.Popen(["explorer.exe", f"/select,{win}"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    elif sys.platform == "win32":
        subprocess.Popen(["explorer", f"/select,{path}"])
    elif sys.platform == "darwin":
        subprocess.Popen(["open", "-R", str(path)])
    else:
        opener = "xdg-open" if platform.system() == "Linux" else "open"
        subprocess.Popen([opener, str(path.parent)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         env={**os.environ})
