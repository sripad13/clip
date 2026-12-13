"""Per-session project data: plans, transcript, candidates, and the
deterministic helpers built on them (auto-captions, cut suggestions,
subtitle export, the analysis job).

Session directory additions:

    transcript.json             reused for every candidate and plan
    candidates.json             last discovery run with its options
    subtitles.txt               optional SRT/VTT the owner uploaded
    plans/<pid>/history.json    one edit plan (with versions) per clip
    plans/<pid>/meta.json       label and the candidate it came from
"""

from __future__ import annotations

import json
import os
import re
import secrets
import threading
import time
from pathlib import Path
from typing import Any, Optional

from .discovery import DiscoveryOptions, discover
from .editplan import (
    MAX_CAPTIONS, MAX_CLIPS, MIN_CLIP_SECONDS, CaptionItem, ClipRange, EditPlan, PlanError, PlanHistory,
    ReplaceCaptions, SetClips, SourceInfo, VideoClip, initial_plan,
)
from .jobs import Job, JobFailed
from .transcript import (
    Transcript, TranscriptError, Word, embedded_subtitles, extract_audio, from_subtitle_text, transcribe_whisper,
)

PLAN_ID = re.compile(r"^p[0-9]{1,4}$")
FILLER_WORDS = {"um", "uh", "erm", "er", "ah", "hmm", "uhm", "mm"}
_lock = threading.RLock()


def _write(path: Path, data: str) -> None:
    tmp = path.with_name(path.name + f".{secrets.token_hex(3)}.tmp")
    tmp.write_text(data, encoding="utf-8")
    os.replace(tmp, path)


# --------------------------------------------------------------------------- plans

def plans_dir(sp: Path) -> Path:
    d = sp / "plans"
    d.mkdir(exist_ok=True)
    return d


def plan_dir(sp: Path, pid: str) -> Path:
    if not PLAN_ID.fullmatch(pid or ""):
        raise PlanError("clip not found")
    d = plans_dir(sp) / pid
    if not (d / "history.json").is_file():
        raise PlanError("clip not found")
    return d


def list_plans(sp: Path) -> list[dict[str, Any]]:
    out = []
    for d in sorted(plans_dir(sp).iterdir(), key=lambda p: int(p.name[1:]) if PLAN_ID.fullmatch(p.name) else 0):
        if not (PLAN_ID.fullmatch(d.name) and (d / "history.json").is_file()):
            continue
        meta = json.loads((d / "meta.json").read_text(encoding="utf-8")) if (d / "meta.json").is_file() else {}
        h = load_history(sp, d.name)
        out.append({"id": d.name, "label": meta.get("label", d.name), "candidate_id": meta.get("candidate_id"),
                    "version": h.current.version, "edit_duration": round(h.current.plan.edit_duration(), 2)})
    return out


def create_plan(sp: Path, plan: EditPlan, label: str, candidate_id: Optional[str] = None) -> str:
    with _lock:
        existing = [int(d.name[1:]) for d in plans_dir(sp).iterdir() if PLAN_ID.fullmatch(d.name)]
        pid = f"p{max(existing, default=0) + 1}"
        d = plans_dir(sp) / pid
        d.mkdir(mode=0o700)
        _write(d / "meta.json", json.dumps({"id": pid, "label": label[:120], "candidate_id": candidate_id,
                                            "created_at": time.time()}))
        save_history(sp, pid, PlanHistory.start(plan), must_exist=False)
        return pid


def load_history(sp: Path, pid: str) -> PlanHistory:
    d = plans_dir(sp) / pid
    if not PLAN_ID.fullmatch(pid or "") or not (d / "history.json").is_file():
        raise PlanError("clip not found")
    return PlanHistory.model_validate_json((d / "history.json").read_text(encoding="utf-8"))


def save_history(sp: Path, pid: str, history: PlanHistory, must_exist: bool = True) -> None:
    d = plan_dir(sp, pid) if must_exist else plans_dir(sp) / pid
    _write(d / "history.json", history.model_dump_json())


def history_lock() -> threading.RLock:
    return _lock


# --------------------------------------------------------------------------- transcript and candidates

def load_transcript(sp: Path) -> Optional[Transcript]:
    p = sp / "transcript.json"
    return Transcript.model_validate_json(p.read_text(encoding="utf-8")) if p.is_file() else None


def save_transcript(sp: Path, t: Transcript) -> None:
    _write(sp / "transcript.json", t.model_dump_json())


def load_candidates(sp: Path) -> Optional[dict[str, Any]]:
    p = sp / "candidates.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else None


def run_analysis(job: Job, sp: Path, source: Path, info: SourceInfo, opts: DiscoveryOptions,
                 whisper_model: str, model_dir: Path, threads: int, language: Optional[str]) -> dict[str, Any]:
    """Transcript (reused when present) then candidates. Runs in the job worker."""
    transcript = load_transcript(sp)
    if transcript is None:
        job.set_stage("transcript", 0.02)
        uploaded = sp / "subtitles.txt"
        if uploaded.is_file():
            try:
                transcript = from_subtitle_text(uploaded.read_text(encoding="utf-8", errors="replace"), "subtitle_upload")
            except TranscriptError as exc:
                raise JobFailed(f"the subtitle file could not be read: {exc}")
        if transcript is None:
            transcript = embedded_subtitles(source)
        if transcript is None:
            if not info.has_audio:
                raise JobFailed("this video has no audio track to transcribe; upload an SRT or VTT file instead")
            job.set_stage("audio", 0.05)
            assert job.workdir is not None
            audio = extract_audio(source, job.workdir / "audio.wav")
            job.set_stage("transcribing", 0.1)
            try:
                transcript = transcribe_whisper(
                    audio, whisper_model, model_dir, threads, language,
                    progress=lambda f: setattr(job, "progress", max(job.progress, 0.1 + 0.8 * f)),
                    should_stop=lambda: job.cancel_requested, duration=info.duration)
            except TranscriptError as exc:
                if job.cancel_requested:
                    job.check_cancel()
                raise JobFailed(f"transcription failed: {exc}")
        save_transcript(sp, transcript)
    job.set_stage("candidates", 0.92)
    cands = discover(transcript, opts, info.duration)
    _write(sp / "candidates.json", json.dumps({
        "options": opts.model_dump(), "created_at": time.time(), "transcript_source": transcript.source,
        "timing": transcript.timing, "candidates": [c.model_dump() for c in cands],
    }))
    return {"candidates": len(cands), "transcript_source": transcript.source}


# --------------------------------------------------------------------------- timeline mapping

def edit_to_source(clips: list[VideoClip], t: float) -> Optional[float]:
    acc = 0.0
    for c in clips:
        d = c.source_out - c.source_in
        if t <= acc + d + 1e-6:
            return c.source_in + max(0.0, t - acc)
        acc += d
    return None


def source_to_edit(clips: list[VideoClip], t: float, snap: str = "none") -> Optional[float]:
    """Edit time of a source time. ``snap`` moves a time inside a removed gap
    to the next kept start ("forward") or the previous kept end ("backward")."""
    acc = 0.0
    prev_end: Optional[float] = None
    for c in clips:
        d = c.source_out - c.source_in
        if c.source_in - 1e-6 <= t <= c.source_out + 1e-6:
            return acc + min(d, max(0.0, t - c.source_in))
        if t < c.source_in:
            if snap == "forward":
                return acc
            if snap == "backward" and prev_end is not None:
                return prev_end
            return None
        acc += d
        prev_end = acc
    return prev_end if snap == "backward" else None


def captions_from_transcript(words: list[Word], clips: list[VideoClip], max_chars: int = 32,
                             max_words: int = 7, gap: float = 0.5) -> list[CaptionItem]:
    """Short phrases on the edit timeline, from transcript words inside the clips."""
    timed: list[tuple[float, float, str]] = []
    acc = 0.0
    for c in clips:
        for w in words:
            if w.s >= c.source_in - 0.02 and w.e <= c.source_out + 0.02:
                timed.append((acc + max(0.0, w.s - c.source_in), acc + min(c.source_out, w.e) - c.source_in, w.t))
        acc += c.source_out - c.source_in
    items: list[CaptionItem] = []
    cur: list[tuple[float, float, str]] = []
    total = acc

    def flush() -> None:
        if cur:
            text = " ".join(x[2] for x in cur)
            start = cur[0][0]
            end = min(total, max(cur[-1][1], start + 0.4))
            if end - start > 0.05:
                items.append(CaptionItem(start=round(start, 3), end=round(end, 3), text=text[:200]))
            cur.clear()

    for i, w in enumerate(timed):
        if cur:
            text_len = len(" ".join(x[2] for x in cur)) + 1 + len(w[2])
            if (w[0] - cur[-1][1] > gap or text_len > max_chars or len(cur) >= max_words
                    or cur[-1][2].endswith((".", "?", "!", ","))):
                flush()
        cur.append(w)
    flush()
    # Close tiny gaps so captions don't flicker between phrases.
    for a, b in zip(items, items[1:]):
        if 0 < b.start - a.end < 0.3:
            a.end = b.start
    return items[:MAX_CAPTIONS]


def auto_caption_ops(plan: EditPlan, transcript: Transcript) -> list[Any]:
    items = captions_from_transcript(transcript.words, plan.enabled_clips())
    return [ReplaceCaptions(op="replace_captions", track_id=plan.tracks.captions[0].id, items=items)]


def cut_suggestions(plan: EditPlan, transcript: Transcript, min_pause: float = 0.7,
                    pad: float = 0.12) -> dict[str, Any]:
    """Pauses and filler words inside the current clips, and the clip list
    and caption remap that would remove them. Nothing is applied here."""
    removals: list[tuple[float, float, str, str]] = []
    clips = plan.enabled_clips()
    for c in clips:
        ws = [w for w in transcript.words if w.s >= c.source_in - 0.02 and w.e <= c.source_out + 0.02]
        for a, b in zip(ws, ws[1:]):
            if b.s - a.e >= min_pause:
                removals.append((a.e + pad, b.s - pad, "pause", f"{b.s - a.e:.1f}s pause"))
        for w in ws:
            if re.sub(r"[^a-z]", "", w.t.lower()) in FILLER_WORDS:
                removals.append((max(c.source_in, w.s - 0.03), min(c.source_out, w.e + 0.03), "filler", w.t))
    removals = sorted(r for r in removals if r[1] - r[0] > 0.05)
    # Never exceed the clip cap: keep the longest removals.
    kept: list[tuple[float, float, str, str]] = []
    for r in sorted(removals, key=lambda r: r[0] - r[1]):
        trial = sorted(kept + [r])
        if len(_keep_ranges(clips, trial)) <= MAX_CLIPS:
            kept = trial
    ranges = _keep_ranges(clips, kept)
    saved = sum(r[1] - r[0] for r in kept)
    new_clips = [VideoClip(id=f"clip_{n}", source_in=a, source_out=b) for n, (a, b) in enumerate(ranges, 1)]
    remapped = _remap_captions(plan, clips, new_clips)
    ops: list[Any] = []
    if kept:
        ops = [SetClips(op="set_clips", track_id=plan.tracks.video[0].id,
                        clips=[ClipRange(source_in=a, source_out=b) for a, b in ranges]),
               ReplaceCaptions(op="replace_captions", track_id=plan.tracks.captions[0].id, items=remapped)]
    return {
        "suggestions": [{"type": t, "start": round(s, 3), "end": round(e, 3), "label": label} for s, e, t, label in kept],
        "seconds_saved": round(saved, 2),
        "ops": [o.model_dump(mode="json") for o in ops],
    }


def _keep_ranges(clips: list[VideoClip], removals: list[tuple[float, float, str, str]]) -> list[tuple[float, float]]:
    ranges: list[tuple[float, float]] = []
    for c in clips:
        cur = c.source_in
        for s, e, *_ in removals:
            if e <= c.source_in or s >= c.source_out:
                continue
            if s - cur >= MIN_CLIP_SECONDS * 3:
                ranges.append((round(cur, 3), round(s, 3)))
            cur = max(cur, e)
        if c.source_out - cur >= MIN_CLIP_SECONDS * 3:
            ranges.append((round(cur, 3), round(c.source_out, 3)))
    return ranges


def _remap_captions(plan: EditPlan, old: list[VideoClip], new: list[VideoClip]) -> list[CaptionItem]:
    out: list[CaptionItem] = []
    for cap in plan.tracks.captions[0].items:
        s_src, e_src = edit_to_source(old, cap.start), edit_to_source(old, cap.end)
        if s_src is None or e_src is None:
            continue
        s, e = source_to_edit(new, s_src, "forward"), source_to_edit(new, e_src, "backward")
        if s is not None and e is not None and e - s > 0.05:
            out.append(CaptionItem(start=round(s, 3), end=round(e, 3), text=cap.text))
    return out


def plan_from_candidate(info: SourceInfo, cand: dict[str, Any], transcript: Optional[Transcript],
                        defaults: dict[str, Any]) -> EditPlan:
    plan = initial_plan(info)
    doc = plan.model_dump()
    end = min(info.duration, float(cand["end"]))
    doc["tracks"]["video"][0]["clips"] = [{"id": "clip_1", "source_in": float(cand["start"]), "source_out": end,
                                           "enabled": True}]
    apply_defaults(doc, defaults)
    plan = EditPlan.model_validate(doc)
    if transcript is not None:
        items = captions_from_transcript(transcript.words, plan.enabled_clips())
        doc["tracks"]["captions"][0]["items"] = [
            {"id": f"cap_{n}", **i.model_dump()} for n, i in enumerate(items, 1)]
        if defaults.get("hook_title", False) and cand.get("hook"):
            hook = str(cand["hook"])[:120]
            doc["tracks"]["motion"][0]["items"] = [{"id": "title_1", "type": "title", "text": hook,
                                                    "start": 0, "end": min(3.5, plan.edit_duration()),
                                                    "position": "top"}]
        plan = EditPlan.model_validate(doc)
    return plan


def apply_defaults(doc: dict[str, Any], defaults: dict[str, Any]) -> None:
    out = defaults.get("output") or {}
    for k in ("ratio", "resolution", "fit", "fps"):
        if k in out:
            doc["output"][k] = out[k]
    if defaults.get("watermark"):
        doc["output"]["watermark"] = defaults["watermark"]
    style = defaults.get("caption_style") or {}
    if style:
        doc["tracks"]["captions"][0]["style"].update(style)


# --------------------------------------------------------------------------- subtitle export

def _srt_time(t: float) -> str:
    ms = int(round(t * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def export_captions(plan: EditPlan, fmt: str) -> str:
    dur = plan.edit_duration()
    items = [c for c in plan.tracks.captions[0].items if c.start < dur]
    if fmt == "txt":
        return "\n".join(c.text for c in items) + ("\n" if items else "")
    blocks = []
    for n, c in enumerate(items, 1):
        start, end = _srt_time(c.start), _srt_time(min(c.end, dur))
        if fmt == "vtt":
            blocks.append(f"{start.replace(',', '.')} --> {end.replace(',', '.')}\n{c.text}")
        else:
            blocks.append(f"{n}\n{start} --> {end}\n{c.text}")
    body = "\n\n".join(blocks) + ("\n" if blocks else "")
    return ("WEBVTT\n\n" + body) if fmt == "vtt" else body
