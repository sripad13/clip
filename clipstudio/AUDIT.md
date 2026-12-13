# ClipStudio repository audit (milestone 1)

This audit covers the fork as checked out on top of upstream SupoClip `main`
(merge of upstream PR 569), plus the `clipstudio-prep` and
`clipstudio-planning` doc branches. Findings come from reading the code and
config, not the docs, unless a point says otherwise.

## Licence and attribution

- The root `LICENSE` is the SupoClip Noncommercial Source License v1.1
  (Shiori LLC). Noncommercial use and single-person Individual Creator
  monetisation on their own channels are allowed. Company, agency, client,
  team or hosted-service use needs written permission (s.3.3, s.4, s.5).
- s.6 requires the exact attribution with both URLs. It must appear in the
  README of a shared fork, in an About/Credits screen of any deployed GUI,
  and in the notices of any distributed image. ClipStudio does this:
  `clipstudio/README.md`, `clipstudio/NOTICE.md`, the About dialog, and the
  image copies `LICENSE` and `NOTICE.md`.
- The fork is public on GitHub. Nothing private may go into commits
  (see the root `CLAUDE.md`).
- OrionEdits: none of its code or assets are used. Only the concept of an
  AI-directed structured timeline is borrowed.

## Upstream stack vs. the target VM

| Area | Finding | Impact on 2 OCPU / 12 GB ARM64 |
|---|---|---|
| Services | 7 by default: frontend (Next.js), backend, worker, ai-worker, mcp, Postgres, Redis; 3 more by profile | Heavy for this VM; Next.js build alone is slow on 2 OCPU |
| Arch | `platform: ${BACKEND_PLATFORM:-linux/amd64}` on every backend image; default build uses the `cuda` torch extra | Must be set to `linux/arm64` and `BACKEND_CPU_ONLY=true`, otherwise QEMU emulation |
| Backend image | ffmpeg, tesseract, Noto CJK and emoji fonts, deno + npm cache, torch 2.13, openai-whisper, opencv | Multi-GB image; torch CPU on aarch64 exists but has not been benchmarked here |
| Transcription | Default `TRANSCRIPTION_PROVIDER=assemblyai` (paid); Soniox (paid) or local Whisper (`WHISPER_MODEL_SIZE=medium`) optional | Local Whisper medium needs roughly 5 GB RAM and is slow on ARM CPU (needs benchmarking) |
| LLM | Default `LLM=openrouter:anthropic/claude-sonnet-5.5`; studio AI edits require `ANTHROPIC_API_KEY` | Paid by default; Ollama possible but too heavy for this VM |
| Other paid/optional | Apify, Pexels, Stripe, RevenueCat, SES, PostHog, Axiom, social OAuth | All optional, but wired through the code and env |
| Storage | Named volumes `uploads` and `clips` plus `generated_clips` rows | Behaves as a permanent media library, against the ClipStudio spec |
| Auth | Better Auth email/password; `DISABLE_SIGN_UP=false` by default | Public registration is on unless changed |
| Ports | backend `127.0.0.1:8000`, redis `127.0.0.1:6379`, frontend `127.0.0.1:3001` | Loopback only, which is fine behind a proxy |
| Limits | No `cpus` or `mem_limit` on any service | A long render or transcription can starve the VM |
| URL fetch | SSRF guard exists for feedback webhooks (`feedback/url_safety.py`). Source download goes through yt-dlp and stream helpers; not audited in depth this sprint | Treat URL import as unsafe until reviewed |
| Tests | Backend pytest needs Postgres, Redis and `uv sync` (torch); frontend uses vitest | **Not run in this sprint** |

## Decision for milestone 1

Build ClipStudio as its own small service in `clipstudio/`: one Python
process with FFmpeg, a static UI, no database and no Redis. It reuses none
of SupoClip's runtime yet, and the upstream code is left untouched.
Reasons: it runs natively on ARM64, needs no paid APIs, fits easily in the
VM, and its lifecycle matches the spec, which says media is temporary.
Later phases can bring in upstream pieces one at a time behind the same
edit-plan contract, such as local transcription and candidate scoring.

## ClipStudio security posture (as built)

- Single owner. Password and secret come from the environment, and start-up
  fails if they are weak. There is no registration route.
- Cookie: HMAC-signed with an expiry, HttpOnly, SameSite=Strict, Secure by
  default. State-changing API calls need a custom header, which forces a
  CORS preflight.
- Server-generated ids only (32 hex for sessions, a 32-char token for
  exports). Paths are re-resolved and must sit directly under their root.
- The upload body is streamed with a hard size cap and checked by ffprobe.
  Free disk space is checked before upload and before render.
- No shell anywhere. FFmpeg gets an argv list, and user text goes only into
  the ASS file, with override braces neutralised.
- CSP `default-src 'self'` (no inline scripts), `frame-ancestors 'none'`,
  `nosniff`, `no-referrer`, and `Cache-Control: no-store` on the API.
- Container: non-root, read-only root fs, all caps dropped,
  no-new-privileges, 2 CPU / 4 GB / 256 pids, loopback-only port.
- URL import resolves the host itself and connects only to a checked public
  IP (no loopback, private, link-local, metadata, CGNAT or reserved
  ranges). Every redirect is checked again; ports 80/443 only; size and type
  caps.
- Uploads are chunked and resumable with server-checked offsets.
- Not yet: signed download URLs separate from the cookie, and persisting
  the job queue across restarts.
