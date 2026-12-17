# Clipper: project context

Local stream clipper: Twitch VOD (also YouTube / Kick / local files) → ranked vertical 9:16
clips with captions. Runs entirely on the user's machine; web UI at http://127.0.0.1:8000.
The full plan is `Local stream clipper MVP plan.pdf` (Phases 0–6). Setup and pipeline: `README.md`.

## Decisions the user made
- **Phase by phase**, in the PDF's order (not a thin end-to-end prototype first).
- **Twitch VODs first**; YouTube / Kick / local files are secondary.
- **GPU if available, else CPU** (slower). The UI must show which is in use. The work machine has
  no GPU; config picks model sizes per device (`transcribe.fast_model: {cpu, cuda}`).
- Plan changes accepted:
  1. **Twitch viewer clips as a highlight signal** (clips viewers made = votes for a moment).
  2. **Audio + chat first, video later**: `fetch` downloads audio only; `fetch_video` downloads
     video only around the chosen highlights. The full VOD video is never downloaded.
  3. **Two-pass transcription**: fast model over the whole VOD for scoring, accurate model only
     on chosen clips for captions.
- Everything is saved under `paths.data_dir` in `config.yaml` (default: project folder).
- The user prefers plain explanations and wants to be
  asked when a decision is theirs, with improvement ideas welcome.

## Status (as of 2026-12-17, all phases built)
- [x] **Phase 0**: config, ffmpeg/GPU detection, SQLite, background job runner with resume and
  per-step rerun, UI shell.
- [x] **Phase 1** (`clipper/steps/fetch.py`): yt-dlp as a library for metadata + audio only;
  Twitch chat replay and viewer clips via Twitch GQL (`clipper/twitch.py`, not `chat-downloader`,
  which is unmaintained); YouTube live-chat replay; local files; optional time range; yt-dlp
  auto-update on start-up (`clipper/updates.py`).
- [x] **Phase 2** (`clipper/steps/transcribe.py`, `clipper/whisper.py`): faster-whisper with
  word timestamps and VAD; chunked at quiet points and saved per chunk (resumes after crash or
  cancel); language locked after the first chunk; own model downloader (progress, SHA-256,
  resume, `model_source: huggingface | modelscope`); greedy decoding for the fast pass;
  searchable Transcript tab with audio playback.
- [x] **Settings page** (`clipper/settings.py`): every config.yaml option editable in the UI, written
  back with ruamel.yaml (comments kept), validated with the pydantic models, applied live except
  restart-only keys (paths, device, encoder, port); `/api/restart` re-execs the process. New
  config options must also be added to `SPEC` in `settings.py`.
- [x] **Phase 3** (`clipper/steps/score.py`, `clipper/signals.py`, `clipper/llm.py`): chat /
  viewer-clips / loudness / LLM curves on a 5 s grid, weights normalised over the signals that
  exist, peaks ≥ min_gap apart, LLM refine (start/end + hook title, validated), snapped to
  sentence boundaries; `candidates.json`, `scores.json`, `llm_cache.json`; candidates also go to
  the `clips` DB table. Timeline tab with score chart (hover tooltip), listen buttons, "Open VOD" links.
  Tested with a real Ollama (qwen2.5:3b, CPU) on an 8-min YouTube range: 4 window ratings + 7
  refined candidates in 3 min (~20 s of work per minute of stream; `rate_windows: false` halves it).
  **Not tuned on a real Twitch VOD with chat**. Tuning on real
  Twitch VODs is the main open work for Phase 3.
- [x] **Phase 4** (`steps/fetch_video.py`, `steps/render.py`, `video.py`, `faces.py`, `clips.py`):
  sections downloaded via yt-dlp `download_ranges` (3 in parallel; YouTube throttles partial
  downloads to ~0.6x playback per connection), timing verified by audio cross-correlation
  (`video.align_segment`), `segments.json`; previews 540x960 in blur / split / face layouts;
  facecam box auto-guessed (persistent-edge detection around a stable face) and editable in the
  UI, stored per streamer in `<data_dir>/presets.json`; on-demand re-render endpoint.
  Twitch/Kick sections are fetched segment by segment (`hls.py`: playlist parse, 4 parallel
  requests with timeout/retry, local cut) because ffmpeg 6.1's HLS demuxer hangs at random on
  Kick (same section stalled 3/3 via yt-dlp). A timing probe per job (`hls.measure_shift`) compares
  the playlist clock with audio.wav. The yt-dlp path (YouTube) has a stall watchdog that kills its
  ffmpeg after 60 s without file growth and keeps the file if it is already complete. A failed
  section no longer loses the others; finished files are reused on rerun.
  Lessons: direct ffmpeg on YouTube URLs now returns 403 (needs yt-dlp's cookies), and YouTube
  audio for a time range is downloaded whole (fast) and trimmed locally.
- [x] **Phase 5** (`captions.py`): ASS file per clip (PlayRes 1080x1920, libass `subtitles` filter
  with `fontsdir=clipper/fonts`, bundled OFL fonts Anton / Poppins ExtraBold / Bebas Neue); one
  Dialogue per word with the current word highlighted; styles bold / clean / boxed / tall / none.
  Previews use fast-pass words; `clips.accurate_words` re-transcribes clip ± padding with
  `caption_model` (default CPU model lowered from medium to small: ~60 s per 30 s clip on CPU).
  Hand-corrected words (`meta.words_source == "edited"`) are never overwritten.
- [x] **Phase 6**: approve / reject (buttons + keys), clip editor dialog (title, trim within the
  downloaded segment, layouts incl. new `crop` = user-placed 9:16 window filling the screen, crop
  for blur, captions style/height/word fixes, text overlays with font/size/colour/box/time range,
  dragged on the video). Saved in `clip.meta.edit = {captions, texts, crop}` via PATCH
  `/api/clips/{id}`. `export.py`: background export of approved clips (accurate captions → final
  1080x1920 60 fps render → `exports/<date>/<stream>/NN_title.mp4` + `.txt` with title,
  description, hashtags from Ollama or a template). Tested in headless Chromium (Playwright with
  the cached chromium in `~/.cache/ms-playwright`), including drag, crop and re-render.
- [x] **Upload helper** (`upload.py`, Upload dialog): per-platform text within limits, copy + open
  upload page (youtube.com/upload, tiktok.com/tiktokstudio/upload, instagram.com), reveal file in
  Explorer via `wslpath -w` + `explorer.exe /select,`, download, "posted" tick in `meta.posted`.
  The user decided against API upload: YouTube (videos.insert) and TikTok (Content Posting API) keep
  uploads from unaudited apps private; Instagram needs a Meta business app. TikTok page untested
  (TikTok blocked on the work network); Explorer reveal not clicked in tests.
- [x] **UI redesign "Creator"** (user picked it from 3 mockup directions:
  Dark studio, Light editorial, Creator): dark violet theme, lime = go, violet accent,
  Space Grotesk + Inter bundled in `clipper/fonts/`. Hash-routed pages in one `app.js`: `#/` Home
  (paste/drop box, running jobs, waiting card, top moments, stream cards), `#/job/<id>[/tab]` (pipeline,
  tabs clips/timeline/transcript/log), `#/review[/<job>|/all][/<clip>]` (swipe-style deck),
  `#/clip/<id>` (editor with waveform trim), `#/exports`, `#/settings`. Facecam, crop, upload and confirm
  stay `<dialog>`s; errors are toasts. Backend additions: `GET /api/clips?status=&exported=`, job
  `clips` counts in `/api/jobs`, `/api/jobs/{id}/thumb` (platform thumbnail or a frame), `/api/jobs/{id}/log`,
  `/api/clips/{id}/waveform`, `PUT /api/upload?name=` (dropped files → `<data_dir>/uploads/`),
  `llm` status in `/api/system`. Chart signal colours are validated for CVD on the dark surface.
  Tested headless at 1440×950 and 1280×720 (all pages, keys, render, crop, upload, file drop).
- Ideas not built yet: zoom/punch-in keyframes, background music, a progress bar per clip in the
  list during export.

## Verified vs not verified
- Tested: local files, YouTube download (incl. time ranges), transcription with the tiny and
  small models, chunk resume after cancel, model download from ModelScope, all API endpoints.
- **Never tested against real Twitch.** The work network blocks every Twitch domain, so the
  Twitch chat and clips code was only tested with simulated GQL responses. First thing to do on
  an unblocked network: run a job with a Twitch VOD, e.g. https://www.twitch.tv/videos/2957503924
  with range 0:00–0:20:00, and check that the fetch step reports chat messages and viewer clips.
  If GQL fails, `clipper/twitch.py` holds the persisted-query hash, the raw-query fallback and
  the client id.
- All pages have been clicked through headless; not yet by the user in a real browser.

## Environment notes
- WSL2 Ubuntu, Python 3.12, `.venv` in the project folder, ffmpeg 6.1 from apt.
  Install: `python3 -m venv .venv && .venv/bin/pip install -e .`; run: `.venv/bin/python -m clipper`.
- Work network: Twitch, huggingface.co and Ollama's model downloads (r2.cloudflarestorage.com) are
  blocked; Ollama models can be imported from a ModelScope GGUF with `ollama create` + a ChatML
  Modelfile (done for qwen2.5:3b on the work machine); YouTube, Kick, PyPI, GitHub and
  modelscope.cn work. At home, the default `model_source: huggingface` should work.
- CPU benchmark (14 threads), `small` int8: ~4.3× real time with beam 1, ~1.4× with beam 5.
- GitHub remote: https://github.com/admm123/clipper (public). The commit email is the user's
  personal Gmail; push as the `admm123` account.
- Not in git (recreate per machine): `.venv/`, `jobs/`, `exports/`, `models/`, `clipper.db`.

## Code conventions
- Each step in `clipper/steps/` reads earlier steps' files from `jobs/<id>/` (see `JobPaths` in
  `steps/base.py`) and writes its own, so any step can be rerun alone.
- Steps report via `ctx.progress(fraction, message)`. Raise `StepError` for user-facing failures
  and `StepNotReady` for unbuilt steps (the job pauses as "blocked"). Write JSON atomically with
  `ctx.write_json`.
- Optional signals (chat, clips, LLM) must never fail a job: add to `meta.warnings` and continue.
- All timestamps in JSON files are seconds into the original VOD (`meta.audio_offset` is
  non-zero when a time range was used).
- UI: vanilla JS in `clipper/web/static/`, FastAPI in `clipper/web/app.py`, bound to 127.0.0.1.
