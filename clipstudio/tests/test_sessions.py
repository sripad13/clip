from pathlib import Path

import pytest

from app.sessions import DeliveryStore, Gone, NotFound, SessionStore


class Clock:
    def __init__(self):
        self.t = 1_000_000.0

    def __call__(self):
        return self.t


def test_session_grace_and_busy(tmp_path):
    clock = Clock()
    s = SessionStore(tmp_path / "s", grace_seconds=300, clock=clock)
    a, b = s.create()["id"], s.create()["id"]
    (tmp_path / "s" / "stray-dir").mkdir()
    clock.t += 299
    s.heartbeat(b)
    assert s.sweep() == []
    assert not (tmp_path / "s" / "stray-dir").exists()
    clock.t += 2
    assert s.sweep(busy=lambda sid: sid == a) == []  # a render keeps it alive
    assert s.sweep() == [a]
    with pytest.raises(NotFound):
        s.path(a)
    assert s.end(b) and not s.end(b)  # idempotent


def test_delivery_windows(tmp_path):
    clock = Clock()
    d = DeliveryStore(tmp_path / "d", first_window=600, redownload_window=600, clock=clock)

    def make() -> str:
        f = tmp_path / "x.mp4"
        f.write_bytes(b"data")
        return d.add(f, "clip.mp4")["token"]

    never = make()
    clock.t += 601
    assert d.sweep() == [never]

    tok = make()
    clock.t += 500
    _, info = d.open_for_download(tok)
    assert info["state"] == "re_download_window" and info["expires_at"] == clock.t + 600
    clock.t += 300
    d.open_for_download(tok)  # repeat download does not extend
    clock.t += 301
    with pytest.raises(Gone):
        d.get(tok)
    assert not (tmp_path / "d" / tok).exists()


def test_delivery_token_validation(tmp_path):
    d = DeliveryStore(tmp_path / "d", 600, 600)
    for bad in ("../../etc/passwd", "", "a" * 31):
        with pytest.raises(NotFound):
            d.get(bad)
