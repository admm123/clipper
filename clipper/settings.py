"""Settings editable from the UI. config.yaml stays the single source of truth: the UI
reads it, validates changes with the same pydantic models, and writes them back in place
(keeping the comments). Most changes apply at once; a few need a restart."""

from __future__ import annotations

import copy
import io
import json
import os
import urllib.request
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from .config import Config, load_config

WHISPER_MODELS = [
    ("tiny", "tiny · 75 MB · fastest, rough"),
    ("base", "base · 145 MB"),
    ("small", "small · 480 MB · good on CPU"),
    ("medium", "medium · 1.5 GB · better, slow on CPU"),
    ("large-v3", "large-v3 · 3 GB · best, needs a GPU"),
    ("large-v3-turbo", "large-v3-turbo · 1.6 GB · fast + good on GPU (Hugging Face only)"),
]
LANGUAGES = [("", "Auto-detect"), ("en", "English"), ("de", "German"), ("cs", "Czech"),
             ("sk", "Slovak"), ("pl", "Polish"), ("es", "Spanish"), ("fr", "French"),
             ("it", "Italian"), ("pt", "Portuguese"), ("nl", "Dutch"), ("ru", "Russian"),
             ("uk", "Ukrainian"), ("tr", "Turkish"), ("ja", "Japanese"), ("ko", "Korean")]

# type: text | path | number | bool | select | model.  restart: needs an app restart.
SPEC: list[dict] = [
    {"title": "Storage", "fields": [
        {"key": "paths.data_dir", "label": "Data folder", "type": "path", "restart": True,
         "help": "Where everything is saved. Linux paths (~/clipper-data) are fastest; Windows paths "
                 "like D:\\Clipper also work. Move the old jobs folder and clipper.db over to keep old jobs."},
        {"key": "paths.jobs_dir", "label": "Jobs folder", "type": "path", "restart": True, "advanced": True,
         "help": "Inside the data folder unless absolute. One subfolder per job."},
        {"key": "paths.exports_dir", "label": "Exports folder", "type": "path", "restart": True,
         "help": "Approved clips, ready to upload. Inside the data folder unless absolute."},
        {"key": "paths.models_dir", "label": "Models folder", "type": "path", "restart": True, "advanced": True,
         "help": "Downloaded whisper models."},
        {"key": "paths.database", "label": "Database file", "type": "path", "restart": True, "advanced": True,
         "help": "Job list. Inside the data folder unless absolute."},
    ]},
    {"title": "Hardware", "fields": [
        {"key": "hardware.device", "label": "Device", "type": "select", "restart": True,
         "options": [["auto", "Auto (GPU if found, else CPU)"], ["cpu", "CPU"], ["cuda", "NVIDIA GPU (CUDA)"]],
         "help": "Auto uses an NVIDIA GPU when one is found."},
        {"key": "render.encoder", "label": "Video encoder", "type": "select", "restart": True,
         "options": [["auto", "Auto"], ["nvenc", "NVENC (NVIDIA GPU)"], ["x264", "x264 (CPU)"]]},
    ]},
    {"title": "Download", "fields": [
        {"key": "download.max_height", "label": "Max video quality", "type": "select",
         "options": [[720, "720p"], [1080, "1080p"], [1440, "1440p"], [2160, "4K"]],
         "help": "Only the clip segments are downloaded as video."},
        {"key": "download.cookies_from_browser", "label": "Browser cookies", "type": "select",
         "options": [["", "None"], ["firefox", "Firefox"], ["chrome", "Chrome"], ["edge", "Edge"],
                     ["brave", "Brave"], ["chromium", "Chromium"]],
         "help": "Only for sub-only VODs. Must be a browser installed inside WSL/Linux."},
        {"key": "download.segment_padding", "label": "Extra video around clips (s)", "type": "number",
         "min": 0, "max": 30, "step": 1, "help": "Lets you extend a clip later without downloading again."},
        {"key": "download.auto_update_ytdlp", "label": "Auto-update yt-dlp", "type": "bool",
         "help": "Check for a new yt-dlp on start-up. Sites change often and old versions break."},
    ]},
    {"title": "Transcription", "fields": [
        {"key": "transcribe.fast_model.cpu", "label": "Fast model (CPU)", "type": "model",
         "help": "Transcribes the whole VOD to find highlights."},
        {"key": "transcribe.fast_model.cuda", "label": "Fast model (GPU)", "type": "model"},
        {"key": "transcribe.caption_model.cpu", "label": "Caption model (CPU)", "type": "model",
         "help": "Only runs on the chosen clips, so a bigger model is fine."},
        {"key": "transcribe.caption_model.cuda", "label": "Caption model (GPU)", "type": "model"},
        {"key": "transcribe.language", "label": "Language", "type": "select", "options": LANGUAGES,
         "help": "Auto-detect locks the language after the first minutes with speech."},
        {"key": "transcribe.model_source", "label": "Model download source", "type": "select",
         "options": [["huggingface", "Hugging Face (official)"], ["modelscope", "ModelScope (mirror)"]],
         "help": "Use the mirror if huggingface.co is blocked on your network."},
        {"key": "transcribe.fast_beam_size", "label": "Fast pass beam size", "type": "number", "min": 1,
         "max": 10, "step": 1, "advanced": True, "help": "1 = greedy, about 3× faster on CPU."},
        {"key": "transcribe.caption_beam_size", "label": "Caption beam size", "type": "number", "min": 1,
         "max": 10, "step": 1, "advanced": True},
        {"key": "transcribe.chunk_minutes", "label": "Chunk length (minutes)", "type": "number", "min": 1,
         "max": 60, "step": 1, "advanced": True,
         "help": "Progress is saved after each chunk, so a crash only loses one chunk."},
    ]},
    {"title": "Highlights", "fields": [
        {"key": "scoring.weights.chat", "label": "Weight: chat activity", "type": "number", "min": 0, "max": 1, "step": 0.05},
        {"key": "scoring.weights.viewer_clips", "label": "Weight: viewer clips", "type": "number", "min": 0, "max": 1, "step": 0.05},
        {"key": "scoring.weights.audio", "label": "Weight: audio loudness", "type": "number", "min": 0, "max": 1, "step": 0.05},
        {"key": "scoring.weights.llm", "label": "Weight: AI (LLM) rating", "type": "number", "min": 0, "max": 1, "step": 0.05,
         "help": "Weights don't need to add up to 1; they are normalised."},
        {"key": "scoring.max_candidates", "label": "Max candidates per VOD", "type": "number", "min": 1, "max": 100, "step": 1},
        {"key": "scoring.min_gap_seconds", "label": "Min gap between highlights (s)", "type": "number", "min": 0, "max": 600, "step": 5},
        {"key": "scoring.chat_lag_seconds", "label": "Chat delay (s)", "type": "number", "min": 0, "max": 30,
         "step": 1, "help": "Viewers type a few seconds after the moment; the chat curve is moved back by this."},
        {"key": "scoring.hype_terms", "label": "Hype words in chat", "type": "list",
         "help": "Messages with these words count extra. Comma-separated; add your streamer's emotes."},
        {"key": "scoring.bin_seconds", "label": "Scoring resolution (s)", "type": "number", "min": 1, "max": 30,
         "step": 1, "advanced": True},
        {"key": "clips.min_seconds", "label": "Min clip length (s)", "type": "number", "min": 5, "max": 180, "step": 1},
        {"key": "clips.max_seconds", "label": "Max clip length (s)", "type": "number", "min": 5, "max": 180, "step": 1},
    ]},
    {"title": "AI (local LLM via Ollama)", "fields": [
        {"key": "llm.enabled", "label": "Use the LLM", "type": "bool",
         "help": "Rates transcript windows and writes hook titles. Slow on CPU; highlights still work without it."},
        {"key": "llm.ollama_host", "label": "Ollama address", "type": "text"},
        {"key": "llm.model.cpu", "label": "Model (CPU)", "type": "text", "suggest": "ollama",
         "help": "An Ollama model name. Small models (qwen2.5:3b) are about 2× faster on CPU."},
        {"key": "llm.model.cuda", "label": "Model (GPU)", "type": "text", "suggest": "ollama",
         "help": "e.g. qwen2.5:7b or llama3.1:8b."},
        {"key": "llm.rate_windows", "label": "Rate the whole transcript", "type": "bool",
         "help": "Finds good moments that have no chat or noise. The slowest part on CPU."},
        {"key": "llm.refine", "label": "Pick exact cuts + titles", "type": "bool",
         "help": "Per candidate: a self-contained start/end and a hook title."},
        {"key": "llm.window_seconds", "label": "Rating window (s)", "type": "number", "min": 30, "max": 600,
         "step": 10, "advanced": True},
    ]},
    {"title": "Render", "fields": [
        {"key": "render.default_layout", "label": "Default layout", "type": "select",
         "options": [["auto", "Auto (split screen if a facecam is known, else blur)"], ["blur", "Blurred fill"],
                     ["crop", "Crop (fill the screen)"],
                     ["split", "Split screen (facecam on top)"], ["face", "Follow the face"]],
         "help": "You can change the layout per clip in Highlights."},
        {"key": "render.caption_style", "label": "Default caption style", "type": "select",
         "options": [["bold", "Bold (Anton, yellow word)"], ["clean", "Clean (Poppins, green word)"],
                     ["boxed", "Boxed (white on dark box)"], ["tall", "Tall (Bebas Neue, cyan word)"],
                     ["none", "No captions"]],
         "help": "Changeable per clip in the editor."},
        {"key": "render.caption_position", "label": "Default caption height", "type": "number", "min": 0.1,
         "max": 0.9, "step": 0.01, "help": "0 = top, 1 = bottom. 0.62 sits below a split-screen facecam."},
        {"key": "render.detect_facecam", "label": "Detect facecam automatically", "type": "bool",
         "help": "Guesses the facecam box from face positions; you can adjust it per streamer."},
        {"key": "render.loudness_lufs", "label": "Loudness target (LUFS)", "type": "number", "min": -30,
         "max": -5, "step": 1, "help": "-14 is what TikTok, YouTube Shorts and Reels normalise to."},
    ]},
    {"title": "Server", "fields": [
        {"key": "server.port", "label": "Port", "type": "number", "min": 1024, "max": 65535, "step": 1,
         "restart": True, "advanced": True},
        {"key": "server.open_browser", "label": "Open browser on start", "type": "bool", "advanced": True},
    ]},
]
FIELDS = {f["key"]: f for s in SPEC for f in s["fields"]}
RESTART_KEYS = {k for k, f in FIELDS.items() if f.get("restart")}
NULLABLE = {"download.cookies_from_browser", "transcribe.language"}


def _get(d: dict, key: str) -> Any:
    for part in key.split("."):
        if not isinstance(d, dict) or part not in d:
            return None
        d = d[part]
    return d


def _set(d: dict, key: str, value: Any, defaults: dict | None = None) -> None:
    """Set a dotted key. A missing parent is filled from `defaults`, so setting
    llm.model.cpu alone still leaves a complete {cpu, cuda} pair."""
    parts = key.split(".")
    for depth, part in enumerate(parts[:-1]):
        if part not in d or not isinstance(d[part], dict):
            sub = _get(defaults or {}, ".".join(parts[: depth + 1]))
            d[part] = copy.deepcopy(sub) if depth == len(parts) - 2 and isinstance(sub, dict) else {}
        d = d[part]
    d[parts[-1]] = value


def raw_values(path: Path) -> dict:
    """Settings as written in config.yaml (paths unresolved), with defaults filled in."""
    data = yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else {}
    full = Config.model_validate(data or {}).model_dump(mode="json")
    return {k: _get(full, k) for k in FIELDS}


class SettingsError(ValueError):
    def __init__(self, errors: dict[str, str]):
        super().__init__("; ".join(f"{k}: {v}" for k, v in errors.items()))
        self.errors = errors


def _coerce(key: str, value: Any) -> Any:
    f = FIELDS[key]
    if key in NULLABLE and value in ("", None):
        return None
    if f["type"] == "number":
        try:
            num = float(value)
        except (TypeError, ValueError):
            raise SettingsError({key: "must be a number"})
        if "min" in f and num < f["min"] or "max" in f and num > f["max"]:
            raise SettingsError({key: f"must be between {f['min']} and {f['max']}"})
        return int(num) if f.get("step", 1) == 1 and num.is_integer() else num
    if f["type"] == "bool":
        return bool(value)
    if f["type"] == "list":
        items = value if isinstance(value, list) else str(value or "").split(",")
        return [str(x).strip() for x in items if str(x).strip()]
    if f["type"] == "path" and not str(value or "").strip():
        raise SettingsError({key: "can't be empty (use . for the current folder)"})
    if f["type"] == "select" and isinstance(f["options"][0][0], int):
        return int(value)
    return str(value).strip() if value is not None else value


def save(path: Path, changes: dict[str, Any]) -> Config:
    """Validate and write changes (dotted keys) to config.yaml, keeping its comments.
    Returns the newly loaded Config."""
    from ruamel.yaml import YAML

    unknown = set(changes) - set(FIELDS)
    if unknown:
        raise SettingsError({k: "unknown setting" for k in unknown})
    coerced, errors = {}, {}
    for k, v in changes.items():
        try:
            coerced[k] = _coerce(k, v)
        except SettingsError as e:
            errors.update(e.errors)
    changes = coerced

    data = yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else {}
    data = copy.deepcopy(data or {})
    defaults = Config.model_validate(data).model_dump(mode="json")
    for k, v in changes.items():
        _set(data, k, v, defaults)
    try:
        cfg = Config.model_validate(data)
    except ValidationError as e:
        errors.update({".".join(map(str, err["loc"])): err["msg"] for err in e.errors()})
        raise SettingsError(errors)
    if cfg.clips.min_seconds > cfg.clips.max_seconds:
        errors["clips.min_seconds"] = "must not be longer than the max clip length"
    if sum(cfg.scoring.weights.values()) <= 0:
        errors["scoring.weights.chat"] = "at least one weight must be above 0"
    if errors:
        raise SettingsError(errors)

    # folders must be creatable before we commit to them
    test = cfg.model_copy(deep=True)
    test.resolve_paths(path.parent)
    for key in ("paths.data_dir", "paths.jobs_dir", "paths.exports_dir", "paths.models_dir"):
        if key in changes:
            folder = Path(_get(test.model_dump(), key))
            try:
                folder.mkdir(parents=True, exist_ok=True)
                probe = folder / ".clipper-write-test"
                probe.write_text("ok")
                probe.unlink()
            except OSError as e:
                raise SettingsError({key: f"can't write to {folder}: {e.strerror or e}"})

    y = YAML()
    y.preserve_quotes = True
    y.width = 120
    y.representer.add_representer(type(None), lambda r, _: r.represent_scalar("tag:yaml.org,2002:null", "null"))
    doc = y.load(path.read_text(encoding="utf-8")) if path.exists() else None
    if doc is None:
        from ruamel.yaml.comments import CommentedMap
        doc = CommentedMap()
    for k, v in changes.items():
        _set(doc, k, v, defaults)
    buf = io.StringIO()
    y.dump(doc, buf)
    tmp = path.with_suffix(".yaml.tmp")
    tmp.write_text(buf.getvalue(), encoding="utf-8")
    os.replace(tmp, path)
    return load_config(path)


def apply_live(running: Config, new: Config) -> None:
    """Copy settings that don't need a restart into the running config."""
    for section in ("download", "transcribe", "llm", "scoring", "clips"):
        setattr(running, section, getattr(new, section))
    running.render.loudness_lufs = new.render.loudness_lufs
    running.server.open_browser = new.server.open_browser


def restart_pending(boot_values: dict, path: Path) -> list[str]:
    """Restart-only settings whose saved value differs from what the app started with."""
    now = raw_values(path)
    return [FIELDS[k]["label"] for k in sorted(RESTART_KEYS) if now.get(k) != boot_values.get(k)]


def downloaded_models(models_dir: Path) -> list[str]:
    if not models_dir.exists():
        return []
    return sorted(p.name for p in models_dir.iterdir() if (p / ".complete").exists())


def ollama_models(host: str) -> list[str] | None:
    """Installed Ollama models, or None if Ollama isn't reachable."""
    try:
        with urllib.request.urlopen(host.rstrip("/") + "/api/tags", timeout=1.5) as r:
            return sorted(m["name"] for m in json.loads(r.read()).get("models", []))
    except Exception:
        return None


def spec_for_ui() -> list[dict]:
    out = copy.deepcopy(SPEC)
    for s in out:
        for f in s["fields"]:
            if f["type"] == "model":
                f["options"] = [list(m) for m in WHISPER_MODELS]
            elif f["type"] == "select":
                f["options"] = [list(o) for o in f["options"]]
    return out
