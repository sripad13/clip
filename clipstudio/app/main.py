"""ClipStudio API and static UI.

Run: uvicorn app.main:app --host 0.0.0.0 --port 8080
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError

from . import auth
from .config import Settings, load_settings
from .editplan import ALLOWED_OPS, PlanError, PlanHistory, SourceInfo, initial_plan, parse_ops
from .jobs import QueueFull, RenderQueue
from .media import MediaError, probe
from .render import ffmpeg_available
from .sessions import DeliveryStore, Gone, NotFound, SessionStore, free_disk_mb

log = logging.getLogger("clipstudio")
WEB_DIR = Path(__file__).resolve().parent.parent / "web"
ALLOWED_EXT = {".mp4", ".mov", ".m4v", ".webm", ".mkv"}
CSRF_HEADER = "x-clipstudio"


class LoginBody(BaseModel):
    password: str = Field(max_length=512)


class OpsBody(BaseModel):
    base_version: int
    ops: list[dict[str, Any]]
    label: str = Field(default="", max_length=200)


class RenderBody(BaseModel):
    version: int


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load_settings()
    for d in (settings.sessions_dir, settings.deliveries_dir, settings.work_dir, settings.settings_dir):
        d.mkdir(parents=True, exist_ok=True)
    sessions = SessionStore(settings.sessions_dir, settings.recovery_grace_seconds)
    deliveries = DeliveryStore(settings.deliveries_dir, settings.first_download_seconds, settings.redownload_seconds)
    renders = RenderQueue(settings.work_dir, settings.render_threads, settings.max_queued_renders,
                          deliver=lambda f, n, s: deliveries.add(f, n, s))
    limiter = auth.LoginLimiter()
    history_lock = threading.Lock()

    def sweep_once() -> None:
        sessions.sweep(busy=renders.session_busy)
        deliveries.sweep()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        sweep_once()  # restart recovery: drop abandoned sessions and expired exports
        renders.start()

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
            renders.stop()

    app = FastAPI(title="ClipStudio", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings, app.state.sessions, app.state.deliveries, app.state.renders = settings, sessions, deliveries, renders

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

    def require_auth(request: Request) -> None:
        if not auth.verify_token(settings.secret_key, request.cookies.get(auth.COOKIE_NAME)):
            raise HTTPException(status_code=401, detail="sign in required")

    def client_key(request: Request) -> str:
        return request.client.host if request.client else "unknown"

    def session_path(session_id: str) -> Path:
        try:
            return sessions.path(session_id)
        except NotFound:
            raise HTTPException(status_code=404, detail="session not found or expired")

    def load_history(sp: Path) -> PlanHistory:
        hp = sp / "history.json"
        if not hp.is_file():
            raise HTTPException(status_code=409, detail="upload a video first")
        return PlanHistory.model_validate_json(hp.read_text(encoding="utf-8"))

    def save_history(sp: Path, history: PlanHistory) -> None:
        tmp = sp / "history.json.tmp"
        tmp.write_text(history.model_dump_json(), encoding="utf-8")
        os.replace(tmp, sp / "history.json")

    def plan_payload(history: PlanHistory) -> dict[str, Any]:
        cur = history.current
        return {
            "version": cur.version, "label": cur.label, "plan": cur.plan.model_dump(mode="json"),
            "edit_duration": round(cur.plan.edit_duration(), 3),
            "can_undo": history.can_undo, "can_redo": history.can_redo,
            "versions": [{"version": v.version, "label": v.label, "created_at": v.created_at}
                         for v in history.versions],
        }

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
        return JSONResponse({"status": "ok" if ok else "degraded", "checks": checks}, status_code=200 if ok else 503)

    # ------------------------------------------------------------------ auth
    @app.post("/api/login")
    def login(body: LoginBody, request: Request, response: Response) -> dict[str, bool]:
        key = client_key(request)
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

    # ------------------------------------------------------------------ config for UI
    @app.get("/api/config", dependencies=[Depends(require_auth)])
    def ui_config() -> dict[str, Any]:
        return {
            "max_upload_mb": settings.max_upload_mb,
            "max_source_seconds": settings.max_source_seconds,
            "recovery_grace_seconds": settings.recovery_grace_seconds,
            "first_download_seconds": settings.first_download_seconds,
            "redownload_seconds": settings.redownload_seconds,
            "allowed_ops": ALLOWED_OPS,
        }

    # ------------------------------------------------------------------ sessions
    @app.post("/api/sessions", dependencies=[Depends(require_auth)])
    def create_session() -> dict[str, Any]:
        if free_disk_mb(settings.data_dir) < settings.min_free_disk_mb:
            raise HTTPException(status_code=507, detail="server disk is nearly full")
        meta = sessions.create()
        return sessions.status(meta["id"])

    @app.get("/api/sessions/{session_id}", dependencies=[Depends(require_auth)])
    def get_session(session_id: str) -> dict[str, Any]:
        sp = session_path(session_id)
        status = sessions.status(session_id)
        status["has_source"] = (sp / "history.json").is_file()
        return status

    @app.post("/api/sessions/{session_id}/heartbeat", dependencies=[Depends(require_auth)])
    def heartbeat(session_id: str) -> dict[str, Any]:
        session_path(session_id)
        sessions.heartbeat(session_id)
        return sessions.status(session_id)

    @app.delete("/api/sessions/{session_id}", dependencies=[Depends(require_auth)])
    def end_session(session_id: str) -> dict[str, bool]:
        renders.cancel_session(session_id)
        return {"deleted": sessions.end(session_id)}

    @app.put("/api/sessions/{session_id}/source", dependencies=[Depends(require_auth)])
    async def upload_source(session_id: str, request: Request) -> dict[str, Any]:
        sp = session_path(session_id)
        if (sp / "history.json").is_file():
            raise HTTPException(status_code=409, detail="this session already has a video; end it to start over")
        ext = Path(request.headers.get("x-filename", "video.mp4")).suffix.lower()
        if ext not in ALLOWED_EXT:
            raise HTTPException(status_code=415, detail=f"unsupported file type; use {', '.join(sorted(ALLOWED_EXT))}")
        limit = settings.max_upload_mb * 1024 * 1024
        declared = request.headers.get("content-length")
        if declared and declared.isdigit() and int(declared) > limit:
            raise HTTPException(status_code=413, detail=f"file is larger than {settings.max_upload_mb} MB")
        if free_disk_mb(settings.data_dir) - (int(declared or 0) >> 20) < settings.min_free_disk_mb:
            raise HTTPException(status_code=507, detail="server disk is nearly full")

        dest = sp / f"source{ext}"
        partial = sp / "upload.part"
        size = 0
        try:
            with open(partial, "wb") as fh:
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > limit:
                        raise HTTPException(status_code=413, detail=f"file is larger than {settings.max_upload_mb} MB")
                    fh.write(chunk)
            if size == 0:
                raise HTTPException(status_code=400, detail="empty upload")
            os.replace(partial, dest)
            info = await asyncio.to_thread(probe, dest, settings.max_source_seconds)
        except MediaError as exc:
            dest.unlink(missing_ok=True)
            raise HTTPException(status_code=422, detail=str(exc))
        finally:
            partial.unlink(missing_ok=True)

        source = SourceInfo(asset_id=session_id, duration=info["duration"], width=info["width"],
                            height=info["height"], has_audio=info["has_audio"])
        history = PlanHistory.start(initial_plan(source))
        with history_lock:
            save_history(sp, history)
        sessions.update(session_id, source_file=dest.name, source_size=size, source_codec=info["video_codec"])
        sessions.heartbeat(session_id)
        return {"source": source.model_dump(), **plan_payload(history)}

    @app.get("/api/sessions/{session_id}/source", dependencies=[Depends(require_auth)])
    def get_source(session_id: str) -> FileResponse:
        sp = session_path(session_id)
        name = sessions.meta(session_id).get("source_file")
        if not name or not re.fullmatch(r"source\.[a-z0-9]{2,4}", name) or not (sp / name).is_file():
            raise HTTPException(status_code=404, detail="no source uploaded")
        media = {".mp4": "video/mp4", ".m4v": "video/mp4", ".mov": "video/quicktime",
                 ".webm": "video/webm", ".mkv": "video/x-matroska"}[Path(name).suffix]
        return FileResponse(sp / name, media_type=media)

    # ------------------------------------------------------------------ edit plan
    @app.get("/api/sessions/{session_id}/plan", dependencies=[Depends(require_auth)])
    def get_plan(session_id: str) -> dict[str, Any]:
        return plan_payload(load_history(session_path(session_id)))

    @app.post("/api/sessions/{session_id}/plan/ops", dependencies=[Depends(require_auth)])
    def apply_plan_ops(session_id: str, body: OpsBody) -> dict[str, Any]:
        sp = session_path(session_id)
        with history_lock:
            history = load_history(sp)
            if body.base_version != history.current.version:
                raise HTTPException(status_code=409, detail="the plan changed; reload and try again")
            try:
                ops = parse_ops(body.ops)
                history.apply(ops, label=body.label)
            except ValidationError as exc:
                raise HTTPException(status_code=422, detail=_validation_message(exc))
            except PlanError as exc:
                raise HTTPException(status_code=422, detail=str(exc))
            save_history(sp, history)
        sessions.heartbeat(session_id)
        return plan_payload(history)

    @app.post("/api/sessions/{session_id}/plan/{action}", dependencies=[Depends(require_auth)])
    def undo_redo(session_id: str, action: str) -> dict[str, Any]:
        if action not in ("undo", "redo"):
            raise HTTPException(status_code=404, detail="unknown action")
        sp = session_path(session_id)
        with history_lock:
            history = load_history(sp)
            try:
                history.undo() if action == "undo" else history.redo()
            except PlanError as exc:
                raise HTTPException(status_code=409, detail=str(exc))
            save_history(sp, history)
        return plan_payload(history)

    # ------------------------------------------------------------------ render
    @app.post("/api/sessions/{session_id}/render", dependencies=[Depends(require_auth)])
    def render(session_id: str, body: RenderBody) -> dict[str, Any]:
        sp = session_path(session_id)
        if free_disk_mb(settings.data_dir) < settings.min_free_disk_mb:
            raise HTTPException(status_code=507, detail="server disk is nearly full")
        history = load_history(sp)
        try:
            version = history.get(body.version)
        except PlanError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        source = sp / sessions.meta(session_id)["source_file"]
        try:
            job = renders.submit(session_id, version.version, version.plan, source)
        except QueueFull as exc:
            raise HTTPException(status_code=429, detail=str(exc))
        return job.public()

    @app.get("/api/jobs/{job_id}", dependencies=[Depends(require_auth)])
    def get_job(job_id: str) -> dict[str, Any]:
        job = renders.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="job not found")
        return job.public()

    @app.post("/api/jobs/{job_id}/cancel", dependencies=[Depends(require_auth)])
    def cancel_job(job_id: str) -> dict[str, Any]:
        job = renders.cancel(job_id)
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
            return FileResponse(path, media_type="video/mp4")
        return FileResponse(path, media_type="video/mp4", filename=info["filename"])

    app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="web")
    return app


def _validation_message(exc: ValidationError) -> str:
    first = exc.errors()[0] if exc.errors() else {}
    where = ".".join(str(p) for p in first.get("loc", ()))
    return f"invalid operation at {where}: {first.get('msg', 'invalid')}"[:300]


def _lazy_app() -> FastAPI:
    logging.basicConfig(level=os.getenv("CLIPSTUDIO_LOG_LEVEL", "INFO"),
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    return create_app()


app = _lazy_app() if os.getenv("CLIPSTUDIO_NO_AUTOAPP") != "1" else None  # type: ignore[assignment]
