"""Render queue with exactly one heavy job at a time.

A single worker thread pulls jobs in order and runs ffmpeg with a bounded
thread count. Job state is in memory: after a restart, queued jobs are
gone and their sessions are swept normally (documented limitation for
milestone 1).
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

from .editplan import EditPlan
from .render import ASS_NAME, build_render, estimate_timeout

log = logging.getLogger("clipstudio.jobs")


class QueueFull(RuntimeError):
    pass


@dataclass
class Job:
    id: str
    session_id: str
    version: int
    plan: EditPlan
    source: Path
    state: str = "queued"  # queued | rendering | ready | failed | cancelled
    progress: float = 0.0
    error: Optional[str] = None
    delivery: Optional[dict[str, Any]] = None
    created_at: float = field(default_factory=time.time)
    started_at: Optional[float] = None
    finished_at: Optional[float] = None
    cancel_requested: bool = False
    _proc: Optional[subprocess.Popen] = None

    def public(self) -> dict[str, Any]:
        return {
            "id": self.id, "session_id": self.session_id, "version": self.version, "state": self.state,
            "progress": round(self.progress, 3), "error": self.error, "delivery": self.delivery,
            "created_at": self.created_at, "started_at": self.started_at, "finished_at": self.finished_at,
        }


class RenderQueue:
    def __init__(self, work_root: Path, threads: int, max_queued: int,
                 deliver: Callable[[Path, str, str], dict[str, Any]]):
        self.work_root = work_root
        self.threads = threads
        self.max_queued = max_queued
        self.deliver = deliver
        self.jobs: dict[str, Job] = {}
        self._q: "queue.Queue[Optional[str]]" = queue.Queue()
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        work_root.mkdir(parents=True, exist_ok=True)

    # ---- lifecycle
    def start(self) -> None:
        # Leftover work dirs belong to jobs that died with the last process.
        for entry in self.work_root.iterdir():
            shutil.rmtree(entry, ignore_errors=True)
        self._thread = threading.Thread(target=self._run, name="render-worker", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        with self._lock:
            for job in self.jobs.values():
                if job.state in ("queued", "rendering"):
                    job.cancel_requested = True
                    if job._proc and job._proc.poll() is None:
                        job._proc.terminate()
        self._q.put(None)

    # ---- api
    def submit(self, session_id: str, version: int, plan: EditPlan, source: Path) -> Job:
        with self._lock:
            pending = sum(1 for j in self.jobs.values() if j.state in ("queued", "rendering"))
            if pending >= self.max_queued:
                raise QueueFull(f"render queue is full ({self.max_queued} jobs)")
            job = Job(id=secrets.token_hex(12), session_id=session_id, version=version, plan=plan, source=source)
            self.jobs[job.id] = job
            # Keep the in-memory list bounded.
            finished = [j for j in self.jobs.values() if j.state in ("ready", "failed", "cancelled")]
            for old in sorted(finished, key=lambda j: j.created_at)[:-50]:
                self.jobs.pop(old.id, None)
        self._q.put(job.id)
        log.info("render queued job=%s", job.id)
        return job

    def get(self, job_id: str) -> Optional[Job]:
        return self.jobs.get(job_id)

    def cancel(self, job_id: str) -> Optional[Job]:
        with self._lock:
            job = self.jobs.get(job_id)
            if job and job.state in ("queued", "rendering"):
                job.cancel_requested = True
                if job.state == "queued":
                    job.state, job.finished_at = "cancelled", time.time()
                elif job._proc and job._proc.poll() is None:
                    job._proc.terminate()
            return job

    def session_busy(self, session_id: str) -> bool:
        return any(j.session_id == session_id and j.state in ("queued", "rendering") for j in self.jobs.values())

    def cancel_session(self, session_id: str) -> None:
        for job in list(self.jobs.values()):
            if job.session_id == session_id:
                self.cancel(job.id)

    # ---- worker
    def _run(self) -> None:
        while True:
            job_id = self._q.get()
            if job_id is None:
                return
            job = self.jobs.get(job_id)
            if job is None or job.cancel_requested or job.state != "queued":
                continue
            try:
                self._render(job)
            except Exception:  # noqa: BLE001 - keep the worker alive
                log.exception("render crashed job=%s", job.id)
                job.state, job.error, job.finished_at = "failed", "internal render error", time.time()

    def _render(self, job: Job) -> None:
        workdir = self.work_root / job.id
        workdir.mkdir(mode=0o700)
        try:
            spec = build_render(job.plan, job.source, output_name="out.mp4", threads=self.threads)
            if spec.ass_text is not None:
                (workdir / ASS_NAME).write_text(spec.ass_text, encoding="utf-8")
            job.state, job.started_at = "rendering", time.time()
            stderr_path = workdir / "ffmpeg.log"
            deadline = time.time() + estimate_timeout(spec.duration)
            with open(stderr_path, "wb") as err:
                proc = subprocess.Popen(spec.argv, cwd=workdir, stdout=subprocess.PIPE, stderr=err,
                                        stdin=subprocess.DEVNULL)
                job._proc = proc
                assert proc.stdout is not None
                for raw in proc.stdout:
                    line = raw.decode("ascii", "replace").strip()
                    if line.startswith("out_time_us=") or line.startswith("out_time_ms="):
                        try:
                            done = int(line.split("=", 1)[1]) / 1_000_000
                            job.progress = max(job.progress, min(0.99, done / spec.duration))
                        except ValueError:
                            pass
                    if time.time() > deadline:
                        proc.kill()
                        job.error = "render timed out"
                        break
                rc = proc.wait()
            if job.cancel_requested:
                job.state = "cancelled"
            elif rc != 0 or not (workdir / "out.mp4").is_file():
                tail = stderr_path.read_text(errors="replace")[-400:] if stderr_path.exists() else ""
                log.warning("render failed job=%s rc=%s %s", job.id, rc, tail.replace("\n", " | "))
                job.state, job.error = "failed", job.error or "ffmpeg failed (see server log)"
            else:
                name = f"clipstudio_v{job.version}_{job.id[:6]}.mp4"
                job.delivery = self.deliver(workdir / "out.mp4", name, job.session_id)
                job.progress, job.state = 1.0, "ready"
                log.info("render ready job=%s seconds=%.1f", job.id, time.time() - (job.started_at or time.time()))
        finally:
            job._proc = None
            job.finished_at = time.time()
            shutil.rmtree(workdir, ignore_errors=True)
