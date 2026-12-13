import time

import pytest

from app.config import ConfigError, load_settings
from tests.conftest import PASSWORD


def test_config_refuses_weak_secrets(monkeypatch):
    monkeypatch.setenv("CLIPSTUDIO_PASSWORD", "short")
    monkeypatch.setenv("CLIPSTUDIO_SECRET_KEY", "x" * 40)
    monkeypatch.delenv("CLIPSTUDIO_DEV_INSECURE", raising=False)
    with pytest.raises(ConfigError):
        load_settings()
    monkeypatch.setenv("CLIPSTUDIO_PASSWORD", "long-enough-password")
    monkeypatch.setenv("CLIPSTUDIO_SECRET_KEY", "short")
    with pytest.raises(ConfigError):
        load_settings()


def test_health_is_public_and_api_is_not(client):
    assert client.get("/healthz").json() == {"status": "ok"}
    assert client.get("/readyz").status_code == 200
    assert client.post("/api/sessions").status_code == 401
    assert client.get("/").status_code == 200  # static shell loads; data needs sign-in


def test_no_registration_route(client):
    for path in ("/api/register", "/api/signup", "/api/users"):
        assert client.post(path, json={}).status_code in (404, 405)


def test_mutations_need_csrf_header(client):
    r = client.post("/api/login", json={"password": PASSWORD}, headers={"x-clipstudio": ""})
    assert r.status_code == 403


def test_login_rate_limited(client):
    for _ in range(5):
        assert client.post("/api/login", json={"password": "wrong"}).status_code == 401
    assert client.post("/api/login", json={"password": PASSWORD}).status_code == 429


def test_cookie_flags(client):
    r = client.post("/api/login", json={"password": PASSWORD})
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie


def test_session_ids_are_validated(authed):
    assert authed.get("/api/sessions/../../etc").status_code == 404
    assert authed.get("/api/sessions/" + "z" * 32).status_code == 404
    assert authed.get("/api/deliveries/" + "a" * 5).status_code == 404


def upload(client, sid, data: bytes, name="clip.mp4", parts=3):
    r = client.post(f"/api/sessions/{sid}/upload", json={"filename": name, "size": len(data)})
    if r.status_code != 200:
        return r
    step = -(-len(data) // parts)
    for off in range(0, len(data), step):
        r = client.put(f"/api/sessions/{sid}/upload?offset={off}", content=data[off:off + step])
        assert r.status_code == 200, r.text
    return client.post(f"/api/sessions/{sid}/upload/complete")


def test_upload_rejects_non_video(authed):
    sid = authed.post("/api/sessions").json()["id"]
    assert upload(authed, sid, b"not a video" * 100).status_code == 422
    assert upload(authed, sid, b"x", name="a.exe").status_code == 415
    too_big = authed.post(f"/api/sessions/{sid}/upload", json={"filename": "a.mp4", "size": 51 * 1024 * 1024})
    assert too_big.status_code == 413


def test_chunked_upload_resumes(authed, sample_video):
    data = sample_video.read_bytes()
    sid = authed.post("/api/sessions").json()["id"]
    start = authed.post(f"/api/sessions/{sid}/upload", json={"filename": "clip.mp4", "size": len(data)}).json()
    assert start["received"] == 0 and start["chunk_size"] <= 64 * 1024 * 1024
    half = len(data) // 2
    assert authed.put(f"/api/sessions/{sid}/upload?offset=0", content=data[:half]).json()["received"] == half
    # A retried or out-of-order chunk is refused with the real offset.
    r = authed.put(f"/api/sessions/{sid}/upload?offset=0", content=data[:half])
    assert r.status_code == 409 and r.json()["received"] == half
    # Not done yet.
    assert authed.post(f"/api/sessions/{sid}/upload/complete").status_code == 409
    # Page reload: starting again with the same file resumes at the offset.
    again = authed.post(f"/api/sessions/{sid}/upload", json={"filename": "clip.mp4", "size": len(data)}).json()
    assert again["received"] == half
    # Bytes past the declared size are refused and discarded.
    assert authed.put(f"/api/sessions/{sid}/upload?offset={half}", content=data[half:] + b"extra").status_code == 413
    assert authed.get(f"/api/sessions/{sid}/upload").json()["received"] == half
    authed.put(f"/api/sessions/{sid}/upload?offset={half}", content=data[half:])
    done = authed.post(f"/api/sessions/{sid}/upload/complete")
    assert done.status_code == 200 and done.json()["version"] == 1


def test_end_to_end_upload_trim_caption_render_download(authed, sample_video, settings):
    sid = authed.post("/api/sessions").json()["id"]
    r = upload(authed, sid, sample_video.read_bytes())
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["version"] == 1 and body["source"]["width"] == 640

    assert authed.get(f"/api/sessions/{sid}/source").status_code == 200

    r = authed.post(f"/api/sessions/{sid}/plan/ops", json={"base_version": 1, "ops": [
        {"op": "set_clip_range", "clip_id": "clip_1", "source_in": 0.5, "source_out": 2.5},
        {"op": "add_caption", "start": 0, "end": 1, "text": "First line"},
        {"op": "add_caption", "start": 1, "end": 2, "text": "Second line"},
        {"op": "set_output", "ratio": "1:1", "resolution": 480},
    ]})
    assert r.status_code == 200, r.text
    assert r.json()["version"] == 2 and r.json()["can_undo"]

    # Stale base version and forbidden ops are refused.
    assert authed.post(f"/api/sessions/{sid}/plan/ops",
                       json={"base_version": 1, "ops": [{"op": "set_output", "ratio": "16:9"}]}).status_code == 409
    assert authed.post(f"/api/sessions/{sid}/plan/ops",
                       json={"base_version": 2, "ops": [{"op": "exec", "cmd": "id"}]}).status_code == 422

    # Undo then redo.
    assert authed.post(f"/api/sessions/{sid}/plan/undo").json()["version"] == 1
    assert authed.post(f"/api/sessions/{sid}/plan/redo").json()["version"] == 2

    job = authed.post(f"/api/sessions/{sid}/render", json={"version": 2}).json()
    for _ in range(300):
        job = authed.get(f"/api/jobs/{job['id']}").json()
        if job["state"] in ("ready", "failed", "cancelled"):
            break
        time.sleep(0.1)
    assert job["state"] == "ready", job
    token = job["delivery"]["token"]
    assert job["delivery"]["state"] == "first_download_pending"

    # Session end must not delete the export.
    assert authed.delete(f"/api/sessions/{sid}").json() == {"deleted": True}
    assert authed.get(f"/api/sessions/{sid}").status_code == 404

    preview = authed.get(f"/api/deliveries/{token}/file?inline=1")
    assert preview.status_code == 200 and preview.content[4:8] == b"ftyp"
    assert authed.get(f"/api/deliveries/{token}").json()["first_download_at"] is None

    dl = authed.get(f"/api/deliveries/{token}/file")
    assert dl.status_code == 200 and "attachment" in dl.headers["content-disposition"]
    info = authed.get(f"/api/deliveries/{token}").json()
    assert info["state"] == "re_download_window"
    first = info["first_download_at"]
    authed.get(f"/api/deliveries/{token}/file")
    assert authed.get(f"/api/deliveries/{token}").json()["first_download_at"] == first  # window never resets
