# Clipper

Local stream clipper: Twitch / YouTube / Kick VOD → ranked vertical clips with captions.
Everything runs on your machine. See `Local stream clipper MVP plan.pdf` for the plan.

## Setup (WSL / Ubuntu)

```bash
sudo apt install ffmpeg          # required
python3 -m venv .venv
.venv/bin/pip install -e .
.venv/bin/python -m clipper      # → http://127.0.0.1:8000
```

The app picks an NVIDIA GPU automatically if one is found (CUDA for whisper, NVENC for
encoding) and otherwise falls back to CPU with smaller models. The header shows which one is in use.
Settings live in `config.yaml`.

## Pipeline

Each job lives in `jobs/<job-id>/`. Steps run in order; each reads the previous steps' files,
so a failed step can be resumed or rerun alone (hover a step → ↻).

| Step          | Output                                          | Phase |
|---------------|-------------------------------------------------|-------|
| `fetch`       | `audio.wav`, `chat.json`, `viewer_clips.json`   | 1     |
| `transcribe`  | `transcript.json` (fast model, whole VOD)       | 2     |
| `score`       | `candidates.json`                               | 3     |
| `fetch_video` | `segments/` (video only around candidates)      | 4     |
| `render`      | `clips/` previews (9:16 + captions)             | 4–5   |

**Phase 1 notes**
- Twitch chat and viewer clips come from Twitch's own GraphQL API (`clipper/twitch.py`), not
  `chat-downloader`, which is unmaintained. If Twitch changes it, the job still continues and
  shows a warning; only the chat signal is lost.
- Optional time range in the New job dialog ("From 1:20:00, To 2:10:00") downloads only that part.
- yt-dlp checks PyPI on start-up and upgrades itself (`download.auto_update_ytdlp`); restart to use it.
- YouTube: yt-dlp recommends a JavaScript runtime (`deno`) or some formats may be missing.
  Not needed for Twitch.

**Phase 2 notes**
- Whisper models download once into `models/` (inside `data_dir`), with progress, SHA-256 check and resume.
- If huggingface.co is blocked, set `transcribe.model_source: modelscope` (mirror of the same models).
- Speed on this 14-thread CPU with `small`: about 4× real time (a 3-hour stream ≈ 40–45 min).
- Click **Transcript** on a job to search it and play the audio from any line.

**Settings**: click **Settings** in the header to change folders, models, language, scoring weights,
LLM and more. Changes are written to `config.yaml` (comments kept). Most apply immediately;
folders, device, encoder and port need a restart, which the Settings page can do.

**Where files go**: everything is under `paths.data_dir` in `config.yaml` (default: this folder).
Set it to e.g. `~/clipper-data` or `D:\Clipper` (Windows paths work under WSL).

Captions are re-transcribed per clip with the accurate model (two-pass). Exports go to `exports/<date>/`.

## Status

- [x] Phase 0: project, config, ffmpeg/GPU detection, SQLite, job runner with resume, UI shell
- [x] Phase 1: downloader (audio + chat + viewer clips, time range, local files, yt-dlp auto-update)
- [x] Phase 2: transcription (chunked + resumable, word timestamps, searchable transcript with audio playback)
- [ ] Phase 3: highlight detection
- [ ] Phase 4: vertical render
- [ ] Phase 5: captions
- [ ] Phase 6: review UI + export
