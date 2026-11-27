# ClipStudio UI Specification

Mobile-first web application for remote clipping and editing. Optimise for phone usage, with desktop layouts enhanced rather than required.

## Visual system
- Light-first, minimal, dark preview canvas.
- Neutral surfaces, restrained accent colour, no glossy/glow effects.
- Typography: modern sans-serif; high hierarchy, large touch targets.
- Use clear progress states, text labels, and iconography; avoid emoji UI.
- Primary action always clear; secondary actions in overflow/drawer.
- Touch target minimum 44px; safe-area aware sticky controls.
- Responsive layout; portrait media preview should not force page overflow.

## Screen 1: Dashboard
Top:
- ClipStudio wordmark/title
- User/security indicator
- New Clip CTA

Main:
- Source URL field with paste action
- Upload video action
- Configuration shortcut (clip count, length, discovery mode)
- Active jobs section: state, stage, progress, cancel
- Empty state: short explainer and primary import CTA

No permanent video library or recent media history. Active/unfinished session information is temporary.

## Screen 2: Import / Setup
- URL tab / Upload tab
- Paste URL, source validation
- File picker and upload progress
- Source duration, resolution, size where available
- Clip count selector (5–10 default, configurable)
- Duration range
- Mode chips: Best overall, Strong opinions, Funny moments, Controversial, Informative, Emotional
- Custom prompt textarea
- Optional language and transcription preference
- Start analysis

Mobile layout: controls stacked; sticky Start analysis button.

## Screen 3: Processing
Stepper:
1. Import
2. Audio extraction
3. Transcription
4. Clip Intelligence
5. Candidate review

- Show current stage, elapsed time and progress only when measurable.
- Worker runs server-side, so user can navigate away.
- Cancel job and explicit End Session controls.
- Failure state includes retry stage where possible.

## Screen 4: Candidate Review
Header:
- Source label/duration (avoid exposing unnecessary source URL)
- Candidate count
- Filters: All / Selected / Strongest

Card:
- Thumbnail/frame preview
- Start–end and duration
- Candidate title/hook
- Score (overall plus dimensions drawer)
- Rationale
- Transcript excerpt
- Preview
- Select toggle
- Edit timestamp button

Detail drawer:
- Start/end time fields
- Transcript text with source timestamps
- Score dimensions: hook, standalone value, interestingness, emotional intensity, context completeness, clip potential
- Why it was suggested
- Preview controls

Sticky bottom bar:
- Selected count
- Edit selection
- Create edit plans

## Screen 5: Clip editor
Main area:
- Video preview with ratio canvas
- Play/pause and seek
- Current edit version
- Undo/redo

Timeline:
- Video segment lane
- Caption lane
- Overlay/motion lane
- Audio lane
- Camera lane (collapsed by default)
- Zoom/scroll
- Snap and safe-area guides
- Mobile timeline simplified: horizontal timeline with track drawers

Tool drawer:
- CUT: proposed removals and timeline trims
- CAPTION: preset, font, position, highlight, animation
- MOTION: add template, title, callout, chart, overlay
- LOOK: preset and adjustment sliders
- SOUND: volume, ducking, fade, SFX/music
- CAMERA: crop, keyframes, punch-ins

Style picker:
- Layercut
- Spiral
- Eclipse
- Aurora
- Explainer
- Retro
- Billboard
- Wine
- Custom prompt

Style card includes a small sample preview and description. Style apply should create an undoable edit-plan version, not overwrite the prior version.

## Screen 6: Render
- Selected clips list
- Output ratio and resolution
- Framing/crop
- Caption and watermark settings
- Render queue
- Status and progress
- Cancel/retry
- Estimated time only after measured performance data is available

Render action requires explicit approval.

## Screen 7: Delivery
- Ready clip preview
- Download button
- First-download countdown
- After first download, re-download countdown
- Optional email action if configured
- Expiry state and deletion explanation
- No indefinite stored export

## Screen 8: Settings
- Output defaults
- Caption default style
- Watermark default
- Discovery defaults
- Session recovery and cleanup explanation
- Notifications
- About/Credits with required SupoClip attribution and links
- Sign out

## UI accessibility
- Keyboard navigation
- Labels for controls
- Caption controls and text editable without video preview
- Colour contrast
- Reduce-motion option
- Clear error and empty states
- Never use colour alone to communicate state

## Design and interaction QA
- Test widths: 360px, 390px, 430px, tablet and desktop.
- Portrait preview must not overflow.
- Sticky action bars must respect device safe areas.
- Review card scrolling should not conflict with page scrolling.
- Timeline must remain usable at narrow width.
- Test upload and download on mobile networks.
