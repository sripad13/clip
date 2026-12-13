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
    monkeypatch.setenv("CLIPSTUDIO_MODELS_DIR", str(tmp_path / "models"))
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


SCRIPT = [
    "Why do most people quit learning guitar in the first 3 months?",
    "Here is the truth nobody tells you.",
    "Um, it is not talent.",
    "It is the boring practice routine that kills the excitement.",
    "I was terrified the first time I played on stage.",
    "My hands were shaking and I honestly wanted to cry.",
    "But that fear taught me something amazing.",
    "So here is the method that fixed it.",
    "First, practice for only 15 minutes a day.",
    "Second, learn one song you love instead of scales.",
    "Third, record yourself every week and compare.",
    "That simple change took me from zero to playing 40 songs.",
]


def _srt_time(t):
    ms = int(round(t * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


@pytest.fixture(scope="session")
def speech(tmp_path_factory):
    """Talking test video (flite voice), its SRT, and a copy with embedded subtitles."""
    d = tmp_path_factory.mktemp("speech")
    parts, cues, t = [], [], 0.0
    for i, sentence in enumerate(SCRIPT):
        txt = d / f"s{i}.txt"
        txt.write_text(sentence)
        wav = d / f"s{i}.wav"
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
                        "-i", f"flite=textfile={txt}:voice=slt", "-af", "apad=pad_dur=0.35",
                        "-ar", "22050", str(wav)], check=True)
        dur = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of",
                                    "csv=p=0", str(wav)], capture_output=True, text=True).stdout)
        cues.append((t, t + dur - 0.3, sentence))
        parts.append(wav)
        t += dur
    listing = d / "list.txt"
    listing.write_text("".join(f"file '{p}'\n" for p in parts))
    audio = d / "speech.wav"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "concat", "-safe", "0",
                    "-i", str(listing), str(audio)], check=True)
    srt = d / "speech.srt"
    srt.write_text("\n".join(f"{n}\n{_srt_time(a)} --> {_srt_time(b)}\n{text}\n" for n, (a, b, text) in enumerate(cues, 1)))
    video = d / "talk.mp4"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
                    "-i", f"testsrc2=size=1280x720:rate=30:duration={t:.2f}", "-i", str(audio),
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
                    str(video)], check=True)
    embedded = d / "talk_subs.mp4"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(video), "-i", str(srt),
                    "-map", "0", "-map", "1", "-c", "copy", "-c:s", "mov_text", str(embedded)], check=True)
    return {"video": video, "srt": srt, "embedded": embedded, "duration": t, "cues": cues}


def upload(client, sid, data: bytes, name="clip.mp4", parts=3):
    r = client.post(f"/api/sessions/{sid}/upload", json={"filename": name, "size": len(data)})
    if r.status_code != 200:
        return r
    step = -(-len(data) // parts)
    for off in range(0, len(data), step):
        r = client.put(f"/api/sessions/{sid}/upload?offset={off}", content=data[off:off + step])
        assert r.status_code == 200, r.text
    return client.post(f"/api/sessions/{sid}/upload/complete")


def wait_job(client, job, seconds=120):
    import time
    for _ in range(int(seconds * 10)):
        job = client.get(f"/api/jobs/{job['id']}").json()
        if job["state"] in ("ready", "failed", "cancelled"):
            return job
        time.sleep(0.1)
    raise AssertionError(f"job did not finish: {job}")
