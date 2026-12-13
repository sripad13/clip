"""Deterministic FFmpeg renderer for a validated ``EditPlan``.

``build_render`` turns a plan into an argv list and an ASS subtitle file.
The same plan always yields the same command. Nothing is passed through a
shell, and no user text ever reaches the command line: captions and titles
go into the ASS file, which ffmpeg reads by a fixed relative file name from
the job's own working directory.
"""

from __future__ import annotations

import math
import shutil
from dataclasses import dataclass
from pathlib import Path

from .editplan import EditPlan

ASS_NAME = "overlay.ass"
FONT_NAME = "DejaVu Sans"

RATIOS = {"9:16": (9, 16), "1:1": (1, 1), "16:9": (16, 9), "4:5": (4, 5), "4:3": (4, 3),
          "1.91:1": (1.91, 1), "1.43:1": (1.43, 1)}


def even(x: float) -> int:
    """Round down to an even integer (H.264 4:2:0 needs even dimensions)."""
    return max(2, int(x + 1e-6) // 2 * 2)


def output_size(plan: EditPlan) -> tuple[int, int]:
    short = plan.output.resolution
    if plan.output.ratio == "source":
        rw, rh = plan.source.width, plan.source.height
    else:
        rw, rh = RATIOS[plan.output.ratio]
    if rw <= rh:
        w, h = short, short * rh / rw
    else:
        w, h = short * rw / rh, short
    return even(w), even(h)


def crop_rect(src_w: int, src_h: int, out_w: int, out_h: int, cx: float, cy: float, zoom: float) -> tuple[int, int, int, int]:
    """Largest source rectangle with the output aspect, shrunk by ``zoom`` and
    centred on (cx, cy) as far as the frame allows."""
    target = out_w / out_h
    if src_w / src_h > target:
        ch = src_h
        cw = src_h * target
    else:
        cw = src_w
        ch = src_w / target
    cw, ch = cw / zoom, ch / zoom
    cw, ch = max(2, even(min(cw, src_w))), max(2, even(min(ch, src_h)))
    cw, ch = min(cw, src_w - src_w % 2), min(ch, src_h - src_h % 2)
    x = min(max(cx * src_w - cw / 2, 0), src_w - cw)
    y = min(max(cy * src_h - ch / 2, 0), src_h - ch)
    return cw, ch, int(x), int(y)


def _ts(t: float) -> str:
    return f"{t:.3f}"


def _ass_time(t: float) -> str:
    cs = max(0, int(round(t * 100)))
    h, rem = divmod(cs, 360000)
    m, rem = divmod(rem, 6000)
    s, cs = divmod(rem, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _ass_text(text: str) -> str:
    # Neutralise override blocks and escapes; keep line breaks.
    return text.replace("\\", "/").replace("{", "(").replace("}", ")").replace("\n", "\\N")


_CAPTION_PRESETS = {
    # name: (bold, primary, outline colour, back colour, border style, outline, shadow)
    "clean": (0, "&H00FFFFFF", "&H00000000", "&H80000000", 1, 3, 0),
    "bold": (1, "&H00FFFFFF", "&H00000000", "&H80000000", 1, 6, 2),
    "boxed": (1, "&H00FFFFFF", "&H00000000", "&H99000000", 3, 12, 0),
}
_SIZE = {"s": 0.050, "m": 0.065, "l": 0.085}
_CAPTION_ALIGN = {"bottom": 2, "middle": 5, "top": 8}
_TITLE_ALIGN = {"bottom": 2, "center": 5, "top": 8}


def build_ass(plan: EditPlan, width: int, height: int) -> str | None:
    duration = plan.edit_duration()
    base = min(width, height)
    styles: list[str] = []
    events: list[str] = []

    for i, track in enumerate(plan.tracks.captions):
        st = track.style
        bold, prim, outc, back, border, outline, shadow = _CAPTION_PRESETS[st.preset]
        size = round(base * _SIZE[st.size])
        margin_v = round(height * (0.12 if st.position != "middle" else 0))
        name = f"Cap{i}"
        styles.append(
            f"Style: {name},{FONT_NAME},{size},{prim},&H000000FF,{outc},{back},{-bold},0,0,0,100,100,0,0,"
            f"{border},{max(1, round(outline * base / 1080))},{shadow},{_CAPTION_ALIGN[st.position]},"
            f"{round(width * 0.06)},{round(width * 0.06)},{margin_v},1"
        )
        for cap in track.items:
            start, end = cap.start, min(cap.end, duration)
            if start >= duration or end <= start:
                continue
            events.append(f"Dialogue: 1,{_ass_time(start)},{_ass_time(end)},{name},,0,0,0,,{_ass_text(cap.text)}")

    title_size = round(base * 0.075)
    styles.append(
        f"Style: Title,{FONT_NAME},{title_size},&H00FFFFFF,&H000000FF,&H00000000,&HB0101010,-1,0,0,0,100,100,0,0,"
        f"3,{max(1, round(14 * base / 1080))},0,8,{round(width * 0.08)},{round(width * 0.08)},{round(height * 0.08)},1"
    )
    for track in plan.tracks.motion:
        for item in track.items:
            start, end = item.start, min(item.end, duration)
            if start >= duration or end <= start:
                continue
            align = _TITLE_ALIGN[item.position]
            events.append(
                f"Dialogue: 2,{_ass_time(start)},{_ass_time(end)},Title,,0,0,0,,{{\\an{align}}}{_ass_text(item.text)}"
            )

    wm = plan.output.watermark
    if wm is not None:
        align = {"top_left": 7, "top_right": 9, "bottom_left": 1, "bottom_right": 3}[wm.position]
        alpha = f"{round((1 - wm.opacity) * 255):02X}"
        styles.append(
            f"Style: Mark,{FONT_NAME},{round(base * 0.035)},&H{alpha}FFFFFF,&H000000FF,&H{alpha}000000,&HFF000000,"
            f"-1,0,0,0,100,100,0,0,1,{max(1, round(2 * base / 1080))},0,{align},"
            f"{round(width * 0.04)},{round(width * 0.04)},{round(height * 0.04)},1"
        )
        events.append(f"Dialogue: 3,{_ass_time(0)},{_ass_time(duration + 1)},Mark,,0,0,0,,{_ass_text(wm.text)}")

    if not events:
        return None
    return "\n".join([
        "[Script Info]",
        "ScriptType: v4.00+",
        f"PlayResX: {width}",
        f"PlayResY: {height}",
        "WrapStyle: 0",
        "ScaledBorderAndShadow: yes",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, "
        "Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, "
        "MarginR, MarginV, Encoding",
        *styles,
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
        *events,
        "",
    ])


def look_filters(plan: EditPlan) -> str:
    """eq / colortemperature / unsharp from the plan's look; empty when neutral."""
    lk = plan.look
    parts: list[str] = []
    if lk.exposure or lk.contrast != 1 or lk.saturation != 1:
        parts.append(f"eq=brightness={lk.exposure * 0.25:.3f}:contrast={lk.contrast:.3f}:saturation={lk.saturation:.3f}")
    if lk.temperature:
        # Lower Kelvin renders warmer; 6500 K is neutral.
        parts.append(f"colortemperature=temperature={round(6500 - lk.temperature * 3000)}")
    if lk.sharpen > 0:
        parts.append(f"unsharp=5:5:{lk.sharpen * 1.5:.2f}:5:5:0")
    return ",".join(parts)


@dataclass(frozen=True)
class RenderSpec:
    argv: list[str]
    ass_text: str | None
    width: int
    height: int
    duration: float


def build_render(plan: EditPlan, source: Path, output_name: str = "out.mp4", threads: int = 2,
                 ffmpeg: str = "ffmpeg") -> RenderSpec:
    clips = plan.enabled_clips()
    width, height = output_size(plan)
    duration = plan.edit_duration()
    audio = plan.tracks.audio[0] if plan.tracks.audio else None
    use_audio = plan.source.has_audio and not (audio and audio.mute)

    argv: list[str] = [ffmpeg, "-hide_banner", "-nostdin", "-y", "-loglevel", "error",
                       "-progress", "pipe:1", "-nostats"]
    # One input per clip with input-side seeking: a clip near the end of a
    # two-hour source is reached without decoding everything before it.
    for clip in clips:
        argv += ["-ss", _ts(clip.source_in), "-t", _ts(clip.source_out - clip.source_in), "-i", str(source)]

    parts: list[str] = []
    concat_in = ""
    for i, _clip in enumerate(clips):
        parts.append(f"[{i}:v:0]setpts=PTS-STARTPTS[v{i}]")
        concat_in += f"[v{i}]"
        if use_audio:
            parts.append(f"[{i}:a:0]asetpts=PTS-STARTPTS[a{i}]")
            concat_in += f"[a{i}]"
    parts.append(f"{concat_in}concat=n={len(clips)}:v=1:a={1 if use_audio else 0}"
                 + ("[vc][ac]" if use_audio else "[vc]"))

    # Framing: crop or letterbox, never stretch.
    if plan.output.fit == "crop":
        kf = plan.tracks.camera[0].keyframes[0] if plan.tracks.camera else None
        cx, cy, zoom = (kf.center_x, kf.center_y, kf.zoom) if kf else (0.5, 0.5, 1.0)
        cw, ch, x, y = crop_rect(plan.source.width, plan.source.height, width, height, cx, cy, zoom)
        frame = f"crop={cw}:{ch}:{x}:{y},scale={width}:{height}:flags=bicubic"
    else:
        frame = (f"scale={width}:{height}:force_original_aspect_ratio=decrease:flags=bicubic,"
                 f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=black")
    vchain = f"[vc]{frame},setsar=1,fps={plan.output.fps}"
    look_chain = look_filters(plan)
    if look_chain:
        vchain += "," + look_chain
    vchain += ",format=yuv420p"

    ass_text = build_ass(plan, width, height)
    if ass_text is not None:
        vchain += f",subtitles=filename={ASS_NAME}"
    parts.append(vchain + "[vout]")

    if use_audio:
        achain = "[ac]aresample=48000"
        if audio and audio.gain_db:
            achain += f",volume={audio.gain_db:.2f}dB"
        if audio and audio.normalize:
            achain += ",loudnorm=I=-16:TP=-1.5:LRA=11,aresample=48000"
        if audio and audio.fade_in > 0:
            achain += f",afade=t=in:st=0:d={min(audio.fade_in, duration):.3f}"
        if audio and audio.fade_out > 0:
            fo = min(audio.fade_out, duration)
            achain += f",afade=t=out:st={max(0.0, duration - fo):.3f}:d={fo:.3f}"
        parts.append(achain + "[aout]")

    argv += ["-filter_complex", ";".join(parts), "-map", "[vout]"]
    if use_audio:
        argv += ["-map", "[aout]", "-c:a", "aac", "-b:a", "128k", "-ac", "2"]
    else:
        argv += ["-an"]
    argv += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p",
             "-threads", str(max(1, threads)), "-filter_complex_threads", "1",
             "-movflags", "+faststart", "-t", _ts(duration), output_name]
    return RenderSpec(argv=argv, ass_text=ass_text, width=width, height=height, duration=duration)


def ffmpeg_available(binary: str = "ffmpeg") -> bool:
    return shutil.which(binary) is not None and shutil.which("ffprobe") is not None


def estimate_timeout(duration: float) -> float:
    return max(600.0, math.ceil(duration * 10))
