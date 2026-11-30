# Session and Delivery Lifecycle

## Session data
Temporary per-session folders should hold source media, extracted audio, proxies, transcripts, previews, candidates and render intermediates. Preferences/settings may persist. Do not build a permanent video library.

## States
Session: active -> recovery_grace -> expired -> deleted; explicit end transitions directly to deleted.
Delivery: ready -> first_download_pending (10-minute initiation window) -> re_download_window (10 minutes from first download initiation) -> expired -> deleted.
Email delivery: pending -> accepted or failed. Accepted means provider accepted the request, not delivery to inbox. Delete after acceptance; failure retains file until normal expiry.

## Rules
- Browser exit starts 5-minute recovery grace period.
- Heartbeat and startup sweep detect abandoned sessions.
- Refresh warns about loss/recovery.
- Explicit End Session immediately deletes session assets.
- Render completion triggers a notification and starts delivery clock even if user is inactive.
- First download must be initiated within 10 minutes.
- After first download initiation, another 10 minutes allows re-downloads; repeated downloads do not reset clock.
- Delivery files must not be coupled to session deletion.
- Email attachment limits must be enforced; large files use download.
- All paths must be isolated, generated server-side and checked against traversal.
- Cleanup is idempotent and logged without leaking media or transcript content.
