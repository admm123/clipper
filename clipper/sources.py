"""Works out what the user pasted: a supported VOD URL or a local video file."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

PLATFORM_HOSTS = {
    "twitch": ("twitch.tv",),
    "youtube": ("youtube.com", "youtu.be"),
    "kick": ("kick.com",),
}

VIDEO_EXTS = {".mp4", ".mkv", ".mov", ".flv", ".ts", ".webm", ".avi", ".m4v"}


class SourceError(ValueError):
    pass


@dataclass
class Source:
    value: str          # normalised URL or absolute path
    source_type: str    # 'url' | 'file'
    platform: str       # twitch | youtube | kick | local


def _windows_to_wsl(p: str) -> str:
    """Let people paste C:\\Users\\... paths when running inside WSL."""
    m = re.match(r"^([A-Za-z]):[\\/](.*)$", p)
    if m and Path("/mnt").exists():
        return f"/mnt/{m.group(1).lower()}/" + m.group(2).replace("\\", "/")
    return p


def parse_source(raw: str) -> Source:
    raw = raw.strip().strip('"').strip("'")
    if not raw:
        raise SourceError("Paste a Twitch, YouTube or Kick link, or a path to a video file.")

    if re.match(r"^https?://", raw, re.I) or re.match(r"^(www\.)?[\w-]+\.(tv|com|be)/", raw, re.I):
        url = raw if re.match(r"^https?://", raw, re.I) else "https://" + raw
        host = (urlparse(url).hostname or "").lower()
        for platform, hosts in PLATFORM_HOSTS.items():
            if any(host == h or host.endswith("." + h) for h in hosts):
                return Source(url, "url", platform)
        raise SourceError(f"“{host}” is not supported. Use a Twitch, YouTube or Kick link.")

    path = Path(_windows_to_wsl(raw)).expanduser()
    if not path.exists():
        raise SourceError(f"File not found: {path}")
    if path.is_dir():
        raise SourceError(f"That is a folder, not a video file: {path}")
    if path.suffix.lower() not in VIDEO_EXTS:
        raise SourceError(f"Unsupported file type “{path.suffix}”. Use one of: "
                          + ", ".join(sorted(VIDEO_EXTS)))
    return Source(str(path.resolve()), "file", "local")
