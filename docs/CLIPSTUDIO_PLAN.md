# ClipStudio — Product, UI, Architecture & Deployment Plan

> Planning document for a personal, mobile-accessible cloud clipping/editing instance. This is a modified SupoClip fork; retain upstream attribution and license requirements.

## Goals and constraints

- Access the app from a phone anywhere; the processing host runs independently of the browser and user's Mac.
- Target $0/₹0 monthly incremental spend using Oracle Cloud Always Free and free-tier services. Free-tier capacity, quotas and uptime are not guaranteed.
- Optimise for throughput within a 2 OCPU / 12 GB RAM ARM VM: one heavy job at a time; minimise repeated decoding/transcription/rendering.
- No permanent video library. Sources, audio, proxies, transcripts, previews and renders are temporary. Preferences/settings may persist.
- Default to user-owned or permission-authorised media. YouTube/social-platform retrieval must comply with applicable platform terms and copyright.
- Never auto-render or auto-export candidates without explicit user approval.
- Individual-use licence boundaries apply to the upstream SupoClip software. This deployment must not be used for client, employer, agency, team or other business workflows unless written permission is obtained.

## Product experience: workflow

1. **Import** — paste a supported URL or upload a video. Show source type, duration, import status, and warnings. Uploads should resume where feasible.
2. **Configure discovery** — choose 5–10 candidates, preferred clip duration, discovery mode, language, and an optional natural-language brief.
3. **Analyse** — show staged progress: acquisition, audio extraction, transcription, analysis, candidate scoring.
4. **Review candidates** — swipe-friendly/cards and a list mode. Candidate details include transcript, start/end timestamps, rationale, scores, context confidence and preview.
5. **Select and refine** — adjust timestamps, remove candidates, preview, choose output ratio and framing.
6. **Edit** — choose a style or prompt an edit plan; inspect and modify a timeline.
7. **Render** — render only selected/approved clips; queue and track progress.
8. **Deliver** — download or optionally email if email delivery is configured and permitted. Expiry countdowns visible.
9. **Cleanup** — expire source/intermediate files and delivery files under the session policy.

## Clip discovery and Clip Intelligence

### Modes
- Best overall
- Strong opinions
- Funny moments
- Controversial
- Informative
- Emotional
- Custom prompt

### Candidate scoring (heuristic recommendation, not a prediction of virality)
- Hook strength
- Standalone value
- Interestingness
- Emotional intensity
- Context completeness
- Clip potential

Each candidate should display its score components, a short evidence-based explanation, transcript excerpts and source timestamps. Avoid fabricated quotes or claims. The scoring model should not imply guaranteed reach.

### Candidate review UI
- Candidate list/card: thumbnail, timestamp range, duration, title/hook draft, score and reason.
- Transcript excerpt with source timecode.
- Preview seek and play.
- Start/end handles or numeric time editing.
- Select/deselect; bulk select; filters: All / Selected / Strongest.
- Mobile: cards and sticky bottom action bar; desktop: grid/list and side-by-side transcript/player.

## AI Edit Engine (inspired by editing disciplines, implement our own)

A single edit planner generates a validated, structured timeline/edit plan. Deterministic render modules execute it. Avoid five concurrent model agents on the constrained VM.

### CUT
- Pause/filler/repetition detection, transcript-based trimming suggestions, retain meaning/context.
- Optional pacing preset; every proposed cut is visible and reversible.
- Do not automatically remove content without preview/approval.

### CAPTION / TYPE
- Word/phrase timing where available; fallback to sentence timing.
- Caption presets, fonts, sizes, placement, safe areas, colour and emphasis.
- Keyword highlight and restrained animation; avoid obscuring faces.
- Caption text editable.

### MOTION
- Template-based title cards, labels, callouts, charts, quote cards, SVG overlays.
- Graphics triggered by transcript/time ranges.
- Templates must be editable/disableable and use safe fonts/asset licensing.

### LOOK
- FFmpeg filter presets for contrast, saturation, temperature, shadows/highlights and sharpening.
- Preview before apply; one consistent preset per clip by default.

### SOUND
- Voice-first mixing, music ducking, optional SFX at planned beats, fade and gain controls.
- No external music assets by default; add a properly licensed library later.

### CAMERA
- Manual reframing first; optional face/speaker-aware tracking when CPU-budget and dependencies allow.
- Keyframed punch-ins, zoom-outs and shake restrained by preset.

### Style presets
- Layercut: layered text, plates, charts, depth; custom implementation.
- Spiral: translucent/rounded ribbon and cards; custom implementation.
- Eclipse: bold accent typography and kinetic captions; custom implementation.
- Aurora: restrained gold/neutral typography and quote emphasis.
- Explainer: cards, diagrams and callouts.
- Retro: poster collage and texture.
- Billboard: giant phrase typography.
- Wine: burgundy/wine palette and elegant cards.
- Vox Collage: topic/script-driven montage; phase 3, not initial clip pipeline.

Do not copy OrionEdits' code, artwork, assets or exact proprietary templates. Use its feature concepts as inspiration and create original implementations.

## Edit-plan data model (versioned)

Represent edits as a JSON document with:
- schema_version
- source_asset_id (temporary session ID)
- output_profile (ratio, resolution, fps, codec)
- segments (source in/out, timeline position, speed, enabled)
- captions (text, word/phrase timings, style, position, emphasis)
- overlays (type, asset/template, timing, position, animation)
- camera keyframes (time, crop/scale/position)
- colour settings
- audio tracks (source, trim, gain, ducking, fades)
- transitions
- render settings
- edit history/undo operations

Validate plans before rendering. Unknown operations must be rejected. AI outputs are proposals, not executable shell commands. Renderer consumes a whitelist of operations and assets.

## Output settings

- Ratios: 9:16, 1:1, 16:9, 4:3, 1.90:1, 1.43:1.
- Default 1080p; optional 4K with warning about CPU/RAM/time.
- Preserve source aspect ratio; crop/letterbox, never stretch.
- Editable framing.
- Optional watermark (text/logo, placement, scale, opacity).
- Platform presets should be settings presets, not hardcoded source-specific behaviour.

## Mobile-first UI

### Navigation
- Dashboard / New Clip
- Queue
- Session/Review
- Edit
- Settings

### Dashboard
- Large URL input
- Upload button
- recent active jobs (only session-safe metadata)
- queue state, not a permanent video history

### Import screen
- URL and upload tabs
- drag/drop desktop; file picker mobile
- duration/size constraints and processing estimate
- resumable upload progress where supported

### Processing screen
- stage and percentage where known; don't fake progress
- live status and logs summarized for user
- safe navigation; job is server-side and independent of browser

### Review screen
- portrait player, candidate card stack/list, transcript
- editable time ranges, score breakdown, selection
- approve selected clips action

### Editor screen
- preview
- simplified mobile timeline (tracks collapsed by default)
- editing controls drawer: Cut, Captions, Motion, Look, Sound, Camera
- style picker and custom prompt
- Undo/Redo and version snapshots

### Render and delivery
- render queue
- individual job progress
- ready state and expiry countdown
- download action and optional email delivery
- deletion confirmation/expiry state

### Settings
- output defaults
- preferred caption style
- watermark defaults
- session/recovery policy
- notification/email configuration
- privacy and attribution/about

## Backend architecture

### Cloud host
- Oracle Cloud Always Free VM.Standard.A1.Flex (target: 2 OCPU, 12 GB RAM, ARM64; availability not guaranteed).
- Ubuntu 24.04.
- Docker Compose.
- Reverse proxy (Caddy or Nginx) with TLS.
- One heavy processing worker at a time; queue jobs.
- Keep Postgres and Redis internal-only; expose no database/queue ports publicly.

### Containers
- Frontend: Next.js
- API: FastAPI
- Worker: ARQ worker; separate from API
- PostgreSQL: job/session state and configuration metadata
- Redis: queue, coordination, transient state
- Reverse proxy: TLS and routing

### Storage
- VM disk: processing workspace and temp directories.
- R2: optional object storage for upload/download handoff and temporary assets. Configure lifecycle rules as a safety net; application cleanup remains authoritative.
- No permanent media library.
- Prefer local disk for active FFmpeg work to reduce latency and avoid remote reads during render.
- Avoid synchronising large files to database or Redis.

### Queue and concurrency
- One heavy job at a time on 2 OCPU.
- Job states: created, importing, queued, extracting, transcribing, analysing, awaiting_approval, editing, rendering, ready, delivering, expired, failed, cancelled.
- Idempotent stages, bounded retries, job leases, worker heartbeat, restart recovery.
- Never retry expensive stages blindly; retain stage artifacts only until session expiry.

### Processing optimisation
1. If valid captions/transcript are available, evaluate whether they can be used; otherwise extract audio.
2. Avoid decoding full-resolution source for discovery.
3. Transcribe once and reuse transcript for all candidates and edit planning.
4. Analyse overlapping transcript windows, not repeated whole-video passes.
5. Generate lightweight previews only for approved candidates.
6. Render only selected clips.
7. Use FFmpeg stream-copy for compatible trim-only cases; re-encode when overlays, captions, crop or effects require it.
8. Use 1080p default; reserve 4K for user opt-in.
9. Limit thread counts and memory; one worker.
10. Measure real throughput and adapt model choice.

## AI / model policy for zero-budget

- The pipeline must not require paid API keys for the baseline.
- Prefer local/open model options and lightweight transcript-based scoring, but benchmark ARM CPU performance.
- Model selection is an experiment: document memory, throughput and quality before locking it.
- No cloud API fallback unless explicitly enabled and disclosed.
- Avoid claiming that the free deployment guarantees GPU speed or unlimited availability.
- The first MVP may rely on transcript/caption availability for the fastest path. Full transcription without existing captions is likely the bottleneck.

## Temporary-session policy (locked)

- No permanent source/media library.
- Persist user preferences only.
- Refresh: browser warning; if confirmed, end session and clean.
- Tab/browser close: attempt coordinated session end and cleanup.
- Browser crash: heartbeat expiry; cleanup after short grace interval.
- Browser exit: retain session for exactly 5-minute recovery window, then delete if no reconnection.
- Explicit End Session: immediate cleanup.
- Restart/crash: startup sweeper deletes expired/abandoned sessions.
- Delivery state is separate from active session so completed clips can remain available until delivery expiry.

### Delivery policy (locked)
- On render success, start 10-minute first-download window.
- First download must be initiated within 10 minutes or the file is deleted.
- After first download initiation is confirmed, start a further 10-minute re-download window.
- Repeated downloads during the second window do not reset it.
- Optional email notification/delivery. First-download timer begins at render completion even if user is away.
- Email attachment only under provider limits. Larger clips remain local-download only.
- Delete after provider accepts email handoff; acceptance is not proof of inbox delivery.
- If email send fails, retain clip until normal expiry for retry.

## Import adapters

- YouTube: use a supported acquisition method and/or transcript/caption path. Do not bypass access controls; follow platform terms.
- Direct URL: validate type, length, size, redirect limits, content headers and file signature; prevent SSRF and access to private/internal IP ranges.
- Upload: temporary signed/resumable upload, strict size and duration limits.
- Streamin remote: experimental adapter only. Treat it as unverified until a manual test proves a stable, permitted, retrievable result. No dependency on undocumented endpoints or circumvention.
- Future: adapter framework for other platforms, without hardcoding provider behaviour.

## Security and reliability

- Private app access; no public registration initially.
- Strong random secrets; no secrets in repository.
- SSH restricted to operator's IP if feasible; key-only.
- HTTPS.
- Rate limits and upload validation.
- SSRF protection for URL import.
- Authenticated job and download endpoints.
- Signed/short-lived download URLs.
- Do not expose Postgres, Redis or worker endpoints.
- Container resource limits.
- Logs omit secrets, source URLs when unnecessary, user identifiers and media content.
- Cleanup sweeper, disk-space monitor and alert threshold.
- Backups only for configuration/metadata if needed; no permanent media backups.

## Deployment setup — step-by-step

### 0. Verify licence/use scope
The upstream SupoClip licence allows personal creator use under its specific conditions, including self-hosting for own channels. Client/employer/agency/team/business use is not covered by that permission. Verify intended usage before operating this instance for business work.

### 1. Create Oracle VM
- Ubuntu 24.04
- VM.Standard.A1.Flex
- 2 OCPU, 12 GB RAM
- Always Free badge confirmed
- Boot disk target 100 GB (check quota and price)
- Public IP
- SSH key stored securely
- Public VCN/subnet with Internet Gateway
- Security rules initially SSH only; HTTPS later through reverse proxy

### 2. Secure network
- Confirm route table to Internet Gateway.
- Confirm public subnet and public IP.
- Add ingress TCP 22 restricted to operator IP where possible.
- Add 80/443 for reverse proxy when ready.
- Do not open 8000, 3000, 5432, 6379 publicly.
- OS firewall and OCI security lists/network security groups both checked.

### 3. Bootstrap Ubuntu
- SSH in.
- Update packages.
- Install Docker Engine and Compose plugin.
- Create app directory and non-root deployment user.
- Configure firewall and fail2ban if appropriate.
- Confirm architecture ARM64.

### 4. Deploy the baseline fork
- Copy the fork and retain required license/attribution.
- Inspect compose files and ARM compatibility.
- Configure environment variables; never commit real .env.
- Start DB, Redis, API, worker, frontend.
- Verify health endpoints and logs.

### 5. Reverse proxy and HTTPS
- Choose domain/subdomain and DNS.
- Reverse proxy to frontend/API as configured.
- Obtain and renew TLS.
- Test phone access over mobile data.
- Restrict app to personal account initially.

### 6. Storage and cleanup
- Configure temporary directory on VM disk.
- Optional R2 bucket for handoff only.
- Add expiry/lifecycle and app cleanup sweeper.
- Test cleanup of sources, audio, transcript, previews, render, delivery file.
- Verify no permanent media DB entries or backups.

### 7. Baseline test
- Test one short video with captions.
- Test one long video with captions.
- Test one upload without captions.
- Measure time for import, transcription, discovery, preview and render separately.
- Check CPU/RAM/disk and logs.
- Confirm queue limits and recovery after restart.

### 8. Mobile test
- Import from phone.
- Disconnect browser while processing.
- Reconnect.
- Approve candidates.
- Edit, render, download.
- Test first-download and re-download expiry.
- Test session cleanup.

## Implementation phases

### Phase A — Cloud baseline
- Provision VM and deploy fork.
- Establish private remote access.
- Validate source acquisition, transcription, candidate discovery and rendering.
- Measure bottlenecks.

### Phase B — ClipStudio session layer
- Temporary session lifecycle and sweeper.
- Mobile review experience.
- Session recovery.
- Delivery timer and email option.
- Privacy-safe status/progress.

### Phase C — Clip Intelligence
- Scoring framework and rationale.
- Discovery modes and custom prompts.
- Candidate cards, transcript evidence, score details.
- User feedback (select/reject) stored only as short-lived session context.

### Phase D — Edit Engine
- Versioned timeline plan.
- Cut/caption/motion/look/sound/camera modules.
- Style presets.
- Preview and validation.
- Undo/redo.

### Phase E — Advanced
- Creator style analysis from authorised/public references.
- Sports-aware event/reaction detection.
- Speaker-aware reframing.
- B-roll and asset sourcing.
- Better audio denoise.
- More robust mobile timeline.
- Export presets and metadata.
- Optional automation: watch-folder/import queue or notifications.

## Acceptance criteria for the first remote test

- App is accessible from phone without the Mac running.
- Job continues if browser closes.
- One video source is processed successfully.
- Candidates are transcript-grounded and editable.
- No candidate is rendered without approval.
- One selected clip renders and downloads.
- Session expiry and delivery timers are verified.
- No paid service/API required for the baseline.
- Actual performance figures are recorded.
- Disk cleanup works.
