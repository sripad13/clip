import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["CLIPSTUDIO_NO_AUTOAPP"] = "1"

PASSWORD = "correct-horse-battery"


@pytest.fixture(scope="session")
def sample_video(tmp_path_factory) -> Path:
    """A 6-second 640x360 test pattern with a tone, made by ffmpeg."""
    out = tmp_path_factory.mktemp("media") / "sample.mp4"
    subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
         "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30:duration=6",
         "-f", "lavfi", "-i", "sine=frequency=440:duration=6",
         "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(out)],
        check=True,
    )
    return out


@pytest.fixture()
def settings(tmp_path, monkeypatch):
    from app.config import load_settings

    monkeypatch.setenv("CLIPSTUDIO_PASSWORD", PASSWORD)
    monkeypatch.setenv("CLIPSTUDIO_SECRET_KEY", "x" * 40)
    monkeypatch.setenv("CLIPSTUDIO_DATA_DIR", str(tmp_path / "tmp"))
    monkeypatch.setenv("CLIPSTUDIO_SETTINGS_DIR", str(tmp_path / "settings"))
    monkeypatch.setenv("CLIPSTUDIO_COOKIE_SECURE", "false")
    monkeypatch.setenv("CLIPSTUDIO_MIN_FREE_DISK_MB", "0")
    monkeypatch.setenv("CLIPSTUDIO_MAX_UPLOAD_MB", "50")
    return load_settings()


@pytest.fixture()
def client(settings):
    from fastapi.testclient import TestClient

    from app.main import create_app

    with TestClient(create_app(settings), headers={"x-clipstudio": "1"}) as c:
        yield c


@pytest.fixture()
def authed(client):
    r = client.post("/api/login", json={"password": PASSWORD})
    assert r.status_code == 200, r.text
    return client
