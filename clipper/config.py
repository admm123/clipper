"""Loads config.yaml into typed settings. Missing keys fall back to the defaults below."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field

PROJECT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = PROJECT_DIR / "config.yaml"


class ServerCfg(BaseModel):
    host: str = "127.0.0.1"
    port: int = 8000
    open_browser: bool = False


class PathsCfg(BaseModel):
    jobs_dir: Path = Path("jobs")
    exports_dir: Path = Path("exports")
    database: Path = Path("clipper.db")


class HardwareCfg(BaseModel):
    device: Literal["auto", "cpu", "cuda"] = "auto"


class DownloadCfg(BaseModel):
    max_height: int = 1080
    cookies_from_browser: str | None = None
    auto_update_ytdlp: bool = True


class ModelByDevice(BaseModel):
    cpu: str
    cuda: str

    def for_device(self, device: str) -> str:
        return self.cuda if device == "cuda" else self.cpu


class TranscribeCfg(BaseModel):
    fast_model: ModelByDevice = ModelByDevice(cpu="small", cuda="large-v3-turbo")
    caption_model: ModelByDevice = ModelByDevice(cpu="medium", cuda="large-v3")
    language: str | None = None


class LlmCfg(BaseModel):
    enabled: bool = True
    ollama_host: str = "http://127.0.0.1:11434"
    model: str = "qwen2.5:7b"


class ScoringCfg(BaseModel):
    weights: dict[str, float] = Field(
        default_factory=lambda: {"chat": 0.3, "viewer_clips": 0.2, "llm": 0.3, "audio": 0.2}
    )
    min_gap_seconds: float = 60
    max_candidates: int = 30


class ClipsCfg(BaseModel):
    min_seconds: float = 15
    max_seconds: float = 60


class RenderCfg(BaseModel):
    encoder: Literal["auto", "nvenc", "x264"] = "auto"
    loudness_lufs: float = -14


class Config(BaseModel):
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
        for name in ("jobs_dir", "exports_dir", "database"):
            p: Path = getattr(self.paths, name)
            if not p.is_absolute():
                setattr(self.paths, name, (base / p).resolve())


def load_config(path: Path | None = None) -> Config:
    path = path or DEFAULT_CONFIG_PATH
    data = {}
    if path.exists():
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    cfg = Config.model_validate(data)
    cfg.resolve_paths(path.parent)
    cfg.paths.jobs_dir.mkdir(parents=True, exist_ok=True)
    cfg.paths.exports_dir.mkdir(parents=True, exist_ok=True)
    return cfg
