# ClipStudio

A private, mobile-first clip editor. You upload a video, pick a range, add
timed captions and a title, then render an MP4 with FFmpeg and download it.
It is a lean service that sits beside the upstream SupoClip code in this fork
and runs as one container on a 2 OCPU / 12 GB ARM64 VM. It needs no paid APIs.

Based on SupoClip. [Original repository](https://github.com/FujiwaraChoki/supoclip) · [Official website](https://www.supoclip.com/)
See [NOTICE.md](NOTICE.md) and the root `LICENSE`.

## What works (milestone 1)

- Single-owner sign-in from environment secrets; no registration route.
  Failed logins are rate limited. Cookies are HttpOnly and SameSite=Strict.
- Chunked, resumable upload (16 MB requests, safe behind proxies with body
  limits such as Cloudflare's 100 MB) and ffprobe validation: a video
  stream must be present and the source must be within the duration limit.
- Edit plan with video, caption, motion (title), audio and camera tracks.
  It changes only through whitelisted operations, with undo/redo over
  stored versions.
- Deterministic FFmpeg render: per-clip input seeking, concatenation,
  crop or letterbox (never stretch) to 9:16, 1:1, 4:5, 16:9 or the source
  ratio at 480/720/1080p, captions and titles through an ASS file, plus
  gain, mute and fades. Only one render runs at a time.
- Temporary lifecycle. A session is deleted on End Session, or once its
  heartbeat has been silent for 5 minutes (a running render keeps it). An
  export lives apart from its session: the first download must start within
  10 minutes, then re-downloads are allowed for 10 more minutes and that
  window never resets. Sweeps run at startup and every 30 s.
- `/healthz` (liveness) and `/readyz` (ffmpeg, writable data dir, free disk).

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

`set_clip_range`, `add_clip`, `remove_clip`, `add_caption`, `update_caption`,
`remove_caption`, `set_caption_style`, `add_title`, `remove_motion`,
`set_audio`, `set_camera`, `set_output`.

Send them to `POST /api/sessions/{id}/plan/ops` as
`{"base_version": n, "ops": [...]}`. Unknown operations or fields are
rejected, and so is any result that fails plan validation. A future AI
planner has to emit these same operations; it can never send commands.

## Known limits

- Render jobs are held in memory, so a restart drops queued jobs. Sessions
  and exports on disk are swept normally.
- The camera track stores keyframes, but only the first keyframe is
  rendered (static framing).
- The preview plays the original upload. Codecs the browser can't decode
  (for example HEVC outside Safari) won't preview, but they still render.
- Not built yet: URL import, transcription, candidate discovery, email
  delivery and a settings UI.
