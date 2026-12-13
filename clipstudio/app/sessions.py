"""Temporary session and delivery storage.

Layout under the data dir (all names generated server-side):

    sessions/<32 hex>/meta.json     state, heartbeat
    sessions/<32 hex>/source.<ext>  uploaded media
    sessions/<32 hex>/history.json  edit-plan versions
    deliveries/<token>/meta.json    delivery clock
    deliveries/<token>/<file>.mp4   finished export

Session: active -> (no heartbeat) recovery grace -> deleted.
Explicit end deletes at once. Delivery lives outside the session so an
export survives the session ending. Its clock: first download must start
within ``first_download_seconds`` of ``ready_at``; after the first download
starts, re-downloads are allowed for ``redownload_seconds`` and the window
never resets. Cleanup is idempotent and logs ids only, never media or text.
"""

from __future__ import annotations

import json
import logging
import os
import re
import secrets
import shutil
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

log = logging.getLogger("clipstudio.sessions")

SESSION_ID = re.compile(r"^[a-f0-9]{32}$")
DELIVERY_TOKEN = re.compile(r"^[A-Za-z0-9_-]{32}$")


class NotFound(LookupError):
    pass


class Gone(LookupError):
    pass


def _write_json(path: Path, data: dict[str, Any]) -> None:
    tmp = path.with_suffix(path.suffix + f".{secrets.token_hex(4)}.tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    os.replace(tmp, path)


def _read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _inside(root: Path, child: Path) -> Path:
    resolved = child.resolve()
    if resolved.parent != root.resolve():
        raise NotFound("invalid path")
    return resolved


def _remove(entry: Path) -> None:
    if entry.is_dir() and not entry.is_symlink():
        shutil.rmtree(entry, ignore_errors=True)
    else:
        entry.unlink(missing_ok=True)


def free_disk_mb(path: Path) -> int:
    usage = shutil.disk_usage(path)
    return usage.free // (1024 * 1024)


class SessionStore:
    def __init__(self, root: Path, grace_seconds: int, clock: Callable[[], float] = time.time):
        self.root = root
        self.grace = grace_seconds
        self.clock = clock
        self._lock = threading.RLock()
        root.mkdir(parents=True, exist_ok=True)

    def path(self, session_id: str) -> Path:
        if not SESSION_ID.fullmatch(session_id or ""):
            raise NotFound("session not found")
        p = _inside(self.root, self.root / session_id)
        if not (p / "meta.json").is_file():
            raise NotFound("session not found")
        return p

    def create(self) -> dict[str, Any]:
        with self._lock:
            sid = secrets.token_hex(16)
            p = self.root / sid
            p.mkdir(mode=0o700)
            now = self.clock()
            meta = {"id": sid, "created_at": now, "last_seen": now, "state": "active"}
            _write_json(p / "meta.json", meta)
            log.info("session created id=%s", sid)
            return meta

    def meta(self, session_id: str) -> dict[str, Any]:
        return _read_json(self.path(session_id) / "meta.json")

    def update(self, session_id: str, **fields: Any) -> dict[str, Any]:
        with self._lock:
            p = self.path(session_id)
            meta = _read_json(p / "meta.json")
            meta.update(fields)
            _write_json(p / "meta.json", meta)
            return meta

    def heartbeat(self, session_id: str) -> dict[str, Any]:
        return self.update(session_id, last_seen=self.clock(), state="active")

    def end(self, session_id: str) -> bool:
        with self._lock:
            try:
                p = self.path(session_id)
            except NotFound:
                return False
            shutil.rmtree(p, ignore_errors=True)
            log.info("session ended id=%s", session_id)
            return True

    def sweep(self, busy: Callable[[str], bool] = lambda _sid: False) -> list[str]:
        """Delete sessions whose heartbeat is older than the grace period.

        Sessions with a queued or running render are kept: a job continues
        after the browser closes. Directories without valid metadata (a crash
        mid-create) are removed too.
        """
        removed: list[str] = []
        now = self.clock()
        with self._lock:
            for entry in self.root.iterdir():
                if not (entry.is_dir() and SESSION_ID.fullmatch(entry.name)):
                    _remove(entry)
                    continue
                try:
                    meta = _read_json(entry / "meta.json")
                    stale = now - float(meta.get("last_seen", 0)) > self.grace
                except (OSError, ValueError):
                    stale = now - entry.stat().st_mtime > self.grace
                if stale and not busy(entry.name):
                    shutil.rmtree(entry, ignore_errors=True)
                    removed.append(entry.name)
                    log.info("session expired id=%s", entry.name)
        return removed

    def status(self, session_id: str) -> dict[str, Any]:
        meta = self.meta(session_id)
        return {**meta, "expires_if_idle_at": float(meta["last_seen"]) + self.grace}


class DeliveryStore:
    def __init__(self, root: Path, first_window: int, redownload_window: int,
                 clock: Callable[[], float] = time.time):
        self.root = root
        self.first_window = first_window
        self.redownload_window = redownload_window
        self.clock = clock
        self._lock = threading.RLock()
        root.mkdir(parents=True, exist_ok=True)

    def _dir(self, token: str) -> Path:
        if not DELIVERY_TOKEN.fullmatch(token or ""):
            raise NotFound("delivery not found")
        p = _inside(self.root, self.root / token)
        if not (p / "meta.json").is_file():
            raise NotFound("delivery not found")
        return p

    def add(self, file: Path, download_name: str, session_id: Optional[str] = None,
            media_type: str = "video/mp4") -> dict[str, Any]:
        with self._lock:
            token = secrets.token_urlsafe(24)
            p = self.root / token
            p.mkdir(mode=0o700)
            ext = file.suffix.lower() if re.fullmatch(r"\.[a-z0-9]{2,4}", file.suffix.lower()) else ".bin"
            dest = p / f"export{ext}"
            shutil.move(str(file), dest)
            now = self.clock()
            meta = {
                "token": token,
                "file": dest.name,
                "media_type": media_type,
                "filename": re.sub(r"[^A-Za-z0-9._-]", "_", download_name)[:80] or "clip.mp4",
                "size": dest.stat().st_size,
                "ready_at": now,
                "first_download_at": None,
                "session_id": session_id,
            }
            _write_json(p / "meta.json", meta)
            log.info("delivery ready token=%s…", token[:6])
            return self.describe(meta)

    def describe(self, meta: dict[str, Any]) -> dict[str, Any]:
        first = meta.get("first_download_at")
        if first is None:
            expires = meta["ready_at"] + self.first_window
            state = "first_download_pending"
        else:
            expires = first + self.redownload_window
            state = "re_download_window"
        if self.clock() >= expires:
            state = "expired"
        return {**{k: meta[k] for k in ("token", "filename", "size", "ready_at", "first_download_at")},
                "media_type": meta.get("media_type", "video/mp4"),
                "state": state, "expires_at": expires, "server_time": self.clock()}

    def get(self, token: str) -> dict[str, Any]:
        info = self.describe(_read_json(self._dir(token) / "meta.json"))
        if info["state"] == "expired":
            self.delete(token)
            raise Gone("delivery expired")
        return info

    def open_for_download(self, token: str, count_as_download: bool = True) -> tuple[Path, dict[str, Any]]:
        """Return the file path, starting the re-download window on the first real download."""
        with self._lock:
            info = self.get(token)
            p = self._dir(token)
            if count_as_download and info["first_download_at"] is None:
                meta = _read_json(p / "meta.json")
                meta["first_download_at"] = self.clock()
                _write_json(p / "meta.json", meta)
                info = self.describe(meta)
            name = _read_json(p / "meta.json").get("file", "export.mp4")
            if not re.fullmatch(r"export\.[a-z0-9]{2,4}", name):
                raise NotFound("delivery not found")
            return p / name, info

    def delete(self, token: str) -> None:
        with self._lock:
            if DELIVERY_TOKEN.fullmatch(token or ""):
                shutil.rmtree(self.root / token, ignore_errors=True)

    def sweep(self) -> list[str]:
        removed: list[str] = []
        with self._lock:
            for entry in self.root.iterdir():
                if not (entry.is_dir() and DELIVERY_TOKEN.fullmatch(entry.name)):
                    _remove(entry)
                    continue
                try:
                    expired = self.describe(_read_json(entry / "meta.json"))["state"] == "expired"
                except (OSError, ValueError, KeyError):
                    expired = True
                if expired:
                    shutil.rmtree(entry, ignore_errors=True)
                    removed.append(entry.name)
                    log.info("delivery expired token=%s…", entry.name[:6])
        return removed
