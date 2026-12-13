"""Owner preferences: the only data that persists. Never media or transcripts.

Stored as one JSON file in the settings volume; GET returns it and PUT
replaces it, which doubles as backup and restore.
"""

from __future__ import annotations

import os
import secrets
from pathlib import Path
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from .discovery import DiscoveryOptions
from .editplan import CaptionStyle, Ratio, Watermark


class _P(BaseModel):
    model_config = ConfigDict(extra="forbid")


class OutputDefaults(_P):
    ratio: Ratio = "9:16"
    resolution: Literal[480, 720, 1080] = 1080
    fit: Literal["crop", "pad"] = "crop"
    fps: Literal[24, 25, 30] = 30


class Preferences(_P):
    version: Literal[1] = 1
    output: OutputDefaults = OutputDefaults()
    caption_style: CaptionStyle = CaptionStyle()
    watermark: Optional[Watermark] = None
    hook_title: bool = False  # the opening line is usually already in the captions
    discovery: DiscoveryOptions = DiscoveryOptions()
    language: Optional[str] = Field(default=None, pattern=r"^[a-z]{2,3}$")


class PrefStore:
    def __init__(self, settings_dir: Path):
        self.path = settings_dir / "preferences.json"
        settings_dir.mkdir(parents=True, exist_ok=True)

    def get(self) -> Preferences:
        if self.path.is_file():
            try:
                return Preferences.model_validate_json(self.path.read_text(encoding="utf-8"))
            except ValueError:
                pass  # a broken file falls back to defaults rather than blocking the app
        return Preferences()

    def put(self, prefs: Preferences) -> Preferences:
        tmp = self.path.with_name(f"preferences.{secrets.token_hex(3)}.tmp")
        tmp.write_text(prefs.model_dump_json(indent=2), encoding="utf-8")
        os.replace(tmp, self.path)
        return prefs
