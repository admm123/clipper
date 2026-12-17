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
| export (button) | `exports/<date>/<stream>/NN_title.mp4` + `.txt` | 6   |

**Phase 1 notes**
- Twitch chat and viewer clips come from Twitch's own GraphQL API (`clipper/twitch.py`), not
  `chat-downloader`, which is unmaintained. If Twitch changes it, the job still continues and
  shows a warning; only the chat signal is lost.
- Optional time range ("Only part of the stream" on Home "From 1:20:00, To 2:10:00") downloads only that part.
- yt-dlp checks PyPI on start-up and upgrades itself (`download.auto_update_ytdlp`); restart to use it.
- YouTube: yt-dlp recommends a JavaScript runtime (`deno`) or some formats may be missing.
  Not needed for Twitch.

**Phase 2 notes**
- Whisper models download once into `models/` (inside `data_dir`), with progress, SHA-256 check and resume.
- If huggingface.co is blocked, set `transcribe.model_source: modelscope` (mirror of the same models).
- Speed on this 14-thread CPU with `small`: about 4× real time (a 3-hour stream ≈ 40–45 min).
- The **Transcript** tab on a stream page lets you search it and play the audio from any line.

**Phase 3 notes**
- Signals on a 5 s grid: chat activity vs the stream's own baseline (+ hype words, shifted back by the
  chat delay), viewer clips weighted by views, loudness spikes vs the surrounding 2 minutes, and an
  optional local LLM rating transcript windows. Missing signals hand their weight to the others.
- The LLM (Ollama) also picks a self-contained start/end and writes a hook title per candidate.
  Without it, clips are cut around the peak and snapped to sentence boundaries.
- LLM answers are cached in `llm_cache.json`, so rerunning **Find highlights** after changing weights is instant.
- Install Ollama (optional): `curl -fsSL https://ollama.com/install.sh | sh`, then
  `ollama pull qwen2.5:3b` (CPU) or `ollama pull qwen2.5:7b` (GPU).
- The stream page shows the score timeline and ranked moments with reasons; the editor links to the
  VOD at that moment.

**Phase 4 notes**
- Only the video around each highlight is downloaded (plus `download.segment_padding` seconds each side),
  3 sections at a time, through yt-dlp. Each section's timing is verified by matching its audio.
- Previews are 540×960 and take ~6–8 s per 30 s clip on this CPU. Pick another layout per clip in
  Review or the editor and it re-renders right away.
- Layouts: **blurred fill** (safe default), **split screen** (facecam on top, gameplay below; the facecam
  box is guessed automatically and can be redrawn with **Facecam…**, saved per streamer in
  `presets.json`), **follow face** (OpenCV YuNet, smoothed with a dead zone).
- YouTube needs a JavaScript runtime or it throttles downloads; `deno` is installed as a dependency.

**Phase 5 notes (captions)**
- Previews get word-by-word captions right away from the quick transcript; the word being spoken
  is highlighted. Four styles (Bold, Clean, Boxed, Tall) use fonts bundled in `clipper/fonts/`
  (SIL Open Font License), so they look the same on every machine. The UI fonts (Space Grotesk, Inter,
  also OFL) are bundled too, so the app works offline.
- The accurate model (`transcribe.caption_model`, default `small` on CPU, `large-v3` on GPU) re-transcribes
  only the clips you export, or one clip when you click **Make accurate captions** (~1 min on CPU).
- Words you correct by hand are never overwritten.

**Phase 6 notes (review, edit, export)**
- In **Review** or on a stream's Clips tab: ✓ approve / ✕ reject / Edit per clip (keys above).
- **Edit** opens the clip editor: title; trim start/end (within the downloaded video); layout incl.
  **Crop (fill the screen)**, a 9:16 window you place, and a crop for the blurred layout; caption style,
  height and word fixes; **text on screen** (font, size, colour, outline/box, from–to seconds,
  drag it on the video). **Save & render** shows the result in ~10–20 s.
- **Export approved** renders each approved clip at 1080×1920, 60 fps, −14 LUFS into
  `exports/<date>/<stream>/`, with a `.txt` next to it (title, description, hashtags; written by
  the local LLM when Ollama runs, otherwise from the clip title and transcript).
- **Upload** (on exported clips, key U): text ready for YouTube Shorts, TikTok and Instagram Reels within
  each platform's limits, *Copy & open* buttons for each upload page, *Show in folder* (Windows Explorer
  under WSL), Download, and a "Posted" tick per platform. Uploading itself stays manual: YouTube and
  TikTok keep videos uploaded by apps they have not audited private.

**Using the UI** (left rail: Home, Review, Exports, Settings)
- **Home**: paste a link (or drop / choose a video file, which is copied into `<data_dir>/uploads/`),
  optional "Only part of the stream" range, then **Find clips**. Below: running jobs with progress,
  "N clips waiting for you", the best waiting moments, and every stream as a card.
- **Stream page** (click a card): pipeline steps (hover a finished step for ↻ rerun), warnings, export
  progress, and tabs **Clips** (grid; keys ← → ↑ ↓, A, R, E, U, Space), **Timeline** (score chart, hover
  for values, click to listen), **Transcript** (search + play) and **Log**.
- **Review**: one clip at a time, big. ← reject, → approve, ↑ ↓ back / skip, E full editor, Space play,
  M sound. Quick layout, caption style and hook-line changes re-render on the spot.
  Review on Home goes through every waiting clip, best first; Review on a stream page through that stream.
- **Editor**: preview with draggable texts and caption line, trim on a waveform (drag the green box or
  its edges), tabs Look / Words / Text / Share. Ctrl+S saves and renders, [ ] previous / next clip,
  Esc goes back.
- **Exports**: every exported video with Upload, Show in folder and Download.

**Settings**: click **Settings** in the left rail to change folders, models, language, scoring weights,
LLM and more. Changes are written to `config.yaml` (comments kept). Most apply immediately;
folders, device, encoder and port need a restart, which the Settings page can do.

**Where files go**: everything is under `paths.data_dir` in `config.yaml` (default: this folder).
Set it to e.g. `~/clipper-data` or `D:\Clipper` (Windows paths work under WSL).

## Status

- [x] Phase 0: project, config, ffmpeg/GPU detection, SQLite, job runner with resume, UI shell
- [x] Phase 1: downloader (audio + chat + viewer clips, time range, local files, yt-dlp auto-update)
- [x] Phase 2: transcription (chunked + resumable, word timestamps, searchable transcript with audio playback)
- [x] Phase 3: highlight detection (chat, viewer clips, loudness, optional local LLM; Highlights view)
- [x] Phase 4: video sections + vertical 9:16 previews (blur / split screen / face-follow)
- [x] Phase 5: captions (word highlight, 4 styles, accurate second pass, word fixes)
- [x] Phase 6: review (approve/reject, keyboard), clip editor (trim, crop, text on screen), export
