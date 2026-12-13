"""Standalone FFmpeg tools on the session's source video.

Each tool is a typed request turned into a fixed argv; no user text reaches
the command line. Results are delivered through the same expiring download
store as renders.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Annotated, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from .jobs import Job, JobFailed


class _T(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CompressTarget(_T):
    tool: Literal["compress_target"]
    target_mb: float = Field(ge=1, le=4000, allow_inf_nan=False)


class ExtractAudio(_T):
    tool: Literal["extract_audio"]
    format: Literal["m4a", "mp3"] = "m4a"


class Frame(_T):
    tool: Literal["frame"]
    time: float = Field(ge=0, le=6 * 3600, allow_inf_nan=False)


class Convert(_T):
    tool: Literal["convert"]
    max_height: Literal[480, 720, 1080] = 1080


class Mute(_T):
    tool: Literal["mute"]


ToolRequest = Annotated[Union[CompressTarget, ExtractAudio, Frame, Convert, Mute], Field(discriminator="tool")]
TOOL_ADAPTER = TypeAdapter(ToolRequest)

AUDIO_KBPS = 96
OVERHEAD = 0.97  # container overhead and rate-control slack


def plan_target_bitrate(target_mb: float, duration: float) -> tuple[int, int]:
    """(video kbps, max height) for a target file size, or raise."""
    total_kbps = target_mb * 8 * 1024 / max(duration, 0.1) * OVERHEAD
    video_kbps = int(total_kbps - AUDIO_KBPS)
    if video_kbps < 120:
        raise JobFailed(f"{target_mb:g} MB is too small for a {duration / 60:.1f}-minute video; "
                        f"try at least {math.ceil((120 + AUDIO_KBPS) * duration / 8 / 1024 / OVERHEAD)} MB")
    height = 480 if video_kbps < 900 else 720 if video_kbps < 2200 else 1080
    return video_kbps, height


def _scale(height: int) -> str:
    # Only ever scale down; keep aspect, even sizes.
    return f"scale=-2:'min({height},ih)':flags=bicubic"


def run_tool(job: Job, req: object, source: Path, duration: float, has_audio: bool, threads: int,
             deliver) -> dict:
    wd = job.workdir
    assert wd is not None
    base = ["ffmpeg", "-hide_banner", "-nostdin", "-y", "-loglevel", "error", "-progress", "pipe:1", "-nostats"]
    t = str(max(1, threads))
    if isinstance(req, CompressTarget):
        vk, height = plan_target_bitrate(req.target_mb, duration)
        common = ["-i", str(source), "-vf", _scale(height), "-c:v", "libx264", "-preset", "veryfast",
                  "-b:v", f"{vk}k", "-maxrate", f"{int(vk * 1.5)}k", "-bufsize", f"{vk * 2}k",
                  "-pix_fmt", "yuv420p", "-threads", t, "-passlogfile", "pass"]
        job.set_stage("compress pass 1", 0.01)
        job.run_ffmpeg(base + common + ["-pass", "1", "-an", "-f", "null", "-"], wd, duration, (0.0, 0.45))
        job.set_stage("compress pass 2")
        audio = ["-c:a", "aac", "-b:a", f"{AUDIO_KBPS}k", "-ac", "2"] if has_audio else ["-an"]
        job.run_ffmpeg(base + common + ["-pass", "2"] + audio + ["-movflags", "+faststart", "out.mp4"],
                       wd, duration, (0.45, 0.99))
        out, ext, media = wd / "out.mp4", "mp4", "video/mp4"
        size_mb = out.stat().st_size / 1024 / 1024
        note = {"target_mb": req.target_mb, "actual_mb": round(size_mb, 2), "within_target": size_mb <= req.target_mb}
    elif isinstance(req, ExtractAudio):
        if not has_audio:
            raise JobFailed("this video has no audio")
        job.set_stage("extract audio", 0.01)
        codec = ["-c:a", "aac", "-b:a", "160k"] if req.format == "m4a" else ["-c:a", "libmp3lame", "-q:a", "2"]
        job.run_ffmpeg(base + ["-i", str(source), "-vn"] + codec + [f"out.{req.format}"], wd, duration)
        out, ext = wd / f"out.{req.format}", req.format
        media, note = ("audio/mp4" if ext == "m4a" else "audio/mpeg"), {}
    elif isinstance(req, Frame):
        if req.time > duration:
            raise JobFailed("that time is after the end of the video")
        job.set_stage("extract frame", 0.1)
        job.run_ffmpeg(base + ["-ss", f"{req.time:.3f}", "-i", str(source), "-frames:v", "1", "-q:v", "2", "out.jpg"],
                       wd, 1.0)
        out, ext, media, note = wd / "out.jpg", "jpg", "image/jpeg", {}
    elif isinstance(req, Convert):
        job.set_stage("convert", 0.01)
        audio = ["-c:a", "aac", "-b:a", "160k", "-ac", "2"] if has_audio else ["-an"]
        job.run_ffmpeg(base + ["-i", str(source), "-vf", _scale(req.max_height), "-c:v", "libx264", "-preset",
                               "veryfast", "-crf", "23", "-pix_fmt", "yuv420p", "-threads", t] + audio
                       + ["-movflags", "+faststart", "out.mp4"], wd, duration)
        out, ext, media, note = wd / "out.mp4", "mp4", "video/mp4", {}
    elif isinstance(req, Mute):
        job.set_stage("remove audio", 0.1)
        job.run_ffmpeg(base + ["-i", str(source), "-map", "0:v:0", "-c:v", "copy", "-an", "-movflags", "+faststart",
                               "out.mp4"], wd, duration)
        out, ext, media, note = wd / "out.mp4", "mp4", "video/mp4", {}
    else:  # pragma: no cover
        raise JobFailed("unknown tool")
    if not out.is_file() or out.stat().st_size == 0:
        raise JobFailed("the tool produced no output")
    name = f"clipstudio_{getattr(req, 'tool')}_{job.id[:6]}.{ext}"
    return {"delivery": deliver(out, name, job.session_id, media), **note}
