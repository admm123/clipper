"""Start-up checks: is ffmpeg there, and is there an NVIDIA GPU to use?"""

from __future__ import annotations

import platform
import shutil
import subprocess
from dataclasses import asdict, dataclass, field

from .config import Config


@dataclass
class SystemInfo:
    ffmpeg: str | None            # path, or None if missing
    ffprobe: str | None
    ffmpeg_version: str | None
    cuda_available: bool
    gpu_name: str | None
    nvenc_available: bool
    device: str                   # effective device: "cuda" or "cpu"
    encoder: str                  # effective H.264 encoder: "h264_nvenc" or "libx264"
    os: str = field(default_factory=lambda: f"{platform.system()} {platform.release()}")
    warnings: list[str] = field(default_factory=list)

    @property
    def ffmpeg_ok(self) -> bool:
        return bool(self.ffmpeg and self.ffprobe)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["ffmpeg_ok"] = self.ffmpeg_ok
        return d


def _run(cmd: list[str], timeout: float = 10) -> str | None:
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return out.stdout if out.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def _detect_gpu() -> tuple[bool, str | None]:
    # Preferred: ask CTranslate2 (the engine behind faster-whisper) once it is installed.
    try:
        import ctranslate2  # type: ignore

        if ctranslate2.get_cuda_device_count() > 0:
            name = None
            out = _run(["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"])
            if out:
                name = out.strip().splitlines()[0]
            return True, name
        return False, None
    except Exception:
        pass
    smi = shutil.which("nvidia-smi") or (
        "/usr/lib/wsl/lib/nvidia-smi" if shutil.which("/usr/lib/wsl/lib/nvidia-smi") else None
    )
    if smi:
        out = _run([smi, "--query-gpu=name", "--format=csv,noheader"])
        if out and out.strip():
            return True, out.strip().splitlines()[0]
    return False, None


def detect_system(cfg: Config) -> SystemInfo:
    warnings: list[str] = []
    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    version = None
    nvenc = False
    if ffmpeg:
        out = _run([ffmpeg, "-hide_banner", "-version"])
        if out:
            version = out.splitlines()[0].replace("ffmpeg version ", "").split(" ")[0]
        enc = _run([ffmpeg, "-hide_banner", "-encoders"]) or ""
        nvenc = "h264_nvenc" in enc
    else:
        warnings.append(
            "ffmpeg was not found. Install it (Ubuntu/WSL: `sudo apt install ffmpeg`) "
            "and restart Clipper. Jobs cannot run without it."
        )
    if ffmpeg and not ffprobe:
        warnings.append("ffprobe was not found next to ffmpeg; install the full ffmpeg package.")

    cuda, gpu_name = _detect_gpu()
    wanted = cfg.hardware.device
    if wanted == "cuda" and not cuda:
        warnings.append("config asks for device: cuda but no NVIDIA GPU was found; using CPU.")
    device = "cuda" if (cuda and wanted in ("auto", "cuda")) else "cpu"
    if device == "cpu":
        warnings.append(
            "Running on CPU (no NVIDIA GPU in use). Transcription and the LLM step "
            "will be several times slower; smaller models are used automatically."
        )

    nvenc_usable = nvenc and cuda
    enc_cfg = cfg.render.encoder
    if enc_cfg == "nvenc" and not nvenc_usable:
        warnings.append("config asks for NVENC but it is not usable here; using libx264.")
    encoder = "h264_nvenc" if (nvenc_usable and enc_cfg in ("auto", "nvenc")) else "libx264"

    return SystemInfo(
        ffmpeg=ffmpeg,
        ffprobe=ffprobe,
        ffmpeg_version=version,
        cuda_available=cuda,
        gpu_name=gpu_name,
        nvenc_available=nvenc_usable,
        device=device,
        encoder=encoder,
        warnings=warnings,
    )
