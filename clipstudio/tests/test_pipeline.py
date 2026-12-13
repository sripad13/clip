import http.server
import subprocess
import threading

import pytest

from app import project as proj
from app.discovery import DiscoveryOptions, discover, sentences
from app.editplan import EditPlan, SourceInfo, apply_ops, initial_plan, parse_ops
from app.fetch import FetchError, check_url, download, ip_is_public
from app.transcript import Transcript, Word, embedded_subtitles, from_subtitle_text, parse_subtitles
from tests.conftest import SCRIPT, upload, wait_job

# --------------------------------------------------------------------------- transcripts

VTT = """WEBVTT

00:00:01.000 --> 00:00:03.500 align:start
<v Speaker>Hello <b>world</b> &amp; friends</v>

00:00:04.000 --> 00:00:06.000
Second line.
"""


def test_parse_vtt_and_srt():
    cues = parse_subtitles(VTT)
    assert [c.text for c in cues] == ["Hello world & friends", "Second line."]
    assert cues[0].start == 1.0 and cues[0].end == 3.5
    t = from_subtitle_text("1\r\n00:00:00,500 --> 00:00:02,000\r\nOne two\r\n", "subtitle_upload")
    assert [w.t for w in t.words] == ["One", "two"] and t.timing == "estimated"
    assert t.words[0].s == 0.5 and t.words[-1].e == pytest.approx(2.0, abs=0.01)


def test_embedded_subtitles(speech):
    t = embedded_subtitles(speech["embedded"])
    assert t is not None and t.source == "embedded_subtitles"
    assert " ".join(w.t for w in t.words).startswith("Why do most people quit")
    assert embedded_subtitles(speech["video"]) is None


# --------------------------------------------------------------------------- discovery

def _transcript_from_script(gap=0.4, wps=2.8) -> Transcript:
    words, t = [], 0.0
    for sentence in SCRIPT:
        for tok in sentence.split():
            d = 1 / wps
            words.append(Word(t=tok, s=round(t, 3), e=round(t + d * 0.9, 3)))
            t += d
        t += gap
    return Transcript(source="subtitle_upload", timing="estimated", words=words)


def test_sentences_split_on_punctuation():
    s = sentences(_transcript_from_script().words)
    assert len(s) == len(SCRIPT) and s[0].text == SCRIPT[0]


def test_discovery_is_grounded_and_non_overlapping():
    t = _transcript_from_script()
    text = " ".join(w.t for w in t.words)
    cands = discover(t, DiscoveryOptions(count=3, min_seconds=6, max_seconds=15))
    assert 1 <= len(cands) <= 3
    spans = sorted((c.start, c.end) for c in cands)
    assert all(a[1] <= b[0] for a, b in zip(spans, spans[1:]))
    for c in cands:
        assert c.text in text and c.hook in c.text  # nothing invented
        assert set(c.breakdown) == {"hook", "standalone", "interesting", "emotion", "context", "potential"}
        assert 0 <= c.score <= 100 and c.reasons
        for r in c.reasons:  # quoted evidence must come from the transcript
            if "“" in r:
                assert r.split("“")[1].rstrip("”…").split("…")[0] in text
    assert cands == discover(t, DiscoveryOptions(count=3, min_seconds=6, max_seconds=15))  # deterministic


def test_discovery_modes_and_context_warning():
    t = _transcript_from_script()
    best = discover(t, DiscoveryOptions(count=1, min_seconds=5, max_seconds=12))[0]
    assert best.hook.startswith("Why do most people quit")  # a question with a number opens best
    emo = discover(t, DiscoveryOptions(count=1, mode="emotional", min_seconds=5, max_seconds=10))[0]
    assert "terrified" in emo.text or "cry" in emo.text
    info = discover(t, DiscoveryOptions(count=1, mode="custom", brief="practice routine songs",
                                        min_seconds=5, max_seconds=12))[0]
    assert any("Matches your brief" in r for r in info.reasons)
    from app.discovery import score_window
    sents = sentences(t.words)
    i = next(n for n, s in enumerate(sents) if s.text.startswith("But "))
    factors, _reasons, warnings = score_window(sents[i:i + 2], DiscoveryOptions(), set())
    assert any("Starts with “But”" in w for w in warnings) and factors["context"] < 0.7
    _, _, clean = score_window(sents[0:2], DiscoveryOptions(), set())
    assert not any("Starts with" in w for w in clean)


# --------------------------------------------------------------------------- project helpers

SRC = SourceInfo(asset_id="d" * 32, duration=60.0, width=1920, height=1080, has_audio=True)


def test_auto_captions_follow_clip_order():
    t = _transcript_from_script()
    plan = apply_ops(initial_plan(SRC), parse_ops([{"op": "set_clips", "clips": [
        {"source_in": 10, "source_out": 14}, {"source_in": 2, "source_out": 5}]}]))
    items = proj.captions_from_transcript(t.words, plan.enabled_clips())
    assert items and items[0].start < 0.6 and all(len(i.text) <= 40 for i in items)
    assert all(a.start <= b.start for a, b in zip(items, items[1:]))
    assert items[-1].end <= plan.edit_duration() + 0.01
    p2 = apply_ops(plan, proj.auto_caption_ops(plan, t))
    assert len(p2.tracks.captions[0].items) == len(items)


def test_cut_suggestions_remove_pauses_and_fillers_and_remap_captions():
    words = [Word(t="Hello", s=0, e=0.4), Word(t="there.", s=0.45, e=0.9),
             Word(t="Um,", s=2.5, e=2.8), Word(t="this", s=2.9, e=3.1), Word(t="works.", s=3.15, e=3.6)]
    t = Transcript(source="whisper", timing="word", words=words)
    src = SourceInfo(asset_id="e" * 32, duration=5.0, width=1280, height=720, has_audio=True)
    plan = apply_ops(initial_plan(src, default_length=4.0), parse_ops([
        {"op": "add_caption", "start": 2.9, "end": 3.5, "text": "this works"}]))
    out = proj.cut_suggestions(plan, t)
    kinds = sorted(s["type"] for s in out["suggestions"])
    assert kinds == ["filler", "pause"] and out["seconds_saved"] > 1.5
    new = apply_ops(plan, parse_ops(out["ops"]))
    assert new.edit_duration() < plan.edit_duration() - 1.5
    cap = new.tracks.captions[0].items[0]
    assert cap.text == "this works" and cap.start < 1.5  # moved earlier with the cut


def test_caption_export_formats():
    plan = apply_ops(initial_plan(SRC), parse_ops([{"op": "add_caption", "start": 1, "end": 2.5, "text": "Hi"}]))
    assert proj.export_captions(plan, "srt") == "1\n00:00:01,000 --> 00:00:02,500\nHi\n"
    assert proj.export_captions(plan, "vtt").startswith("WEBVTT\n\n00:00:01.000 --> 00:00:02.500\nHi")
    assert proj.export_captions(plan, "txt") == "Hi\n"


def test_look_watermark_ops_render_filters():
    from app.render import build_render
    plan = apply_ops(initial_plan(SRC), parse_ops([
        {"op": "set_look", "preset": "warm"}, {"op": "set_look", "saturation": 1.4},
        {"op": "set_watermark", "watermark": {"text": "@me", "position": "top_right"}},
        {"op": "set_audio", "normalize": True}, {"op": "set_output", "ratio": "1.91:1", "resolution": 720}]))
    assert plan.look.preset == "custom" and plan.look.temperature == 0.35 and plan.look.saturation == 1.4
    spec = build_render(plan, "/x/s.mp4")
    joined = " ".join(spec.argv)
    assert "colortemperature=temperature=5450" in joined and "saturation=1.400" in joined
    assert "loudnorm" in joined and (spec.width, spec.height) == (1374, 720)
    assert "@me" in spec.ass_text and "@me" not in joined


# --------------------------------------------------------------------------- SSRF guard

@pytest.mark.parametrize("url", [
    "file:///etc/passwd", "ftp://example.com/a.mp4", "http://user:pw@example.com/a.mp4",
    "http://example.com:8080/a.mp4", "http://example.com:22/", "gopher://x", "http:///nohost",
])
def test_check_url_rejects(url):
    with pytest.raises(FetchError):
        check_url(url)


@pytest.mark.parametrize("ip", ["127.0.0.1", "10.1.2.3", "172.16.0.1", "192.168.1.1", "169.254.169.254",
                                "100.64.0.1", "0.0.0.0", "::1", "fe80::1", "::ffff:127.0.0.1", "224.0.0.1",
                                "fd00::1", "198.18.0.1"])
def test_private_ips_blocked(ip):
    assert not ip_is_public(ip)


def test_public_ip_allowed():
    assert ip_is_public("93.184.216.34") and ip_is_public("2606:4700::1111")


@pytest.mark.parametrize("url", ["http://localhost/a.mp4", "http://127.0.0.1/a.mp4", "http://169.254.169.254/",
                                 "http://[::1]/a.mp4", "http://2130706433/a.mp4", "http://0x7f000001/a.mp4"])
def test_download_blocks_loopback_and_metadata(tmp_path, url):
    with pytest.raises(FetchError):
        download(url, tmp_path / "x", 1024)


class _Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path == "/redirect-to-metadata":
            self.send_response(302)
            self.send_header("Location", "http://169.254.169.254/latest/meta-data/")
            self.end_headers()
        elif self.path == "/page":
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<html></html>")
        else:
            body = b"\x00" * 5000
            self.send_response(200)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)


@pytest.fixture()
def local_server():
    srv = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv
    srv.shutdown()


def test_redirect_target_is_revalidated(tmp_path, local_server, monkeypatch):
    # Treat this one loopback test server as "public" and nothing else, port 80 rules aside.
    import app.fetch as f
    monkeypatch.setattr(f, "ALLOWED_PORTS", {local_server.server_port, 80})
    only_test = lambda ip: ip == "127.0.0.1"  # noqa: E731
    base = f"http://127.0.0.1:{local_server.server_port}"
    assert download(base + "/ok.mp4", tmp_path / "a", 10_000, allow_ip=only_test)["bytes"] == 5000
    with pytest.raises(FetchError, match="private or reserved"):
        download(base + "/redirect-to-metadata", tmp_path / "b", 10_000, allow_ip=only_test)
    with pytest.raises(FetchError, match="not a video"):
        download(base + "/page", tmp_path / "c", 10_000, allow_ip=only_test)
    with pytest.raises(FetchError, match="larger than"):
        download(base + "/ok.mp4", tmp_path / "d", 1000, allow_ip=only_test)


def test_import_endpoint_rejects_private_targets(authed):
    sid = authed.post("/api/sessions").json()["id"]
    r = authed.post(f"/api/sessions/{sid}/import", json={"url": "http://169.254.169.254/latest"})
    job = wait_job(authed, r.json())
    assert job["state"] == "failed" and "blocked" in job["error"]
    r = authed.post(f"/api/sessions/{sid}/import", json={"url": "file:///etc/passwd"})
    assert r.status_code == 422


# --------------------------------------------------------------------------- API flows

def test_analyze_with_uploaded_srt_then_approve_and_render(authed, speech):
    sid = authed.post("/api/sessions").json()["id"]
    assert upload(authed, sid, speech["video"].read_bytes()).status_code == 200
    r = authed.put(f"/api/sessions/{sid}/subtitles", content=speech["srt"].read_bytes())
    assert r.status_code == 200 and r.json()["source"] == "subtitle_upload"
    job = wait_job(authed, authed.post(f"/api/sessions/{sid}/analyze",
                                       json={"count": 4, "min_seconds": 6, "max_seconds": 14}).json())
    assert job["state"] == "ready", job
    data = authed.get(f"/api/sessions/{sid}/candidates").json()
    cands = data["candidates"]
    assert 1 <= len(cands) <= 4 and data["transcript_source"] == "subtitle_upload"
    # Nothing is rendered or turned into a clip until approved.
    assert [p["id"] for p in authed.get(f"/api/sessions/{sid}/plans").json()] == ["p1"]
    first = cands[0]
    made = authed.post(f"/api/sessions/{sid}/plans", json={"candidates": [
        {"id": first["id"], "start": first["start"], "end": min(first["end"], first["start"] + 6)}]}).json()
    pid = made[0]["id"]
    plan = authed.get(f"/api/sessions/{sid}/plans/{pid}").json()["plan"]
    assert plan["tracks"]["captions"][0]["items"], "auto captions from the transcript"
    assert plan["tracks"]["motion"][0]["items"] == []  # title off by default: captions already say it
    assert authed.get(f"/api/sessions/{sid}/plans/{pid}").json()["hook"] == first["hook"]
    srt = authed.get(f"/api/sessions/{sid}/plans/{pid}/captions.srt")
    assert srt.status_code == 200 and " --> " in srt.text
    cut = authed.get(f"/api/sessions/{sid}/plans/{pid}/cut-suggestions").json()
    assert "suggestions" in cut and "ops" in cut
    job = wait_job(authed, authed.post(f"/api/sessions/{sid}/plans/{pid}/render", json={"version": 1}).json())
    assert job["state"] == "ready", job
    # Bad approvals are refused.
    assert authed.post(f"/api/sessions/{sid}/plans", json={"candidates": [{"id": "cand_99"}]}).status_code == 404
    assert authed.post(f"/api/sessions/{sid}/plans", json={"candidates": [
        {"id": first["id"], "start": 0, "end": 99999}]}).status_code == 422


def test_analyze_uses_embedded_subtitles(authed, speech):
    sid = authed.post("/api/sessions").json()["id"]
    assert upload(authed, sid, speech["embedded"].read_bytes()).status_code == 200
    job = wait_job(authed, authed.post(f"/api/sessions/{sid}/analyze",
                                       json={"count": 3, "min_seconds": 6, "max_seconds": 14}).json())
    assert job["state"] == "ready", job
    assert job["result"]["transcript_source"] == "embedded_subtitles"


def test_analyze_falls_back_to_whisper(authed, speech, monkeypatch):
    calls = {}

    def fake_whisper(audio, model_name, model_dir, threads, language=None, **kw):
        calls["audio_exists"] = audio.is_file()
        calls["model"] = model_name
        return _transcript_from_script().model_copy(update={"source": "whisper", "timing": "word"})

    monkeypatch.setattr(proj, "transcribe_whisper", fake_whisper)
    sid = authed.post("/api/sessions").json()["id"]
    assert upload(authed, sid, speech["video"].read_bytes()).status_code == 200
    job = wait_job(authed, authed.post(f"/api/sessions/{sid}/analyze",
                                       json={"count": 2, "min_seconds": 6, "max_seconds": 12}).json())
    assert job["state"] == "ready", job
    assert calls == {"audio_exists": True, "model": "base"}
    # Second run reuses the stored transcript: Whisper is not called again.
    calls.clear()
    job = wait_job(authed, authed.post(f"/api/sessions/{sid}/analyze",
                                       json={"count": 2, "mode": "informative", "min_seconds": 6,
                                             "max_seconds": 12}).json())
    assert job["state"] == "ready" and calls == {}


def test_whisper_missing_model_fails_clearly(authed, speech, monkeypatch):
    from app.transcript import TranscriptError

    def broken(*a, **kw):
        raise TranscriptError("could not load Whisper model 'base': offline")

    monkeypatch.setattr(proj, "transcribe_whisper", broken)
    sid = authed.post("/api/sessions").json()["id"]
    upload(authed, sid, speech["video"].read_bytes())
    job = wait_job(authed, authed.post(f"/api/sessions/{sid}/analyze", json={}).json())
    assert job["state"] == "failed" and "transcription failed" in job["error"]


def test_tools(authed, speech):
    sid = authed.post("/api/sessions").json()["id"]
    upload(authed, sid, speech["video"].read_bytes())
    job = wait_job(authed, authed.post(f"/api/sessions/{sid}/tools", json={"tool": "compress_target",
                                                                            "target_mb": 2}).json(), 180)
    assert job["state"] == "ready", job
    assert job["result"]["within_target"] and job["result"]["actual_mb"] <= 2
    for req, mime in (({"tool": "extract_audio", "format": "mp3"}, "audio/mpeg"),
                      ({"tool": "frame", "time": 2.5}, "image/jpeg"), ({"tool": "mute"}, "video/mp4")):
        job = wait_job(authed, authed.post(f"/api/sessions/{sid}/tools", json=req).json())
        assert job["state"] == "ready", job
        token = job["result"]["delivery"]["token"]
        f = authed.get(f"/api/deliveries/{token}/file")
        assert f.status_code == 200 and f.headers["content-type"].startswith(mime)
    assert authed.post(f"/api/sessions/{sid}/tools", json={"tool": "shell", "cmd": "id"}).status_code == 422
    small = wait_job(authed, authed.post(f"/api/sessions/{sid}/tools", json={"tool": "compress_target",
                                                                              "target_mb": 1}).json())
    assert small["state"] == "failed" and "try at least 2 MB" in small["error"]
    tiny = wait_job(authed, authed.post(f"/api/sessions/{sid}/tools", json={"tool": "frame", "time": 9999}).json())
    assert tiny["state"] == "failed"


def test_preferences_roundtrip_and_used_for_new_clips(authed, speech):
    prefs = authed.get("/api/preferences").json()
    prefs["output"]["ratio"] = "1:1"
    prefs["caption_style"]["preset"] = "boxed"
    prefs["watermark"] = {"text": "mine", "position": "bottom_left", "opacity": 0.5}
    assert prefs["hook_title"] is False
    assert authed.put("/api/preferences", json=prefs).status_code == 200
    assert authed.put("/api/preferences", json={**prefs, "evil": 1}).status_code == 422
    sid = authed.post("/api/sessions").json()["id"]
    body = upload(authed, sid, speech["video"].read_bytes()).json()
    assert body["plan"]["output"]["ratio"] == "1:1"
    assert body["plan"]["output"]["watermark"]["text"] == "mine"
    assert body["plan"]["tracks"]["captions"][0]["style"]["preset"] == "boxed"
