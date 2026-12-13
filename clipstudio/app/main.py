"""ClipStudio API and static UI.

Run: uvicorn app.main:app --host 0.0.0.0 --port 8080 --workers 1
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal, Optional

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError

from . import auth
from . import project as proj
from .config import Settings, load_settings
from .discovery import DiscoveryOptions
from .editplan import ALLOWED_OPS, EditPlan, PlanError, PlanHistory, SourceInfo, initial_plan, parse_ops
from .fetch import FetchError, check_url, download
from .jobs import Job, JobFailed, JobQueue, QueueFull
from .media import MediaError, probe
from .prefs import Preferences, PrefStore
from .render import ASS_NAME, build_render, ffmpeg_available
from .sessions import DeliveryStore, Gone, NotFound, SessionStore, free_disk_mb
from .tools import TOOL_ADAPTER, run_tool
from .transcript import MAX_SUBTITLE_BYTES, TranscriptError, from_subtitle_text, whisper_available

log = logging.getLogger("clipstudio")
WEB_DIR = Path(__file__).resolve().parent.parent / "web"
ALLOWED_EXT = {".mp4", ".mov", ".m4v", ".webm", ".mkv"}
CSRF_HEADER = "x-clipstudio"
UPLOAD_CHUNK = 16 * 1024 * 1024      # what the client is told to send
UPLOAD_CHUNK_MAX = 64 * 1024 * 1024  # hard cap per request, below proxy limits
MEDIA_TYPES = {".mp4": "video/mp4", ".m4v": "video/mp4", ".mov": "video/quicktime",
               ".webm": "video/webm", ".mkv": "video/x-matroska"}


class LoginBody(BaseModel):
    password: str = Field(max_length=512)


class UploadStartBody(BaseModel):
    filename: str = Field(min_length=1, max_length=255)
    size: int = Field(gt=0)


class ImportBody(BaseModel):
    url: str = Field(min_length=8, max_length=2048)


class OpsBody(BaseModel):
    base_version: int
    ops: list[dict[str, Any]]
    label: str = Field(default="", max_length=200)


class RenderBody(BaseModel):
    version: int


class ApprovedCandidate(BaseModel):
    id: str = Field(pattern=r"^cand_[0-9]{1,3}$")
    start: Optional[float] = Field(default=None, ge=0, allow_inf_nan=False)
    end: Optional[float] = Field(default=None, gt=0, allow_inf_nan=False)


class ApproveBody(BaseModel):
    candidates: list[ApprovedCandidate] = Field(min_length=1, max_length=10)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load_settings()
    for d in (settings.sessions_dir, settings.deliveries_dir, settings.work_dir, settings.settings_dir):
        d.mkdir(parents=True, exist_ok=True)
    sessions = SessionStore(settings.sessions_dir, settings.recovery_grace_seconds)
    deliveries = DeliveryStore(settings.deliveries_dir, settings.first_download_seconds, settings.redownload_seconds)
    jobs = JobQueue(settings.work_dir, settings.max_queued_renders)
    prefs = PrefStore(settings.settings_dir)
    limiter = auth.LoginLimiter()
    upload_lock = asyncio.Lock()
    lock = proj.history_lock()

    def deliver(file: Path, name: str, sid: str, media: str = "video/mp4") -> dict[str, Any]:
        return deliveries.add(file, name, sid, media)

    def sweep_once() -> None:
        sessions.sweep(busy=jobs.session_busy)
        deliveries.sweep()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        sweep_once()  # restart recovery: drop abandoned sessions and expired exports
        jobs.start()

        async def loop() -> None:
            while True:
                await asyncio.sleep(settings.sweep_interval_seconds)
                try:
                    await asyncio.to_thread(sweep_once)
                except Exception:  # noqa: BLE001
                    log.exception("sweep failed")

        task = asyncio.create_task(loop())
        try:
            yield
        finally:
            task.cancel()
            jobs.stop()

    app = FastAPI(title="ClipStudio", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings, app.state.sessions, app.state.deliveries, app.state.jobs = settings, sessions, deliveries, jobs

    @app.middleware("http")
    async def security(request: Request, call_next):
        if (request.url.path.startswith("/api/") and request.method not in ("GET", "HEAD", "OPTIONS")
                and request.headers.get(CSRF_HEADER) != "1"):
            return JSONResponse({"detail": "missing request header"}, status_code=403)
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; media-src 'self' blob:; img-src 'self' data: blob:; "
            "style-src 'self'; script-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'",
        )
        if request.url.path.startswith("/api/"):
            response.headers.setdefault("Cache-Control", "no-store")
        return response

    # ------------------------------------------------------------------ helpers
    def require_auth(request: Request) -> None:
        if not auth.verify_token(settings.secret_key, request.cookies.get(auth.COOKIE_NAME)):
            raise HTTPException(status_code=401, detail="sign in required")

    def session_path(sid: str) -> Path:
        try:
            return sessions.path(sid)
        except NotFound:
            raise HTTPException(status_code=404, detail="session not found or expired")

    def source_of(sid: str) -> tuple[Path, SourceInfo]:
        meta = sessions.meta(sid)
        name, info = meta.get("source_file"), meta.get("source")
        sp = session_path(sid)
        if not name or not info or not re.fullmatch(r"source\.[a-z0-9]{2,4}", name) or not (sp / name).is_file():
            raise HTTPException(status_code=409, detail="add a video to this session first")
        return sp / name, SourceInfo.model_validate(info)

    def history_of(sp: Path, pid: str) -> PlanHistory:
        try:
            return proj.load_history(sp, pid)
        except PlanError:
            raise HTTPException(status_code=404, detail="clip not found")

    def plan_payload(pid: str, history: PlanHistory) -> dict[str, Any]:
        cur = history.current
        return {
            "plan_id": pid, "version": cur.version, "label": cur.label, "plan": cur.plan.model_dump(mode="json"),
            "edit_duration": round(cur.plan.edit_duration(), 3),
            "can_undo": history.can_undo, "can_redo": history.can_redo,
            "versions": [{"version": v.version, "label": v.label, "created_at": v.created_at}
                         for v in history.versions],
        }

    def disk_guard(extra_mb: int = 0) -> None:
        if free_disk_mb(settings.data_dir) - extra_mb < settings.min_free_disk_mb:
            raise HTTPException(status_code=507, detail="server disk is nearly full")

    def submit(kind: str, sid: str, label: str, run) -> dict[str, Any]:
        try:
            return jobs.submit(kind, sid, label, run).public()
        except QueueFull as exc:
            raise HTTPException(status_code=429, detail=str(exc))

    def adopt_source(sid: str, sp: Path, dest: Path, size: int) -> dict[str, Any]:
        """Validate a new source file and start the session's first plan."""
        try:
            info = probe(dest, settings.max_source_seconds)
        except MediaError:
            dest.unlink(missing_ok=True)
            raise
        source = SourceInfo(asset_id=sid, duration=info["duration"], width=info["width"],
                            height=info["height"], has_audio=info["has_audio"])
        p = prefs.get()
        doc = initial_plan(source).model_dump()
        proj.apply_defaults(doc, {"output": p.output.model_dump(), "caption_style": p.caption_style.model_dump(),
                                  "watermark": p.watermark.model_dump() if p.watermark else None})
        with lock:
            pid = proj.create_plan(sp, EditPlan.model_validate(doc), "Full video")
        sessions.update(sid, upload=None, source_file=dest.name, source_size=size,
                        source_codec=info["video_codec"], source=source.model_dump())
        sessions.heartbeat(sid)
        return {"source": source.model_dump(), "plan_id": pid}

    def defaults_for_plans() -> dict[str, Any]:
        p = prefs.get()
        return {"output": p.output.model_dump(), "caption_style": p.caption_style.model_dump(),
                "watermark": p.watermark.model_dump() if p.watermark else None, "hook_title": p.hook_title}

    def plan_meta(sp: Path, pid: str) -> dict[str, Any]:
        for p in proj.list_plans(sp):
            if p["id"] == pid:
                return p
        return {}

    # ------------------------------------------------------------------ health
    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz")
    def readyz() -> Response:
        checks = {
            "ffmpeg": ffmpeg_available(),
            "data_dir_writable": os.access(settings.data_dir, os.W_OK),
            "disk_ok": free_disk_mb(settings.data_dir) >= settings.min_free_disk_mb,
        }
        ok = all(checks.values())
        return JSONResponse({"status": "ok" if ok else "degraded", "checks": checks,
                             "whisper_installed": whisper_available()}, status_code=200 if ok else 503)

    # ------------------------------------------------------------------ auth
    @app.post("/api/login")
    def login(body: LoginBody, request: Request, response: Response) -> dict[str, bool]:
        key = request.client.host if request.client else "unknown"
        if limiter.blocked(key):
            raise HTTPException(status_code=429, detail="too many attempts, try again later")
        if not auth.password_ok(body.password, settings.password):
            limiter.fail(key)
            raise HTTPException(status_code=401, detail="wrong password")
        limiter.reset(key)
        ttl = settings.session_hours * 3600
        response.set_cookie(auth.COOKIE_NAME, auth.issue_token(settings.secret_key, ttl), max_age=ttl,
                            httponly=True, secure=settings.cookie_secure, samesite="strict", path="/")
        return {"ok": True}

    @app.post("/api/logout")
    def logout(response: Response) -> dict[str, bool]:
        response.delete_cookie(auth.COOKIE_NAME, path="/")
        return {"ok": True}

    @app.get("/api/me")
    def me(request: Request) -> dict[str, Any]:
        return {"authenticated": auth.verify_token(settings.secret_key, request.cookies.get(auth.COOKIE_NAME))}

    @app.get("/api/config", dependencies=[Depends(require_auth)])
    def ui_config() -> dict[str, Any]:
        return {
            "max_upload_mb": settings.max_upload_mb, "max_url_mb": settings.max_url_mb,
            "max_source_seconds": settings.max_source_seconds,
            "recovery_grace_seconds": settings.recovery_grace_seconds,
            "first_download_seconds": settings.first_download_seconds,
            "redownload_seconds": settings.redownload_seconds,
            "allowed_ops": ALLOWED_OPS, "whisper_installed": whisper_available(),
            "whisper_model": settings.whisper_model,
        }

    # ------------------------------------------------------------------ preferences (persisted; backup = GET, restore = PUT)
    @app.get("/api/preferences", dependencies=[Depends(require_auth)])
    def get_prefs() -> dict[str, Any]:
        return prefs.get().model_dump(mode="json")

    @app.put("/api/preferences", dependencies=[Depends(require_auth)])
    def put_prefs(body: Preferences) -> dict[str, Any]:
        return prefs.put(body).model_dump(mode="json")

    # ------------------------------------------------------------------ sessions
    @app.post("/api/sessions", dependencies=[Depends(require_auth)])
    def create_session() -> dict[str, Any]:
        disk_guard()
        return sessions.status(sessions.create()["id"])

    @app.get("/api/sessions/{sid}", dependencies=[Depends(require_auth)])
    def get_session(sid: str) -> dict[str, Any]:
        sp = session_path(sid)
        status = sessions.status(sid)
        status["has_source"] = bool(status.get("source"))
        status["plans"] = proj.list_plans(sp) if status["has_source"] else []
        status["has_transcript"] = (sp / "transcript.json").is_file()
        status["has_candidates"] = (sp / "candidates.json").is_file()
        status["has_subtitles"] = (sp / "subtitles.txt").is_file()
        status["jobs"] = [j.public() for j in jobs.for_session(sid)]
        status.pop("upload", None)
        return status

    @app.post("/api/sessions/{sid}/heartbeat", dependencies=[Depends(require_auth)])
    def heartbeat(sid: str) -> dict[str, Any]:
        session_path(sid)
        sessions.heartbeat(sid)
        return sessions.status(sid)

    @app.delete("/api/sessions/{sid}", dependencies=[Depends(require_auth)])
    def end_session(sid: str) -> dict[str, bool]:
        jobs.cancel_session(sid)
        return {"deleted": sessions.end(sid)}

    # ------------------------------------------------------------------ upload (chunked, resumable)
    def upload_state(sid: str) -> dict[str, Any]:
        up = sessions.meta(sid).get("upload")
        if not up:
            raise HTTPException(status_code=409, detail="start the upload first")
        return up

    def no_source_yet(sid: str) -> None:
        if sessions.meta(sid).get("source"):
            raise HTTPException(status_code=409, detail="this session already has a video; end it to start over")

    @app.post("/api/sessions/{sid}/upload", dependencies=[Depends(require_auth)])
    def upload_start(sid: str, body: UploadStartBody) -> dict[str, Any]:
        sp = session_path(sid)
        no_source_yet(sid)
        ext = Path(body.filename).suffix.lower()
        if ext not in ALLOWED_EXT:
            raise HTTPException(status_code=415, detail=f"unsupported file type; use {', '.join(sorted(ALLOWED_EXT))}")
        if body.size > settings.max_upload_mb * 1024 * 1024:
            raise HTTPException(status_code=413, detail=f"file is larger than {settings.max_upload_mb} MB")
        partial = sp / "upload.part"
        current = sessions.meta(sid).get("upload")
        if current and current["size"] == body.size and current["name"] == body.filename[-80:] and partial.is_file():
            current["received"] = partial.stat().st_size
            sessions.update(sid, upload=current)
            return {**current, "chunk_size": UPLOAD_CHUNK}
        disk_guard(body.size >> 20)
        partial.write_bytes(b"")
        up = {"name": body.filename[-80:], "ext": ext, "size": body.size, "received": 0}
        sessions.update(sid, upload=up)
        sessions.heartbeat(sid)
        return {**up, "chunk_size": UPLOAD_CHUNK}

    @app.get("/api/sessions/{sid}/upload", dependencies=[Depends(require_auth)])
    def upload_status(sid: str) -> dict[str, Any]:
        sp = session_path(sid)
        up = upload_state(sid)
        partial = sp / "upload.part"
        up["received"] = partial.stat().st_size if partial.is_file() else 0
        return {**up, "chunk_size": UPLOAD_CHUNK}

    @app.put("/api/sessions/{sid}/upload", dependencies=[Depends(require_auth)])
    async def upload_chunk(sid: str, request: Request, offset: int) -> Any:
        sp = session_path(sid)
        up = upload_state(sid)
        partial = sp / "upload.part"
        async with upload_lock:
            have = partial.stat().st_size if partial.is_file() else 0
            if offset != have:
                return JSONResponse({"detail": "offset mismatch", "received": have}, status_code=409)
            written = 0
            with open(partial, "ab") as fh:
                try:
                    async for piece in request.stream():
                        written += len(piece)
                        if written > UPLOAD_CHUNK_MAX or have + written > up["size"]:
                            raise HTTPException(status_code=413, detail="chunk too large")
                        fh.write(piece)
                except HTTPException:
                    fh.truncate(have)
                    raise
        sessions.heartbeat(sid)
        return {"received": have + written, "size": up["size"]}

    @app.post("/api/sessions/{sid}/upload/complete", dependencies=[Depends(require_auth)])
    async def upload_complete(sid: str) -> dict[str, Any]:
        sp = session_path(sid)
        up = upload_state(sid)
        partial = sp / "upload.part"
        received = partial.stat().st_size if partial.is_file() else 0
        if received != up["size"] or received == 0:
            raise HTTPException(status_code=409, detail=f"upload incomplete ({received} of {up['size']} bytes)")
        dest = sp / f"source{up['ext']}"
        os.replace(partial, dest)
        try:
            result = await asyncio.to_thread(adopt_source, sid, sp, dest, received)
        except MediaError as exc:
            sessions.update(sid, upload=None)
            raise HTTPException(status_code=422, detail=str(exc))
        with lock:
            history = proj.load_history(sp, result["plan_id"])
        return {**result, **plan_payload(result["plan_id"], history)}

    # ------------------------------------------------------------------ URL import (SSRF-safe, runs as a job)
    @app.post("/api/sessions/{sid}/import", dependencies=[Depends(require_auth)])
    def import_url(sid: str, body: ImportBody) -> dict[str, Any]:
        sp = session_path(sid)
        no_source_yet(sid)
        disk_guard(settings.max_url_mb)
        try:
            check_url(body.url)
        except FetchError as exc:
            raise HTTPException(status_code=422, detail=str(exc))

        def run(job: Job) -> dict[str, Any]:
            assert job.workdir is not None
            job.set_stage("downloading", 0.01)
            tmp = job.workdir / "download.bin"

            def prog(got: int, total: Optional[int]) -> None:
                if total:
                    job.progress = max(job.progress, 0.9 * got / total)

            try:
                meta = download(body.url, tmp, settings.max_url_mb * 1024 * 1024, progress=prog,
                                should_stop=lambda: job.cancel_requested)
            except FetchError as exc:
                job.check_cancel()
                raise JobFailed(str(exc))
            ext = Path(meta["filename"]).suffix.lower()
            dest = sp / f"source{ext if ext in ALLOWED_EXT else '.mp4'}"
            os.replace(tmp, dest)
            job.set_stage("checking", 0.95)
            try:
                return adopt_source(sid, sp, dest, meta["bytes"])
            except MediaError as exc:
                raise JobFailed(str(exc))

        return submit("import", sid, "Import from link", run)

    @app.get("/api/sessions/{sid}/source", dependencies=[Depends(require_auth)])
    def get_source(sid: str) -> FileResponse:
        path, _info = source_of(sid)
        return FileResponse(path, media_type=MEDIA_TYPES.get(path.suffix, "application/octet-stream"))

    # ------------------------------------------------------------------ subtitles, transcript, discovery
    @app.put("/api/sessions/{sid}/subtitles", dependencies=[Depends(require_auth)])
    async def put_subtitles(sid: str, request: Request) -> dict[str, Any]:
        sp = session_path(sid)
        raw = b""
        async for piece in request.stream():
            raw += piece
            if len(raw) > MAX_SUBTITLE_BYTES:
                raise HTTPException(status_code=413, detail="subtitle file is larger than 5 MB")
        try:
            t = from_subtitle_text(raw.decode("utf-8", "replace"), "subtitle_upload")
        except TranscriptError as exc:
            raise HTTPException(status_code=422, detail=f"not a readable SRT or VTT file: {exc}")
        (sp / "subtitles.txt").write_bytes(raw)
        # A new subtitle file replaces any earlier transcript and candidates.
        proj.save_transcript(sp, t)
        (sp / "candidates.json").unlink(missing_ok=True)
        return {"words": len(t.words), "source": t.source}

    @app.get("/api/sessions/{sid}/transcript", dependencies=[Depends(require_auth)])
    def get_transcript(sid: str) -> dict[str, Any]:
        t = proj.load_transcript(session_path(sid))
        if t is None:
            raise HTTPException(status_code=404, detail="no transcript yet")
        return {"source": t.source, "timing": t.timing, "language": t.language, "words": len(t.words),
                "text": " ".join(w.t for w in t.words)[:200000]}

    @app.post("/api/sessions/{sid}/analyze", dependencies=[Depends(require_auth)])
    def analyze(sid: str, body: DiscoveryOptions) -> dict[str, Any]:
        sp = session_path(sid)
        source, info = source_of(sid)
        if body.max_seconds < body.min_seconds:
            raise HTTPException(status_code=422, detail="the longest clip length must be at least the shortest")
        disk_guard(int(info.duration * 32 / 1024) + 1)  # 16 kHz mono WAV is ~32 kB/s
        language = prefs.get().language

        def run(job: Job) -> dict[str, Any]:
            return proj.run_analysis(job, sp, source, info, body, settings.whisper_model, settings.models_dir,
                                     settings.render_threads, language)

        return submit("analyze", sid, f"Find clips ({body.mode})", run)

    @app.get("/api/sessions/{sid}/candidates", dependencies=[Depends(require_auth)])
    def get_candidates(sid: str) -> dict[str, Any]:
        data = proj.load_candidates(session_path(sid))
        if data is None:
            raise HTTPException(status_code=404, detail="no candidates yet")
        return data

    # ------------------------------------------------------------------ plans (one per approved clip)
    @app.get("/api/sessions/{sid}/plans", dependencies=[Depends(require_auth)])
    def get_plans(sid: str) -> list[dict[str, Any]]:
        return proj.list_plans(session_path(sid))

    @app.post("/api/sessions/{sid}/plans", dependencies=[Depends(require_auth)])
    def approve(sid: str, body: ApproveBody) -> list[dict[str, Any]]:
        """Explicit approval: only the candidates named here become editable clips."""
        sp = session_path(sid)
        _source, info = source_of(sid)
        data = proj.load_candidates(sp)
        if data is None:
            raise HTTPException(status_code=409, detail="find clips first")
        by_id = {c["id"]: c for c in data["candidates"]}
        transcript = proj.load_transcript(sp)
        defaults = defaults_for_plans()
        created = []
        for item in body.candidates:
            cand = by_id.get(item.id)
            if cand is None:
                raise HTTPException(status_code=404, detail=f"candidate {item.id} not found")
            cand = dict(cand)
            if item.start is not None:
                cand["start"] = item.start
            if item.end is not None:
                cand["end"] = item.end
            if not 0 <= cand["start"] < cand["end"] <= info.duration + 0.05 or cand["end"] - cand["start"] < 0.5:
                raise HTTPException(status_code=422, detail=f"{item.id}: start and end must be inside the video")
            try:
                plan = proj.plan_from_candidate(info, cand, transcript, defaults)
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=f"{item.id}: {exc}"[:300])
            label = f"{cand['hook'][:60]}" if cand.get("hook") else item.id
            with lock:
                pid = proj.create_plan(sp, plan, label, item.id)
            created.append({"id": pid, "label": label, "candidate_id": item.id})
        sessions.heartbeat(sid)
        return created

    @app.get("/api/sessions/{sid}/plans/{pid}", dependencies=[Depends(require_auth)])
    def get_plan(sid: str, pid: str) -> dict[str, Any]:
        sp = session_path(sid)
        out = plan_payload(pid, history_of(sp, pid))
        data = proj.load_candidates(sp) or {}
        cid = plan_meta(sp, pid).get("candidate_id")
        out["hook"] = next((c["hook"] for c in data.get("candidates", []) if c["id"] == cid), None)
        return out

    def apply_to_plan(sid: str, pid: str, base_version: int, raw_ops: list[dict[str, Any]], label: str) -> dict[str, Any]:
        sp = session_path(sid)
        with lock:
            history = history_of(sp, pid)
            if base_version != history.current.version:
                raise HTTPException(status_code=409, detail="the clip changed; reload and try again")
            try:
                history.apply(parse_ops(raw_ops), label=label)
            except ValidationError as exc:
                raise HTTPException(status_code=422, detail=_validation_message(exc))
            except PlanError as exc:
                raise HTTPException(status_code=422, detail=str(exc))
            proj.save_history(sp, pid, history)
        sessions.heartbeat(sid)
        return plan_payload(pid, history)

    @app.post("/api/sessions/{sid}/plans/{pid}/ops", dependencies=[Depends(require_auth)])
    def plan_ops(sid: str, pid: str, body: OpsBody) -> dict[str, Any]:
        return apply_to_plan(sid, pid, body.base_version, body.ops, body.label)

    @app.post("/api/sessions/{sid}/plans/{pid}/undo", dependencies=[Depends(require_auth)])
    def plan_undo(sid: str, pid: str) -> dict[str, Any]:
        return _undo_redo(sid, pid, "undo")

    @app.post("/api/sessions/{sid}/plans/{pid}/redo", dependencies=[Depends(require_auth)])
    def plan_redo(sid: str, pid: str) -> dict[str, Any]:
        return _undo_redo(sid, pid, "redo")

    def _undo_redo(sid: str, pid: str, action: str) -> dict[str, Any]:
        sp = session_path(sid)
        with lock:
            history = history_of(sp, pid)
            try:
                history.undo() if action == "undo" else history.redo()
            except PlanError as exc:
                raise HTTPException(status_code=409, detail=str(exc))
            proj.save_history(sp, pid, history)
        return plan_payload(pid, history)

    @app.post("/api/sessions/{sid}/plans/{pid}/auto-captions", dependencies=[Depends(require_auth)])
    def auto_captions(sid: str, pid: str, body: RenderBody) -> dict[str, Any]:
        sp = session_path(sid)
        t = proj.load_transcript(sp)
        if t is None:
            raise HTTPException(status_code=409, detail="no transcript yet: run Find clips or upload subtitles first")
        history = history_of(sp, pid)
        ops = proj.auto_caption_ops(history.current.plan, t)
        return apply_to_plan(sid, pid, body.version, [o.model_dump(mode="json") for o in ops], "Auto captions")

    @app.get("/api/sessions/{sid}/plans/{pid}/cut-suggestions", dependencies=[Depends(require_auth)])
    def cut_suggestions(sid: str, pid: str, min_pause: float = 0.7) -> dict[str, Any]:
        sp = session_path(sid)
        t = proj.load_transcript(sp)
        if t is None:
            raise HTTPException(status_code=409, detail="no transcript yet: run Find clips or upload subtitles first")
        history = history_of(sp, pid)
        out = proj.cut_suggestions(history.current.plan, t, min_pause=max(0.3, min(5.0, min_pause)))
        out["base_version"] = history.current.version
        return out

    @app.get("/api/sessions/{sid}/plans/{pid}/captions.{fmt}", dependencies=[Depends(require_auth)])
    def caption_file(sid: str, pid: str, fmt: Literal["srt", "vtt", "txt"]) -> PlainTextResponse:
        plan = history_of(session_path(sid), pid).current.plan
        media = {"srt": "application/x-subrip", "vtt": "text/vtt", "txt": "text/plain"}[fmt]
        return PlainTextResponse(proj.export_captions(plan, fmt), media_type=f"{media}; charset=utf-8",
                                 headers={"Content-Disposition": f'attachment; filename="captions_{pid}.{fmt}"'})

    @app.post("/api/sessions/{sid}/plans/{pid}/render", dependencies=[Depends(require_auth)])
    def render(sid: str, pid: str, body: RenderBody) -> dict[str, Any]:
        sp = session_path(sid)
        disk_guard()
        source, _info = source_of(sid)
        try:
            version = history_of(sp, pid).get(body.version)
        except PlanError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        plan = version.plan

        def run(job: Job) -> dict[str, Any]:
            assert job.workdir is not None
            spec = build_render(plan, source, output_name="out.mp4", threads=settings.render_threads)
            if spec.ass_text is not None:
                (job.workdir / ASS_NAME).write_text(spec.ass_text, encoding="utf-8")
            job.set_stage("rendering", 0.0)
            job.run_ffmpeg(spec.argv, job.workdir, spec.duration)
            out = job.workdir / "out.mp4"
            if not out.is_file():
                raise JobFailed("render produced no file")
            return {"delivery": deliver(out, f"clipstudio_{pid}_v{version.version}.mp4", sid), "plan_id": pid,
                    "version": version.version}

        return submit("render", sid, f"Render {pid} v{version.version}", run)

    # ------------------------------------------------------------------ tools
    @app.post("/api/sessions/{sid}/tools", dependencies=[Depends(require_auth)])
    def tool(sid: str, body: dict[str, Any]) -> dict[str, Any]:
        session_path(sid)
        source, info = source_of(sid)
        disk_guard()
        try:
            req = TOOL_ADAPTER.validate_python(body)
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=_validation_message(exc))

        def run(job: Job) -> dict[str, Any]:
            return run_tool(job, req, source, info.duration, info.has_audio, settings.render_threads, deliver)

        return submit("tool", sid, f"Tool: {req.tool}", run)

    # ------------------------------------------------------------------ jobs
    @app.get("/api/jobs/{job_id}", dependencies=[Depends(require_auth)])
    def get_job(job_id: str) -> dict[str, Any]:
        job = jobs.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="job not found")
        return job.public()

    @app.post("/api/jobs/{job_id}/cancel", dependencies=[Depends(require_auth)])
    def cancel_job(job_id: str) -> dict[str, Any]:
        job = jobs.cancel(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="job not found")
        return job.public()

    # ------------------------------------------------------------------ delivery
    @app.get("/api/deliveries/{token}", dependencies=[Depends(require_auth)])
    def delivery_info(token: str) -> dict[str, Any]:
        try:
            return deliveries.get(token)
        except NotFound:
            raise HTTPException(status_code=404, detail="export not found")
        except Gone:
            raise HTTPException(status_code=410, detail="export expired and was deleted")

    @app.get("/api/deliveries/{token}/file", dependencies=[Depends(require_auth)])
    def delivery_file(token: str, inline: int = 0) -> FileResponse:
        try:
            path, info = deliveries.open_for_download(token, count_as_download=not inline)
        except NotFound:
            raise HTTPException(status_code=404, detail="export not found")
        except Gone:
            raise HTTPException(status_code=410, detail="export expired and was deleted")
        if inline:
            return FileResponse(path, media_type=info["media_type"])
        return FileResponse(path, media_type=info["media_type"], filename=info["filename"])

    app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="web")
    return app


def _validation_message(exc: ValidationError) -> str:
    first = exc.errors()[0] if exc.errors() else {}
    where = ".".join(str(p) for p in first.get("loc", ()))
    return f"invalid request at {where}: {first.get('msg', 'invalid')}"[:300]


def _lazy_app() -> FastAPI:
    logging.basicConfig(level=os.getenv("CLIPSTUDIO_LOG_LEVEL", "INFO"),
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    return create_app()


app = _lazy_app() if os.getenv("CLIPSTUDIO_NO_AUTOAPP") != "1" else None  # type: ignore[assignment]
