"""Source validation with ffprobe (argv only, fixed options)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path


class MediaError(ValueError):
    pass


def probe(path: Path, max_seconds: int, timeout: float = 60.0) -> dict:
    cmd = ["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)]
    try:
        out = subprocess.run(cmd, capture_output=True, timeout=timeout, check=True).stdout
        data = json.loads(out or b"{}")
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, ValueError) as exc:
        raise MediaError("the file could not be read as a video") from exc

    streams = data.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video"
                  and not (s.get("disposition") or {}).get("attached_pic")), None)
    if video is None:
        raise MediaError("no video stream found")
    try:
        duration = float((data.get("format") or {}).get("duration") or video.get("duration") or 0)
        width, height = int(video["width"]), int(video["height"])
    except (KeyError, TypeError, ValueError) as exc:
        raise MediaError("video dimensions or duration missing") from exc
    if duration <= 0:
        raise MediaError("video duration is unknown")
    if duration > max_seconds:
        raise MediaError(f"video is longer than the {max_seconds // 60}-minute limit")
    if width > 8192 or height > 8192:
        raise MediaError("video resolution is too large")

    # Phones store portrait video as landscape plus a rotation; ffmpeg
    # auto-rotates when decoding, so report the displayed size.
    rotation = 0
    try:
        rotation = int(float((video.get("tags") or {}).get("rotate", 0)))
    except ValueError:
        pass
    for side in video.get("side_data_list") or []:
        if "rotation" in side:
            try:
                rotation = int(float(side["rotation"]))
            except (TypeError, ValueError):
                pass
    if abs(rotation) % 180 == 90:
        width, height = height, width

    return {
        "duration": round(duration, 3),
        "width": width,
        "height": height,
        "has_audio": any(s.get("codec_type") == "audio" for s in streams),
        "video_codec": str(video.get("codec_name", ""))[:32],
    }
