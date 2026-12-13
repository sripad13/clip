"""One queue for every heavy job, run strictly one at a time.

Job kinds: ``analyze`` (audio + transcript + candidates), ``render``,
``import`` (URL download) and ``tool`` (standalone FFmpeg utilities). Each
job carries a run function; the single worker thread calls it. Job state is
in memory: after a restart, queued jobs are gone and their sessions are
swept normally.
"""

from __future__ import annotations

import logging
import queue
import secrets
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

log = logging.getLogger("clipstudio.jobs")


class QueueFull(RuntimeError):
    pass


class JobCancelled(RuntimeError):
    pass


class JobFailed(RuntimeError):
    """Expected failure with a message that is safe to show the user."""


@dataclass
class Job:
    id: str
    kind: str
    session_id: str
    label: str
    run: Callable[["Job"], dict[str, Any]]
    state: str = "queued"  # queued | running | ready | failed | cancelled
    stage: str = ""
    progress: float = 0.0
    error: Optional[str] = None
    result: Optional[dict[str, Any]] = None
    created_at: float = field(default_factory=time.time)
    started_at: Optional[float] = None
    finished_at: Optional[float] = None
    cancel_requested: bool = False
    workdir: Optional[Path] = None
    _proc: Optional[subprocess.Popen] = None

    def public(self) -> dict[str, Any]:
        return {
            "id": self.id, "kind": self.kind, "session_id": self.session_id, "label": self.label,
            "state": self.state, "stage": self.stage, "progress": round(self.progress, 3),
            "error": self.error, "result": self.result, "created_at": self.created_at,
            "started_at": self.started_at, "finished_at": self.finished_at,
        }

    def set_stage(self, stage: str, progress: Optional[float] = None) -> None:
        self.check_cancel()
        self.stage = stage
        if progress is not None:
            self.progress = max(self.progress, progress)

    def check_cancel(self) -> None:
        if self.cancel_requested:
            raise JobCancelled()

    def run_ffmpeg(self, argv: list[str], cwd: Path, duration: float, span: tuple[float, float] = (0.0, 0.99),
                   timeout: Optional[float] = None) -> None:
        """Run an ffmpeg argv (with ``-progress pipe:1``), mapping its progress into ``span``."""
        self.check_cancel()
        timeout = timeout or max(600.0, duration * 10)
        deadline = time.time() + timeout
        log_path = cwd / f"ffmpeg_{secrets.token_hex(3)}.log"
        with open(log_path, "wb") as err:
            proc = subprocess.Popen(argv, cwd=cwd, stdout=subprocess.PIPE, stderr=err, stdin=subprocess.DEVNULL)
            self._proc = proc
            timed_out = False
            try:
                assert proc.stdout is not None
                for raw in proc.stdout:
                    line = raw.decode("ascii", "replace").strip()
                    if line.startswith(("out_time_us=", "out_time_ms=")) and duration > 0:
                        try:
                            done = int(line.split("=", 1)[1]) / 1_000_000
                            lo, hi = span
                            self.progress = max(self.progress, lo + (hi - lo) * min(1.0, done / duration))
                        except ValueError:
                            pass
                    if time.time() > deadline:
                        proc.kill()
                        timed_out = True
                        break
                rc = proc.wait()
            finally:
                self._proc = None
        if self.cancel_requested:
            raise JobCancelled()
        if timed_out:
            raise JobFailed("ffmpeg took too long and was stopped")
        if rc != 0:
            tail = log_path.read_text(errors="replace")[-400:].replace("\n", " | ")
            log.warning("ffmpeg failed job=%s rc=%s %s", self.id, rc, tail)
            raise JobFailed("ffmpeg failed (see server log)")


class JobQueue:
    def __init__(self, work_root: Path, max_queued: int):
        self.work_root = work_root
        self.max_queued = max_queued
        self.jobs: dict[str, Job] = {}
        self._q: "queue.Queue[Optional[str]]" = queue.Queue()
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        work_root.mkdir(parents=True, exist_ok=True)

    def start(self) -> None:
        for entry in self.work_root.iterdir():  # leftovers from a crashed process
            shutil.rmtree(entry, ignore_errors=True)
        self._thread = threading.Thread(target=self._loop, name="job-worker", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        with self._lock:
            for job in self.jobs.values():
                if job.state in ("queued", "running"):
                    job.cancel_requested = True
                    if job._proc and job._proc.poll() is None:
                        job._proc.terminate()
        self._q.put(None)

    def submit(self, kind: str, session_id: str, label: str, run: Callable[[Job], dict[str, Any]]) -> Job:
        with self._lock:
            pending = sum(1 for j in self.jobs.values() if j.state in ("queued", "running"))
            if pending >= self.max_queued:
                raise QueueFull(f"the job queue is full ({self.max_queued} jobs); wait for one to finish")
            job = Job(id=secrets.token_hex(12), kind=kind, session_id=session_id, label=label[:120], run=run)
            self.jobs[job.id] = job
            finished = [j for j in self.jobs.values() if j.state in ("ready", "failed", "cancelled")]
            for old in sorted(finished, key=lambda j: j.created_at)[:-50]:
                self.jobs.pop(old.id, None)
        self._q.put(job.id)
        log.info("job queued id=%s kind=%s", job.id, kind)
        return job

    def get(self, job_id: str) -> Optional[Job]:
        return self.jobs.get(job_id)

    def for_session(self, session_id: str) -> list[Job]:
        return sorted((j for j in self.jobs.values() if j.session_id == session_id), key=lambda j: j.created_at)

    def cancel(self, job_id: str) -> Optional[Job]:
        with self._lock:
            job = self.jobs.get(job_id)
            if job and job.state in ("queued", "running"):
                job.cancel_requested = True
                if job.state == "queued":
                    job.state, job.finished_at = "cancelled", time.time()
                elif job._proc and job._proc.poll() is None:
                    job._proc.terminate()
            return job

    def session_busy(self, session_id: str) -> bool:
        return any(j.session_id == session_id and j.state in ("queued", "running") for j in self.jobs.values())

    def cancel_session(self, session_id: str) -> None:
        for job in list(self.jobs.values()):
            if job.session_id == session_id:
                self.cancel(job.id)

    def _loop(self) -> None:
        while True:
            job_id = self._q.get()
            if job_id is None:
                return
            job = self.jobs.get(job_id)
            if job is None or job.cancel_requested or job.state != "queued":
                continue
            job.workdir = self.work_root / job.id
            job.workdir.mkdir(mode=0o700)
            job.state, job.started_at = "running", time.time()
            try:
                job.result = job.run(job)
                job.progress, job.state = 1.0, "ready"
                log.info("job ready id=%s kind=%s seconds=%.1f", job.id, job.kind, time.time() - job.started_at)
            except JobCancelled:
                job.state = "cancelled"
            except JobFailed as exc:
                job.state, job.error = "failed", str(exc)[:300]
            except Exception:  # noqa: BLE001 - keep the worker alive
                log.exception("job crashed id=%s kind=%s", job.id, job.kind)
                job.state, job.error = "failed", "internal error (see server log)"
            finally:
                job.finished_at = time.time()
                shutil.rmtree(job.workdir, ignore_errors=True)
