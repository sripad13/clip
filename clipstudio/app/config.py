"""Environment configuration, validated at start-up.

The app refuses to start with a missing or weak password or secret, so a
fresh deployment can never come up open to the internet.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


class ConfigError(RuntimeError):
    pass


def _int(name: str, default: int, lo: int, hi: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be an integer") from exc
    if not lo <= value <= hi:
        raise ConfigError(f"{name} must be between {lo} and {hi}")
    return value


def _bool(name: str, default: bool) -> bool:
    raw = os.getenv(name, "").strip().lower()
    if not raw:
        return default
    return raw in ("1", "true", "yes", "on")


def _choice(name: str, default: str, allowed: tuple[str, ...]) -> str:
    raw = os.getenv(name, "").strip() or default
    if raw not in allowed:
        raise ConfigError(f"{name} must be one of {', '.join(allowed)}")
    return raw


@dataclass(frozen=True)
class Settings:
    password: str
    secret_key: str
    data_dir: Path
    settings_dir: Path
    cookie_secure: bool
    session_hours: int
    max_upload_mb: int
    max_source_seconds: int
    recovery_grace_seconds: int
    first_download_seconds: int
    redownload_seconds: int
    min_free_disk_mb: int
    render_threads: int
    max_queued_renders: int
    sweep_interval_seconds: int
    whisper_model: str
    models_dir: Path
    max_url_mb: int

    @property
    def sessions_dir(self) -> Path:
        return self.data_dir / "sessions"

    @property
    def deliveries_dir(self) -> Path:
        return self.data_dir / "deliveries"

    @property
    def work_dir(self) -> Path:
        return self.data_dir / "work"


def load_settings() -> Settings:
    insecure_dev = _bool("CLIPSTUDIO_DEV_INSECURE", False)
    password = os.getenv("CLIPSTUDIO_PASSWORD", "")
    secret = os.getenv("CLIPSTUDIO_SECRET_KEY", "")
    if not insecure_dev:
        if len(password) < 12:
            raise ConfigError("CLIPSTUDIO_PASSWORD must be set and at least 12 characters")
        if len(secret) < 32:
            raise ConfigError("CLIPSTUDIO_SECRET_KEY must be set and at least 32 characters "
                              "(generate one with: openssl rand -hex 32)")
    elif not password or not secret:
        raise ConfigError("CLIPSTUDIO_PASSWORD and CLIPSTUDIO_SECRET_KEY are required even in dev mode")

    data_dir = Path(os.getenv("CLIPSTUDIO_DATA_DIR", "/data/tmp")).resolve()
    settings_dir = Path(os.getenv("CLIPSTUDIO_SETTINGS_DIR", "/data/settings")).resolve()
    return Settings(
        password=password,
        secret_key=secret,
        data_dir=data_dir,
        settings_dir=settings_dir,
        cookie_secure=_bool("CLIPSTUDIO_COOKIE_SECURE", True),
        session_hours=_int("CLIPSTUDIO_LOGIN_HOURS", 12, 1, 24 * 30),
        max_upload_mb=_int("CLIPSTUDIO_MAX_UPLOAD_MB", 2048, 1, 20480),
        max_source_seconds=_int("CLIPSTUDIO_MAX_SOURCE_SECONDS", 7200, 1, 6 * 3600),
        recovery_grace_seconds=_int("CLIPSTUDIO_RECOVERY_GRACE_SECONDS", 300, 5, 3600),
        first_download_seconds=_int("CLIPSTUDIO_FIRST_DOWNLOAD_SECONDS", 600, 5, 86400),
        redownload_seconds=_int("CLIPSTUDIO_REDOWNLOAD_SECONDS", 600, 5, 86400),
        min_free_disk_mb=_int("CLIPSTUDIO_MIN_FREE_DISK_MB", 2048, 0, 1_000_000),
        render_threads=_int("CLIPSTUDIO_RENDER_THREADS", 2, 1, 16),
        max_queued_renders=_int("CLIPSTUDIO_MAX_QUEUED_RENDERS", 3, 1, 20),
        sweep_interval_seconds=_int("CLIPSTUDIO_SWEEP_INTERVAL_SECONDS", 30, 1, 3600),
        whisper_model=_choice("CLIPSTUDIO_WHISPER_MODEL", "base",
                              ("tiny", "tiny.en", "base", "base.en", "small", "small.en", "medium", "medium.en")),
        models_dir=Path(os.getenv("CLIPSTUDIO_MODELS_DIR", "/data/models")).resolve(),
        max_url_mb=_int("CLIPSTUDIO_MAX_URL_MB", 2048, 1, 20480),
    )
