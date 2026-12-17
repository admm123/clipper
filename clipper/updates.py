"""Keep yt-dlp current. Sites change often and an old yt-dlp is the most common
reason downloads break, so on start-up we check PyPI and upgrade in the background.
The new version is used after the next restart."""

from __future__ import annotations

import json
import logging
import subprocess
import sys
import threading
import urllib.request
from importlib.metadata import PackageNotFoundError, version

log = logging.getLogger("clipper.updates")


def _ver(v: str) -> tuple:
    return tuple(int(p) if p.isdigit() else 0 for p in v.split("."))


class YtDlpUpdater:
    def __init__(self, enabled: bool):
        self.enabled = enabled
        self.installed = self._installed()
        self.latest: str | None = None
        self.state = "idle"        # idle | checking | up_to_date | updating | updated | failed | disabled
        self.message: str | None = None

    @staticmethod
    def _installed() -> str | None:
        try:
            return version("yt-dlp")
        except PackageNotFoundError:
            return None

    def start(self) -> None:
        if not self.enabled:
            self.state = "disabled"
            return
        threading.Thread(target=self._run, name="yt-dlp-update", daemon=True).start()

    def _run(self) -> None:
        self.state = "checking"
        try:
            with urllib.request.urlopen("https://pypi.org/pypi/yt-dlp/json", timeout=15) as r:
                self.latest = json.loads(r.read())["info"]["version"]
        except Exception as e:
            self.state, self.message = "failed", f"Could not check for yt-dlp updates: {e}"
            log.warning(self.message)
            return
        if self.installed and _ver(self.latest) <= _ver(self.installed):
            self.state = "up_to_date"
            return
        self.state = "updating"
        log.info("updating yt-dlp %s -> %s", self.installed, self.latest)
        out = subprocess.run(
            [sys.executable, "-m", "pip", "install", "--quiet", "--upgrade", "yt-dlp[default,curl-cffi]"],
            capture_output=True, text=True,
        )
        if out.returncode == 0:
            self.state = "updated"
            self.message = (f"yt-dlp was updated from {self.installed} to {self.latest}. "
                            "Restart Clipper to use the new version.")
        else:
            self.state = "failed"
            self.message = f"yt-dlp update failed: {out.stderr.strip()[-300:]}"
        log.info(self.message)

    def to_dict(self) -> dict:
        return {"installed": self.installed, "latest": self.latest, "state": self.state, "message": self.message}
