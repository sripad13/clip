# ClipStudio Implementation Phases

## Phase 0 — Repository audit (Claude Code, no edits)
Inventory code, dependency/provider requirements, licence, Docker Compose, ARM compatibility, storage/session behavior, frontend routes, API, worker, Redis, DB, tests, security and paid API dependencies. Report blockers and proposed changes.

## Phase 1 — Deployable foundation
- ARM64 builds and pinned/compatible dependencies.
- Docker Compose baseline, resource limits and health checks.
- Private DB/Redis network, persistent settings volume, temporary session volume.
- Configuration validation and safe secret handling.
- Minimal authenticated app shell; mobile responsive.

## Phase 2 — Session lifecycle
- Session IDs, heartbeat, recovery grace period, explicit end, cleanup.
- Startup sweep and scheduled expiry sweep.
- Temporary export delivery state and 10-minute windows.
- Disk-pressure guardrails, cancellation and error handling.

## Phase 3 — Clip pipeline
- Upload and safe URL intake.
- Source metadata, audio extraction, transcription fallback chain.
- Candidate generation from transcript, structured score, timestamps and context warnings.
- Candidate review/preview and explicit render approval.
- Basic crop, trim, captions, render, download.

## Phase 4 — Studio
Structured editable timeline and versioning; CUT/CAPTION/CAMERA/LOOK/SOUND/MOTION in incremental order. Prompt-to-edit plan is schema-validated and whitelist-only.

## Phase 5 — Tools
Reusable FFmpeg pipelines: trim, crop, resize, compress, target-size compress, format conversion, audio extraction/mute/gain, frame extraction, subtitle extract/edit/export/burn.

## Phase 6 — Hardening
SSRF/upload/download security review, session cleanup tests, crash/restart tests, ARM resource benchmarks, render queue and cancellation tests, mobile usability, disk exhaustion behavior.

## Phase 7 — Later, non-blocking
Advanced motion templates, style analysis, speaker/face tracking, automatic B-roll, dubbing and sports intelligence.

## Work rules
- Make small, reversible commits.
- Do not silently remove upstream features; document and test changes.
- Never commit credentials or sample secrets.
- Retain upstream attribution and licence notices.
- Tests and lint/build must run before completion.
- Prioritize deployability and MVP acceptance over scope creep.
