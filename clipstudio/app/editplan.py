"""Structured, versioned edit plan for ClipStudio.

The plan is the single source of truth for a render. It is plain data:
tracks of typed items, validated with strict Pydantic models (unknown
fields are rejected). Every change, whether it comes from the UI or a
future AI planner, is expressed as a whitelisted operation and applied by
``apply_ops``, which re-validates the whole plan. Nothing here builds or
runs shell commands.

Time conventions
- ``VideoClip.source_in`` / ``source_out``: seconds in the *source* file.
- Captions, motion items and camera keyframes: seconds on the *edit*
  (output) timeline, which starts at 0 and is the concatenation of the
  enabled clips of the first video track.
"""

from __future__ import annotations

import copy
import re
import time
from typing import Annotated, Any, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, field_validator, model_validator

SCHEMA_VERSION = 1
MAX_CLIPS = 20
MAX_CAPTIONS = 500
MAX_MOTION = 50
MAX_KEYFRAMES = 50
MAX_HISTORY = 50
MIN_CLIP_SECONDS = 0.1

_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")

Seconds = Annotated[float, Field(ge=0, le=6 * 3600, allow_inf_nan=False)]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)


def _clean_text(value: str) -> str:
    value = _CONTROL_CHARS.sub("", value.replace("\r\n", "\n")).strip()
    if not value:
        raise ValueError("text must not be empty")
    return value


# --------------------------------------------------------------------------- tracks


class SourceInfo(Strict):
    asset_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    duration: Annotated[float, Field(gt=0, allow_inf_nan=False)]
    width: int = Field(gt=0, le=8192)
    height: int = Field(gt=0, le=8192)
    has_audio: bool


Ratio = Literal["source", "9:16", "1:1", "16:9", "4:5", "4:3", "1.91:1", "1.43:1"]


class Watermark(Strict):
    text: str = Field(max_length=60)
    position: Literal["top_left", "top_right", "bottom_left", "bottom_right"] = "bottom_right"
    opacity: float = Field(default=0.6, ge=0.1, le=1, allow_inf_nan=False)

    _text = field_validator("text")(_clean_text)


class OutputProfile(Strict):
    ratio: Ratio = "9:16"
    # Short side in pixels (1080 → 1080x1920 for 9:16, 1920x1080 for 16:9).
    resolution: Literal[480, 720, 1080] = 1080
    fit: Literal["crop", "pad"] = "crop"  # never stretch
    fps: Literal[24, 25, 30] = 30
    watermark: Optional[Watermark] = None


LOOK_PRESETS: dict[str, dict[str, float]] = {
    "none":   {"exposure": 0, "contrast": 1, "saturation": 1, "temperature": 0, "sharpen": 0},
    "warm":   {"exposure": 0.05, "contrast": 1.05, "saturation": 1.1, "temperature": 0.35, "sharpen": 0},
    "cool":   {"exposure": 0, "contrast": 1.05, "saturation": 1.0, "temperature": -0.35, "sharpen": 0},
    "punchy": {"exposure": 0.05, "contrast": 1.18, "saturation": 1.25, "temperature": 0, "sharpen": 0.3},
    "muted":  {"exposure": 0, "contrast": 0.95, "saturation": 0.75, "temperature": 0.1, "sharpen": 0},
    "mono":   {"exposure": 0, "contrast": 1.12, "saturation": 0, "temperature": 0, "sharpen": 0.2},
}


class Look(Strict):
    """Colour settings rendered with FFmpeg eq / colortemperature / unsharp."""
    preset: Literal["none", "warm", "cool", "punchy", "muted", "mono", "custom"] = "none"
    exposure: float = Field(default=0, ge=-1, le=1, allow_inf_nan=False)
    contrast: float = Field(default=1, ge=0.5, le=2, allow_inf_nan=False)
    saturation: float = Field(default=1, ge=0, le=2, allow_inf_nan=False)
    temperature: float = Field(default=0, ge=-1, le=1, allow_inf_nan=False)  # + warmer, - cooler
    sharpen: float = Field(default=0, ge=0, le=1, allow_inf_nan=False)


class VideoClip(Strict):
    id: str = Field(pattern=r"^[a-z0-9_]{1,32}$")
    source_in: Seconds
    source_out: Seconds
    enabled: bool = True

    @model_validator(mode="after")
    def _ordered(self) -> "VideoClip":
        if self.source_out - self.source_in < MIN_CLIP_SECONDS:
            raise ValueError(f"clip must be at least {MIN_CLIP_SECONDS}s long and end after it starts")
        return self


class VideoTrack(Strict):
    kind: Literal["video"] = "video"
    id: str = Field(pattern=r"^[a-z0-9_]{1,32}$")
    clips: list[VideoClip] = Field(min_length=1, max_length=MAX_CLIPS)


class Caption(Strict):
    id: str = Field(pattern=r"^[a-z0-9_]{1,32}$")
    start: Seconds
    end: Seconds
    text: str = Field(max_length=200)

    _text = field_validator("text")(_clean_text)

    @model_validator(mode="after")
    def _ordered(self) -> "Caption":
        if self.end <= self.start:
            raise ValueError("caption end must be after start")
        return self


class CaptionStyle(Strict):
    preset: Literal["clean", "bold", "boxed"] = "clean"
    position: Literal["bottom", "middle", "top"] = "bottom"
    size: Literal["s", "m", "l"] = "m"


class CaptionTrack(Strict):
    kind: Literal["caption"] = "caption"
    id: str = Field(pattern=r"^[a-z0-9_]{1,32}$")
    style: CaptionStyle = CaptionStyle()
    items: list[Caption] = Field(default_factory=list, max_length=MAX_CAPTIONS)


class MotionItem(Strict):
    id: str = Field(pattern=r"^[a-z0-9_]{1,32}$")
    type: Literal["title"] = "title"  # more original templates later
    text: str = Field(max_length=120)
    start: Seconds
    end: Seconds
    position: Literal["top", "center", "bottom"] = "top"

    _text = field_validator("text")(_clean_text)

    @model_validator(mode="after")
    def _ordered(self) -> "MotionItem":
        if self.end <= self.start:
            raise ValueError("motion item end must be after start")
        return self


class MotionTrack(Strict):
    kind: Literal["motion"] = "motion"
    id: str = Field(pattern=r"^[a-z0-9_]{1,32}$")
    items: list[MotionItem] = Field(default_factory=list, max_length=MAX_MOTION)


class AudioTrack(Strict):
    kind: Literal["audio"] = "audio"
    id: str = Field(pattern=r"^[a-z0-9_]{1,32}$")
    source: Literal["original"] = "original"
    gain_db: float = Field(default=0.0, ge=-30, le=12, allow_inf_nan=False)
    mute: bool = False
    fade_in: float = Field(default=0.0, ge=0, le=10, allow_inf_nan=False)
    fade_out: float = Field(default=0.0, ge=0, le=10, allow_inf_nan=False)
    normalize: bool = False  # EBU R128 loudness to -16 LUFS


class CameraKeyframe(Strict):
    time: Seconds
    center_x: float = Field(default=0.5, ge=0, le=1, allow_inf_nan=False)
    center_y: float = Field(default=0.5, ge=0, le=1, allow_inf_nan=False)
    zoom: float = Field(default=1.0, ge=1, le=4, allow_inf_nan=False)


class CameraTrack(Strict):
    kind: Literal["camera"] = "camera"
    id: str = Field(pattern=r"^[a-z0-9_]{1,32}$")
    # Milestone 1 renders the first keyframe as static framing; the list is
    # already part of the schema so keyframed moves need no migration.
    keyframes: list[CameraKeyframe] = Field(min_length=1, max_length=MAX_KEYFRAMES)


class Tracks(Strict):
    video: list[VideoTrack] = Field(min_length=1, max_length=4)
    captions: list[CaptionTrack] = Field(default_factory=list, max_length=4)
    motion: list[MotionTrack] = Field(default_factory=list, max_length=4)
    audio: list[AudioTrack] = Field(default_factory=list, max_length=4)
    camera: list[CameraTrack] = Field(default_factory=list, max_length=1)


class EditPlan(Strict):
    schema_version: Literal[1] = SCHEMA_VERSION
    source: SourceInfo
    output: OutputProfile = OutputProfile()
    look: Look = Look()
    tracks: Tracks

    @model_validator(mode="after")
    def _within_source(self) -> "EditPlan":
        ids: set[str] = set()
        for group in (self.tracks.video, self.tracks.captions, self.tracks.motion, self.tracks.audio, self.tracks.camera):
            for track in group:
                if track.id in ids:
                    raise ValueError(f"duplicate track id {track.id}")
                ids.add(track.id)
        for track in self.tracks.video:
            for clip in track.clips:
                if clip.source_out > self.source.duration + 0.05:
                    raise ValueError(f"clip {clip.id} ends after the source ({self.source.duration:.2f}s)")
        if self.edit_duration() < MIN_CLIP_SECONDS:
            raise ValueError("at least one enabled clip is required")
        return self

    def enabled_clips(self) -> list[VideoClip]:
        return [c for c in self.tracks.video[0].clips if c.enabled]

    def edit_duration(self) -> float:
        return sum(c.source_out - c.source_in for c in self.enabled_clips())


def initial_plan(source: SourceInfo, default_length: float = 30.0) -> EditPlan:
    end = min(source.duration, default_length)
    if end < MIN_CLIP_SECONDS:
        end = source.duration
    return EditPlan(
        source=source,
        tracks=Tracks(
            video=[VideoTrack(id="v1", clips=[VideoClip(id="clip_1", source_in=0, source_out=round(end, 3))])],
            captions=[CaptionTrack(id="c1")],
            motion=[MotionTrack(id="m1")],
            audio=[AudioTrack(id="a1")],
            camera=[CameraTrack(id="cam1", keyframes=[CameraKeyframe(time=0)])],
        ),
    )


# --------------------------------------------------------------------------- operations


class OpBase(Strict):
    pass


class SetClipRange(OpBase):
    op: Literal["set_clip_range"]
    track_id: str = "v1"
    clip_id: str
    source_in: Seconds
    source_out: Seconds


class AddClip(OpBase):
    op: Literal["add_clip"]
    track_id: str = "v1"
    source_in: Seconds
    source_out: Seconds


class RemoveClip(OpBase):
    op: Literal["remove_clip"]
    track_id: str = "v1"
    clip_id: str


class ClipRange(Strict):
    source_in: Seconds
    source_out: Seconds


class SetClips(OpBase):
    """Replace a video track's clip list (used by cut suggestions)."""
    op: Literal["set_clips"]
    track_id: str = "v1"
    clips: list[ClipRange] = Field(min_length=1, max_length=MAX_CLIPS)


class CaptionItem(Strict):
    start: Seconds
    end: Seconds
    text: str = Field(max_length=200)


class ReplaceCaptions(OpBase):
    """Replace every caption on a track (used by auto-captions)."""
    op: Literal["replace_captions"]
    track_id: str = "c1"
    items: list[CaptionItem] = Field(max_length=MAX_CAPTIONS)


class AddCaption(OpBase):
    op: Literal["add_caption"]
    track_id: str = "c1"
    start: Seconds
    end: Seconds
    text: str = Field(max_length=200)


class UpdateCaption(OpBase):
    op: Literal["update_caption"]
    track_id: str = "c1"
    caption_id: str
    start: Optional[Seconds] = None
    end: Optional[Seconds] = None
    text: Optional[str] = Field(default=None, max_length=200)


class RemoveCaption(OpBase):
    op: Literal["remove_caption"]
    track_id: str = "c1"
    caption_id: str


class SetCaptionStyle(OpBase):
    op: Literal["set_caption_style"]
    track_id: str = "c1"
    preset: Optional[Literal["clean", "bold", "boxed"]] = None
    position: Optional[Literal["bottom", "middle", "top"]] = None
    size: Optional[Literal["s", "m", "l"]] = None


class AddTitle(OpBase):
    op: Literal["add_title"]
    track_id: str = "m1"
    text: str = Field(max_length=120)
    start: Seconds
    end: Seconds
    position: Literal["top", "center", "bottom"] = "top"


class RemoveMotion(OpBase):
    op: Literal["remove_motion"]
    track_id: str = "m1"
    item_id: str


class SetAudio(OpBase):
    op: Literal["set_audio"]
    track_id: str = "a1"
    gain_db: Optional[float] = Field(default=None, ge=-30, le=12, allow_inf_nan=False)
    mute: Optional[bool] = None
    fade_in: Optional[float] = Field(default=None, ge=0, le=10, allow_inf_nan=False)
    fade_out: Optional[float] = Field(default=None, ge=0, le=10, allow_inf_nan=False)
    normalize: Optional[bool] = None


class SetLook(OpBase):
    """A preset fills every value it defines; explicit values then override it."""
    op: Literal["set_look"]
    preset: Optional[Literal["none", "warm", "cool", "punchy", "muted", "mono", "custom"]] = None
    exposure: Optional[float] = Field(default=None, ge=-1, le=1, allow_inf_nan=False)
    contrast: Optional[float] = Field(default=None, ge=0.5, le=2, allow_inf_nan=False)
    saturation: Optional[float] = Field(default=None, ge=0, le=2, allow_inf_nan=False)
    temperature: Optional[float] = Field(default=None, ge=-1, le=1, allow_inf_nan=False)
    sharpen: Optional[float] = Field(default=None, ge=0, le=1, allow_inf_nan=False)


class SetWatermark(OpBase):
    op: Literal["set_watermark"]
    watermark: Optional[Watermark] = None  # null removes it


class SetCamera(OpBase):
    op: Literal["set_camera"]
    track_id: str = "cam1"
    keyframes: list[CameraKeyframe] = Field(min_length=1, max_length=MAX_KEYFRAMES)


class SetOutput(OpBase):
    op: Literal["set_output"]
    ratio: Optional[Ratio] = None
    resolution: Optional[Literal[480, 720, 1080]] = None
    fit: Optional[Literal["crop", "pad"]] = None
    fps: Optional[Literal[24, 25, 30]] = None


Operation = Annotated[
    Union[
        SetClipRange, AddClip, RemoveClip, SetClips,
        AddCaption, UpdateCaption, RemoveCaption, SetCaptionStyle, ReplaceCaptions,
        AddTitle, RemoveMotion, SetAudio, SetCamera, SetOutput, SetLook, SetWatermark,
    ],
    Field(discriminator="op"),
]
OPERATIONS_ADAPTER = TypeAdapter(list[Operation])
ALLOWED_OPS = sorted(
    m.model_fields["op"].annotation.__args__[0]  # type: ignore[union-attr]
    for m in (SetClipRange, AddClip, RemoveClip, SetClips, AddCaption, UpdateCaption, RemoveCaption,
              SetCaptionStyle, ReplaceCaptions, AddTitle, RemoveMotion, SetAudio, SetCamera, SetOutput,
              SetLook, SetWatermark)
)


class PlanError(ValueError):
    """An operation could not be applied (unknown target, invalid result)."""


def parse_ops(raw: Any) -> list[Any]:
    """Validate untrusted operations (UI or AI). Unknown ``op`` values fail."""
    if not isinstance(raw, list) or not raw:
        raise PlanError("ops must be a non-empty list")
    if len(raw) > 100:
        raise PlanError("too many operations in one change (max 100)")
    return OPERATIONS_ADAPTER.validate_python(raw)


def _find(items: list[dict], key: str, value: str, what: str) -> dict:
    for item in items:
        if item.get(key) == value:
            return item
    raise PlanError(f"{what} '{value}' not found")


def _next_id(prefix: str, items: list[dict]) -> str:
    n = 0
    for item in items:
        m = re.fullmatch(rf"{prefix}_(\d+)", str(item.get("id", "")))
        if m:
            n = max(n, int(m.group(1)))
    return f"{prefix}_{n + 1}"


def apply_ops(plan: EditPlan, ops: list[Any]) -> EditPlan:
    """Return a new plan with ``ops`` applied; the input plan is untouched."""
    doc = copy.deepcopy(plan.model_dump(mode="python"))
    t = doc["tracks"]
    for op in ops:
        kind = op.op
        if kind in ("set_clip_range", "add_clip", "remove_clip", "set_clips"):
            track = _find(t["video"], "id", op.track_id, "video track")
            if kind == "set_clip_range":
                clip = _find(track["clips"], "id", op.clip_id, "clip")
                clip.update(source_in=op.source_in, source_out=op.source_out)
            elif kind == "set_clips":
                track["clips"] = [{"id": f"clip_{n}", "source_in": c.source_in, "source_out": c.source_out,
                                   "enabled": True} for n, c in enumerate(op.clips, 1)]
            elif kind == "add_clip":
                track["clips"].append({"id": _next_id("clip", track["clips"]), "source_in": op.source_in,
                                       "source_out": op.source_out, "enabled": True})
            else:
                clip = _find(track["clips"], "id", op.clip_id, "clip")
                track["clips"].remove(clip)
        elif kind in ("add_caption", "update_caption", "remove_caption", "set_caption_style", "replace_captions"):
            track = _find(t["captions"], "id", op.track_id, "caption track")
            if kind == "add_caption":
                track["items"].append({"id": _next_id("cap", track["items"]), "start": op.start,
                                       "end": op.end, "text": op.text})
                track["items"].sort(key=lambda c: (c["start"], c["id"]))
            elif kind == "update_caption":
                cap = _find(track["items"], "id", op.caption_id, "caption")
                for field in ("start", "end", "text"):
                    value = getattr(op, field)
                    if value is not None:
                        cap[field] = value
                track["items"].sort(key=lambda c: (c["start"], c["id"]))
            elif kind == "replace_captions":
                track["items"] = [{"id": f"cap_{n}", "start": c.start, "end": c.end, "text": c.text}
                                  for n, c in enumerate(sorted(op.items, key=lambda c: c.start), 1)]
            elif kind == "remove_caption":
                track["items"].remove(_find(track["items"], "id", op.caption_id, "caption"))
            else:
                for field in ("preset", "position", "size"):
                    value = getattr(op, field)
                    if value is not None:
                        track["style"][field] = value
        elif kind in ("add_title", "remove_motion"):
            track = _find(t["motion"], "id", op.track_id, "motion track")
            if kind == "add_title":
                track["items"].append({"id": _next_id("title", track["items"]), "type": "title",
                                       "text": op.text, "start": op.start, "end": op.end,
                                       "position": op.position})
            else:
                track["items"].remove(_find(track["items"], "id", op.item_id, "motion item"))
        elif kind == "set_audio":
            track = _find(t["audio"], "id", op.track_id, "audio track")
            for field in ("gain_db", "mute", "fade_in", "fade_out", "normalize"):
                value = getattr(op, field)
                if value is not None:
                    track[field] = value
        elif kind == "set_camera":
            track = _find(t["camera"], "id", op.track_id, "camera track")
            track["keyframes"] = sorted((k.model_dump() for k in op.keyframes), key=lambda k: k["time"])
        elif kind == "set_look":
            look = doc["look"]
            if op.preset is not None:
                look["preset"] = op.preset
                look.update(LOOK_PRESETS.get(op.preset, {}))
            explicit = False
            for field in ("exposure", "contrast", "saturation", "temperature", "sharpen"):
                value = getattr(op, field)
                if value is not None:
                    look[field] = value
                    explicit = True
            if explicit and op.preset is None:
                look["preset"] = "custom"
        elif kind == "set_watermark":
            doc["output"]["watermark"] = op.watermark.model_dump() if op.watermark else None
        elif kind == "set_output":
            for field in ("ratio", "resolution", "fit", "fps"):
                value = getattr(op, field)
                if value is not None:
                    doc["output"][field] = value
        else:  # pragma: no cover - the discriminated union makes this unreachable
            raise PlanError(f"operation '{kind}' is not allowed")
    try:
        return EditPlan.model_validate(doc)
    except ValueError as exc:
        raise PlanError(str(exc)) from exc


# --------------------------------------------------------------------------- history


class PlanVersion(Strict):
    version: int = Field(ge=1)
    created_at: float
    label: str = Field(max_length=200)
    ops: list[dict] = Field(default_factory=list)
    plan: EditPlan


class PlanHistory(Strict):
    """Linear version list with an undo/redo cursor.

    Applying a change after an undo discards the redo branch, as in any
    editor. Every version keeps its full plan so a render can name an exact
    version and undo never has to invert an operation.
    """

    versions: list[PlanVersion] = Field(min_length=1)
    cursor: int = Field(ge=0)

    @classmethod
    def start(cls, plan: EditPlan) -> "PlanHistory":
        return cls(versions=[PlanVersion(version=1, created_at=time.time(), label="Imported", plan=plan)], cursor=0)

    @property
    def current(self) -> PlanVersion:
        return self.versions[self.cursor]

    def get(self, version: int) -> PlanVersion:
        for v in self.versions:
            if v.version == version:
                return v
        raise PlanError(f"version {version} not found")

    def apply(self, ops: list[Any], label: str = "") -> PlanVersion:
        new_plan = apply_ops(self.current.plan, ops)
        new = PlanVersion(
            version=max(v.version for v in self.versions) + 1,
            created_at=time.time(),
            label=label or ", ".join(o.op for o in ops)[:200],
            ops=[o.model_dump(mode="json") for o in ops],
            plan=new_plan,
        )
        versions = self.versions[: self.cursor + 1] + [new]
        if len(versions) > MAX_HISTORY:
            versions = versions[-MAX_HISTORY:]
        self.versions = versions
        self.cursor = len(versions) - 1
        return new

    @property
    def can_undo(self) -> bool:
        return self.cursor > 0

    @property
    def can_redo(self) -> bool:
        return self.cursor < len(self.versions) - 1

    def undo(self) -> PlanVersion:
        if not self.can_undo:
            raise PlanError("nothing to undo")
        self.cursor -= 1
        return self.current

    def redo(self) -> PlanVersion:
        if not self.can_redo:
            raise PlanError("nothing to redo")
        self.cursor += 1
        return self.current
