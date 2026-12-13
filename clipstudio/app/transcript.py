"""Transcripts with word timings, from free sources only.

Fallback chain (first that works wins):
1. A subtitle file the owner uploads (SRT or WebVTT).
2. A subtitle stream embedded in the video (ffmpeg extracts it).
3. Local Whisper through faster-whisper (CPU, int8; model cached on disk).

Subtitle cues carry no per-word timing, so words inside a cue get times
spread by character length. That is marked as ``timing: "estimated"`` so
the UI can say so. Nothing here calls a paid API.
"""

from __future__ import annotations

import html
import json
import logging
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from pydantic import BaseModel, Field

log = logging.getLogger("clipstudio.transcript")

MAX_SUBTITLE_BYTES = 5 * 1024 * 1024


class Word(BaseModel):
    t: str = Field(max_length=100)
    s: float = Field(ge=0)
    e: float = Field(ge=0)


class Transcript(BaseModel):
    source: str  # "subtitle_upload" | "embedded_subtitles" | "whisper"
    timing: str  # "word" | "estimated"
    language: Optional[str] = None
    words: list[Word]

    def text_between(self, start: float, end: float) -> str:
        return " ".join(w.t for w in self.words if w.s >= start - 0.01 and w.e <= end + 0.01)

    def words_between(self, start: float, end: float) -> list[Word]:
        return [w for w in self.words if w.s >= start - 0.01 and w.e <= end + 0.01]


class TranscriptError(RuntimeError):
    pass


# --------------------------------------------------------------------------- subtitle parsing

_TIME = re.compile(r"(?:(\d+):)?(\d{1,2}):(\d{2})[.,](\d{1,3})")
_TAGS = re.compile(r"<[^>]*>|\{[^}]*\}")


def _secs(match: re.Match) -> float:
    h, m, s, frac = match.groups()
    return int(h or 0) * 3600 + int(m) * 60 + int(s) + int(frac.ljust(3, "0")[:3]) / 1000


@dataclass
class Cue:
    start: float
    end: float
    text: str


def parse_subtitles(raw: str) -> list[Cue]:
    """Parse SRT or WebVTT text into cues. Styling tags are removed."""
    raw = raw.replace("\r\n", "\n").replace("\r", "\n").lstrip("﻿")
    cues: list[Cue] = []
    for block in re.split(r"\n\s*\n", raw):
        lines = [ln for ln in block.strip().split("\n") if ln.strip()]
        timing_idx = next((i for i, ln in enumerate(lines) if "-->" in ln), None)
        if timing_idx is None:
            continue
        left, _, right = lines[timing_idx].partition("-->")
        m1, m2 = _TIME.search(left), _TIME.search(right)
        if not (m1 and m2):
            continue
        start, end = _secs(m1), _secs(m2)
        text = " ".join(lines[timing_idx + 1:])
        text = html.unescape(_TAGS.sub("", text)).strip()
        if text and end > start:
            cues.append(Cue(start, end, text))
    cues.sort(key=lambda c: c.start)
    return cues


def cues_to_words(cues: list[Cue]) -> list[Word]:
    words: list[Word] = []
    for cue in cues:
        tokens = cue.text.split()
        if not tokens:
            continue
        total = sum(len(t) + 1 for t in tokens)
        t = cue.start
        span = cue.end - cue.start
        for tok in tokens:
            d = span * (len(tok) + 1) / total
            words.append(Word(t=tok[:100], s=round(t, 3), e=round(t + d, 3)))
            t += d
    return words


def from_subtitle_text(raw: str, source: str) -> Transcript:
    cues = parse_subtitles(raw)
    if not cues:
        raise TranscriptError("no subtitle cues found")
    return Transcript(source=source, timing="estimated", words=cues_to_words(cues))


def embedded_subtitles(path: Path, timeout: float = 120) -> Optional[Transcript]:
    """Text subtitle stream inside the video, if there is one."""
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "s", "-show_entries", "stream=index,codec_name",
         "-of", "json", str(path)], capture_output=True, timeout=60)
    try:
        streams = json.loads(probe.stdout or b"{}").get("streams") or []
    except ValueError:
        streams = []
    text_codecs = {"subrip", "srt", "mov_text", "webvtt", "ass", "ssa", "text"}
    if not any(s.get("codec_name") in text_codecs for s in streams):
        return None
    out = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-i", str(path),
                          "-map", "0:s:0", "-f", "srt", "pipe:1"], capture_output=True, timeout=timeout)
    if out.returncode != 0 or not out.stdout:
        return None
    try:
        return from_subtitle_text(out.stdout[:MAX_SUBTITLE_BYTES].decode("utf-8", "replace"), "embedded_subtitles")
    except TranscriptError:
        return None


# --------------------------------------------------------------------------- local whisper

def extract_audio(src: Path, dest: Path, timeout: float = 1800) -> Path:
    """16 kHz mono WAV, the input Whisper wants. Video is never decoded."""
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-i", str(src),
                    "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(dest)],
                   check=True, timeout=timeout)
    return dest


def whisper_available() -> bool:
    try:
        import faster_whisper  # noqa: F401
        return True
    except ImportError:
        return False


def transcribe_whisper(audio: Path, model_name: str, model_dir: Path, threads: int,
                       language: Optional[str] = None,
                       progress: Optional[Callable[[float], None]] = None,
                       should_stop: Callable[[], bool] = lambda: False,
                       duration: float = 0.0) -> Transcript:
    try:
        from faster_whisper import WhisperModel
    except ImportError as exc:  # pragma: no cover - depends on the image
        raise TranscriptError("local Whisper is not installed in this image") from exc
    try:
        model = WhisperModel(model_name, device="cpu", compute_type="int8", cpu_threads=threads,
                             num_workers=1, download_root=str(model_dir))
    except Exception as exc:  # noqa: BLE001 - network/model errors surface as one message
        raise TranscriptError(f"could not load Whisper model '{model_name}': {exc}") from exc
    segments, info = model.transcribe(str(audio), language=language or None, word_timestamps=True,
                                      vad_filter=True, beam_size=1)
    words: list[Word] = []
    for seg in segments:
        if should_stop():
            raise TranscriptError("cancelled")
        for w in seg.words or []:
            token = w.word.strip()
            if token:
                words.append(Word(t=token[:100], s=round(max(0.0, w.start), 3), e=round(max(w.start, w.end), 3)))
        if progress and duration > 0:
            progress(min(0.99, seg.end / duration))
    if not words:
        raise TranscriptError("no speech found")
    return Transcript(source="whisper", timing="word", language=getattr(info, "language", None), words=words)
