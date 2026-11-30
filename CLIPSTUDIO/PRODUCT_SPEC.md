# ClipStudio Product Specification

ClipStudio is a private, personal, cloud-hosted video clipping and editing workspace. It must run on an Oracle Cloud ARM VM and be usable from mobile browsers without the owner's Mac being online.

## Operating constraints
- Target free infrastructure; avoid paid APIs and mandatory subscriptions.
- ARM64 Linux compatibility is required.
- Resource target: 2 ARM OCPUs, 12 GB RAM; treat this as a tight environment. One heavy job at a time.
- Source duration limit: 2 hours; validate before processing.
- Mobile-first review and editing.
- Temporary media only. Persistent storage is limited to settings/preferences.
- Preserve upstream attribution and licence text; audit the actual licence before changing dependencies or distributing.

## Product areas
1. Clip: URL/upload intake, transcript, AI-assisted candidate discovery, candidate review and explicit approval.
2. Studio: CUT, CAPTION, MOTION, LOOK, SOUND, CAMERA disciplines; structured editable timeline and prompt-to-edit-plan.
3. Tools: trim, crop, resize, compress/target-size compress, convert, audio extract/mute/gain, frame extraction, subtitle extraction/edit/export/burn.
4. Intelligence: grounded clip scoring, context/repetition checks, hook and trim suggestions, transcript-linked explanations.

## Clip discovery
- Default 5–10 candidates.
- Modes: Best overall, Strong opinions, Funny, Controversial, Informative, Emotional, Custom.
- Candidate records include timestamps, duration, transcript, hook/title, explanation, score and score breakdown, context warning, preview.
- Score factors: hook strength, standalone value, interestingness, emotional intensity, context completeness and clip potential.
- Ground every claim in source transcript/timecodes. No invented quotations or context. Scores are guidance, not predictions.
- User approval is mandatory before rendering.

## Studio
- CUT: silence/pause, filler, repetition, retakes and dead-air suggestions; review, preview, undo.
- CAPTION: editable phrase/word timing, styles, typography, highlights, placement, safe zones and animation; export SRT/VTT/plain transcript.
- MOTION: editable title, quote, label, number, chart, callout and sequence overlays; original templates.
- LOOK: FFmpeg-based presets and editable exposure/contrast/saturation/temperature/shadows/highlights/sharpening.
- SOUND: gain, fades, normalisation, music, ducking and effects.
- CAMERA: crop/framing, position, zoom and keyframes; advanced tracking later.
- Prompt edits must become validated structured plans, never arbitrary shell commands.
- Style recipes (Layercut, Spiral, Eclipse, Aurora, Explainer, Retro, Billboard, Wine) are configurations, not separate models or copied proprietary assets.
- Start with a simplified mobile timeline, not a desktop NLE.

## Export
Ratios: 9:16, 1:1, 16:9, 4:3, 4:5, 1.90:1, 1.43:1, custom.
480p/720p/1080p; 1080p default. 4K optional and discouraged on this VM. MP4/H.264/AAC, bitrate/frame-rate controls, crop or letterbox (never stretch), watermark, captions and audio settings.

## Tools
Standalone FFmpeg-backed utilities should be reusable and not require AI APIs. Target-size compression must estimate and verify output size; use two-pass when useful.

## Temporary lifecycle (strict)
- Persist preferences/settings only.
- Session assets (sources, audio, proxies, transcripts, previews, candidate metadata and render intermediates) are temporary.
- Refresh: warn before destructive action; recover session if supported.
- Explicit End Session: delete immediately.
- Browser exit: 5-minute recovery grace period.
- Crash: heartbeat-based detection; restart sweeps abandoned sessions.
- Export delivery is independent of active session.
- Render complete: first-download initiation window is 10 minutes. After first download initiation, another 10-minute window allows multiple downloads; timer does not reset.
- Notify render completion even if user is inactive.
- Email: only delete local file after provider accepts send request; acceptance is not proof of delivery. Failed send retains file until expiry. Enforce attachment size limits and fallback to download.
- Storage sweeper, disk monitoring and restart recovery are mandatory.

## Reliability and security
- Private app; no public registration.
- Authentication, secure secrets, rate limiting, upload validation and expiring/signed downloads.
- SSRF defenses for source URLs: block loopback/private/link-local/cloud metadata, DNS rebinding and redirect bypasses; revalidate every redirect.
- DB and Redis private to Docker network.
- AI output must validate against schemas and whitelisted operations.
- Deterministic FFmpeg rendering should still work when AI unavailable.
- Prefer source captions where legally/technically available; benchmark local Whisper and low-memory alternatives before choosing defaults.
- Reuse transcripts and previews; limit concurrency; implement cancellation and progress.
- Never claim Oracle Always Free capacity/availability or throughput is guaranteed.

## MVP acceptance
Upload or safe source URL -> source validation -> transcript -> grounded candidates -> mobile review -> explicit selection -> basic edit/captions -> render -> download -> delivery expiry -> session cleanup. Include health checks and backup/restore of settings only.
