"""Loads config.yaml into typed settings. Missing keys fall back to the defaults below."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, PrivateAttr, field_validator

PROJECT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = PROJECT_DIR / "config.yaml"


class ServerCfg(BaseModel):
    host: str = "127.0.0.1"
    port: int = 8000
    open_browser: bool = False


class PathsCfg(BaseModel):
    # Everything Clipper writes goes under data_dir. The others are relative to it
    # unless given as absolute paths.
    data_dir: Path = Path(".")
    jobs_dir: Path = Path("jobs")
    exports_dir: Path = Path("exports")
    models_dir: Path = Path("models")
    database: Path = Path("clipper.db")


class HardwareCfg(BaseModel):
    device: Literal["auto", "cpu", "cuda"] = "auto"


class DownloadCfg(BaseModel):
    max_height: int = 1080
    cookies_from_browser: str | None = None
    auto_update_ytdlp: bool = True
    segment_padding: float = 5      # extra seconds of video around each clip, for trimming later


class ModelByDevice(BaseModel):
    cpu: str
    cuda: str

    def for_device(self, device: str) -> str:
        return self.cuda if device == "cuda" else self.cpu


class TranscribeCfg(BaseModel):
    fast_model: ModelByDevice = ModelByDevice(cpu="small", cuda="large-v3-turbo")
    caption_model: ModelByDevice = ModelByDevice(cpu="small", cuda="large-v3")
    language: str | None = None
    model_source: Literal["huggingface", "modelscope"] = "huggingface"
    chunk_minutes: float = 10
    fast_beam_size: int = 1      # greedy: ~3x faster on CPU, near-identical text
    caption_beam_size: int = 5


DEFAULT_HYPE = ["KEKW", "LUL", "LULW", "OMEGALUL", "LMAO", "LOL", "XD", "Pog", "PogU", "POGGERS",
                "PogChamp", "monkaS", "monkaW", "Kappa", "EZ", "W", "clip", "clip it", "CLIP IT",
                "haha", "hahaha", "xD", "OMG", "WTF", "no way", "wow", "Sadge", "PepeLaugh", "ICANT"]


class LlmCfg(BaseModel):
    enabled: bool = True
    ollama_host: str = "http://127.0.0.1:11434"
    model: ModelByDevice = ModelByDevice(cpu="qwen2.5:3b", cuda="qwen2.5:7b")
    rate_windows: bool = True     # rate every transcript window (finds quiet moments; slow on CPU)
    window_seconds: float = 150
    refine: bool = True           # pick exact start/end + hook title per candidate

    @field_validator("model", mode="before")
    @classmethod
    def _one_model_for_both(cls, v):
        return {"cpu": v, "cuda": v} if isinstance(v, str) else v


class ScoringCfg(BaseModel):
    weights: dict[str, float] = Field(
        default_factory=lambda: {"chat": 0.3, "viewer_clips": 0.2, "llm": 0.3, "audio": 0.2}
    )
    min_gap_seconds: float = 60
    max_candidates: int = 30
    bin_seconds: float = 5
    chat_lag_seconds: float = 5   # viewers type a few seconds after the moment happened
    hype_terms: list[str] = Field(default_factory=lambda: list(DEFAULT_HYPE))


class ClipsCfg(BaseModel):
    min_seconds: float = 15
    max_seconds: float = 60


class RenderCfg(BaseModel):
    encoder: Literal["auto", "nvenc", "x264"] = "auto"
    loudness_lufs: float = -14
    default_layout: Literal["auto", "blur", "split", "face", "crop"] = "auto"   # auto: split if a facecam is known
    caption_style: str = "bold"     # bold | clean | boxed | tall | none
    caption_position: float = 0.62  # vertical centre of the captions, 0 = top, 1 = bottom
    detect_facecam: bool = True     # guess the facecam box from face positions (adjustable in the UI)


class Config(BaseModel):
    _path: Path = PrivateAttr(default=DEFAULT_CONFIG_PATH)   # the config.yaml it came from
    server: ServerCfg = ServerCfg()
    paths: PathsCfg = PathsCfg()
    hardware: HardwareCfg = HardwareCfg()
    download: DownloadCfg = DownloadCfg()
    transcribe: TranscribeCfg = TranscribeCfg()
    llm: LlmCfg = LlmCfg()
    scoring: ScoringCfg = ScoringCfg()
    clips: ClipsCfg = ClipsCfg()
    render: RenderCfg = RenderCfg()

    def resolve_paths(self, base: Path) -> None:
        p = self.paths
        p.data_dir = _abs(p.data_dir, base)
        for name in ("jobs_dir", "exports_dir", "models_dir", "database"):
            setattr(p, name, _abs(getattr(p, name), p.data_dir))


def _abs(p: Path, base: Path) -> Path:
    """~ and Windows paths (D:\\clips → /mnt/d/clips under WSL) are accepted."""
    from .sources import windows_to_wsl

    p = Path(windows_to_wsl(str(p))).expanduser()
    return p if p.is_absolute() else (base / p).resolve()


def load_config(path: Path | None = None) -> Config:
    path = path or DEFAULT_CONFIG_PATH
    data = {}
    if path.exists():
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    cfg = Config.model_validate(data)
    cfg._path = path.resolve()
    cfg.resolve_paths(path.parent)
    for d in (cfg.paths.jobs_dir, cfg.paths.exports_dir, cfg.paths.models_dir, cfg.paths.database.parent):
        d.mkdir(parents=True, exist_ok=True)
    return cfg
