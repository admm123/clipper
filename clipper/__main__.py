"""Entry point: `python -m clipper` starts the local UI at http://127.0.0.1:8000."""

from __future__ import annotations

import argparse
import logging
import os
import sys
import threading
import webbrowser
from pathlib import Path


def _ensure_cuda_libs() -> None:
    """Put pip-installed NVIDIA libraries (cuBLAS, cuDNN) on LD_LIBRARY_PATH.

    faster-whisper needs them on GPU. The loader reads LD_LIBRARY_PATH only when a
    process starts, so if they are missing from it we set it and restart ourselves once.
    Does nothing on machines without the nvidia-* pip packages (e.g. CPU only)."""
    try:
        import nvidia.cublas.lib
        import nvidia.cudnn.lib
    except ImportError:
        return
    # namespace packages in newer wheels: no __file__, so use __path__
    dirs = [list(m.__path__)[0] for m in (nvidia.cublas.lib, nvidia.cudnn.lib)]
    current = os.environ.get("LD_LIBRARY_PATH", "")
    missing = [d for d in dirs if d not in current.split(":")]
    if not missing or os.environ.get("CLIPPER_CUDA_REEXEC"):
        return
    os.environ["LD_LIBRARY_PATH"] = ":".join(missing + ([current] if current else []))
    os.environ["CLIPPER_CUDA_REEXEC"] = "1"   # guard: never loop
    os.execv(sys.executable, [sys.executable, *sys.orig_argv[1:]])


_ensure_cuda_libs()

import uvicorn  # noqa: E402

from . import __version__
from .config import load_config
from .db import Database
from .runner import JobRunner
from .system import detect_system
from .updates import YtDlpUpdater
from .web.app import create_app


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="clipper", description="Local stream clipper")
    ap.add_argument("--config", type=Path, help="path to config.yaml")
    ap.add_argument("--port", type=int, help="override server.port")
    args = ap.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    cfg = load_config(args.config)
    if args.port:
        cfg.server.port = args.port

    system = detect_system(cfg)
    print(f"Clipper {__version__}")
    print(f"  device : {system.device}" + (f" ({system.gpu_name})" if system.gpu_name else ""))
    print(f"  encoder: {system.encoder}")
    print(f"  ffmpeg : {system.ffmpeg or 'NOT FOUND'}")
    for w in system.warnings:
        print(f"  ! {w}", file=sys.stderr)

    db = Database(cfg.paths.database)
    runner = JobRunner(cfg, db, system)
    runner.start()
    updater = YtDlpUpdater(cfg.download.auto_update_ytdlp)
    updater.start()
    app = create_app(cfg, db, system, runner, updater)

    url = f"http://{cfg.server.host}:{cfg.server.port}"
    print(f"\n  Open {url} in your browser\n")
    if cfg.server.open_browser:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()

    uvicorn.run(app, host=cfg.server.host, port=cfg.server.port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
