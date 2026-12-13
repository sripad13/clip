# ClipStudio

A private, mobile-first clip editor. You upload a video, pick a range, add
timed captions and a title, then render an MP4 with FFmpeg and download it.
It is a lean service that sits beside the upstream SupoClip code in this fork
and runs as one container on a 2 OCPU / 12 GB ARM64 VM. It needs no paid APIs.

Based on SupoClip. [Original repository](https://github.com/FujiwaraChoki/supoclip) · [Official website](https://www.supoclip.com/)
See [NOTICE.md](NOTICE.md) and the root `LICENSE`.

## What works

**Import**
- Chunked, resumable upload (16 MB requests, safe behind proxies with body
  limits such as Cloudflare's 100 MB), validated with ffprobe: a video
  stream is required and the duration limit applies.
- Direct-link import (`.mp4`, `.mov`, `.webm`) with SSRF defences: only
  public addresses, the connection pinned to the checked IP, every redirect
  checked again, ports 80/443 only, size and type limits. Video platform
  pages are not supported.

**Find clips (Clip Intelligence)**
- Transcript fallback chain, all free: an uploaded SRT/VTT, then subtitles
  embedded in the video, then local Whisper (faster-whisper, CPU int8). The
  transcript is made once per session and reused.
- Deterministic candidate discovery, 1–10 clips of a chosen length. Modes:
  best, opinions, funny, controversial, informative, emotional, custom
  brief. Each candidate gets a six-factor score breakdown (hook, standalone
  value, interestingness, emotion, context completeness, clip potential),
  reasons that quote the transcript, and context warnings ("Starts with
  'But'", "Ends mid-sentence"). Nothing is invented; scores rank
  suggestions, they don't predict views.
- Mobile review: preview each range, adjust start and end, filter (All,
  Selected, Strongest). Clips are only made after explicit approval.

**Edit (Studio)**
- One versioned edit plan per approved clip, with video, caption, motion,
  audio and camera tracks plus colour settings. It changes only through 16
  whitelisted operations, with undo and redo.
- CUT: trim, plus "tighten", which suggests long pauses and filler words
  from the transcript and applies them as one undoable change (captions
  move with the cuts).
- CAPTION: auto-captions from the transcript, manual captions, 3 styles,
  position and size, export as SRT, VTT or plain text.
- MOTION: timed title cards. LOOK: presets (warm, cool, punchy, muted, mono)
  and exposure, contrast, saturation, temperature and sharpen sliders.
  SOUND: gain, mute, fades and loudness normalisation (−16 LUFS).
  CAMERA/OUTPUT: 9:16, 4:5, 1:1, 4:3, 16:9, 1.91:1, 1.43:1 or source,
  480/720/1080p, crop or letterbox (never stretch), horizontal framing and
  zoom, text watermark.
- Deterministic FFmpeg render (argv only; user text goes only into an ASS
  file).

**Tools**: target-size compression (two-pass, size checked after encoding),
audio extract (M4A/MP3), frame grab, convert to MP4, remove audio.

**Platform**
- One job queue for import, analysis, renders and tools, running one job at
  a time. Progress, cancel, and a browser notification when a job finishes.
- Temporary lifecycle. A session is deleted on End Session or after 5
  idle minutes; running jobs keep it alive. Exports live apart from
  sessions: the first download must start within 10 minutes, then
  re-downloads are allowed for 10 more minutes (the window never resets).
- Preferences are the only stored data (default ratio, resolution, caption
  style, watermark, discovery defaults, language), with backup and restore.
- Single-owner sign-in, no registration, login rate limit, strict CSP,
  `/healthz` and `/readyz`.

## Run locally (no Docker)

```bash
cd clipstudio
pip install -r requirements-dev.txt          # needs ffmpeg + ffprobe on PATH
CLIPSTUDIO_PASSWORD='choose-a-long-password' \
CLIPSTUDIO_SECRET_KEY="$(openssl rand -hex 32)" \
CLIPSTUDIO_DATA_DIR=./data/tmp CLIPSTUDIO_SETTINGS_DIR=./data/settings \
CLIPSTUDIO_COOKIE_SECURE=false \
uvicorn app.main:app --port 8080
python -m pytest -q
```

## Run with Docker Compose

```bash
cp clipstudio/.env.example clipstudio/.env   # set CLIPSTUDIO_PASSWORD and CLIPSTUDIO_SECRET_KEY
docker compose -f clipstudio/docker-compose.yml up -d --build
curl -fsS http://127.0.0.1:8080/readyz
```

The Compose file includes Caddy, which serves `CLIPSTUDIO_DOMAIN` over HTTPS
with an automatic certificate. Step-by-step VM setup: [DEPLOY.md](DEPLOY.md).

## Edit-plan operations

`set_clip_range`, `add_clip`, `remove_clip`, `set_clips`, `add_caption`,
`update_caption`, `remove_caption`, `set_caption_style`, `replace_captions`,
`add_title`, `remove_motion`, `set_audio`, `set_camera`, `set_output`,
`set_look`, `set_watermark`.

Send them to `POST /api/sessions/{sid}/plans/{pid}/ops` as
`{"base_version": n, "ops": [...]}`. Unknown operations or fields are
rejected, and so is any result that fails plan validation. A future AI
planner has to emit these same operations; it can never send commands.

## Known limits

- Whisper has not been run end to end in development: the build sandbox
  cannot download models. The subtitle paths and the analysis pipeline are
  tested; the Whisper call is tested with a stand-in. The first real run on
  the VM downloads the model (base is about 150 MB) into the `models` volume.
- Subtitle-based transcripts have estimated word timing (spread across each
  cue), so auto-captions and cut suggestions are less precise than with
  Whisper.
- Candidate discovery is heuristic (no language model). It is grounded and
  deterministic, but it doesn't understand humour or argument the way a
  model would. A local model can be added later behind the same output.
- Jobs are held in memory, so a restart drops queued jobs. Sessions and
  exports on disk are swept normally.
- The camera track stores keyframes, but only the first one is rendered
  (static framing). Email delivery is not built.
- The preview plays the original upload. Codecs the browser can't decode
  (for example HEVC outside Safari) won't preview, but they still render.
