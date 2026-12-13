import subprocess

from app.editplan import SourceInfo, apply_ops, initial_plan, parse_ops
from app.render import build_render, crop_rect, output_size

SRC = SourceInfo(asset_id="b" * 32, duration=60.0, width=1920, height=1080, has_audio=True)


def test_output_sizes_are_even_and_match_ratio():
    p = initial_plan(SRC)
    cases = {("9:16", 1080): (1080, 1920), ("16:9", 1080): (1920, 1080), ("1:1", 720): (720, 720),
             ("4:5", 1080): (1080, 1350), ("16:9", 480): (852, 480), ("source", 720): (1280, 720)}
    for (ratio, res), expected in cases.items():
        q = apply_ops(p, parse_ops([{"op": "set_output", "ratio": ratio, "resolution": res}]))
        assert output_size(q) == expected


def test_crop_rect_stays_inside_frame():
    for cx in (0, 0.5, 1):
        w, h, x, y = crop_rect(1920, 1080, 1080, 1920, cx, 0.5, 1.0)
        assert w % 2 == 0 and h == 1080 and 0 <= x <= 1920 - w and y == 0
        assert abs(w / h - 1080 / 1920) < 0.01
    w, h, x, y = crop_rect(1920, 1080, 1080, 1920, 0.5, 0.5, 2.0)
    assert h == 540


def test_argv_is_deterministic_and_text_stays_out_of_argv():
    p = apply_ops(initial_plan(SRC), parse_ops([
        {"op": "add_caption", "start": 0, "end": 2, "text": "evil'; rm -rf / {\\b1}"},
        {"op": "add_clip", "source_in": 40, "source_out": 45},
    ]))
    a, b = build_render(p, "/x/source.mp4"), build_render(p, "/x/source.mp4")
    assert a == b
    joined = " ".join(a.argv)
    assert "rm -rf" not in joined and "evil" not in joined
    assert "subtitles=filename=overlay.ass" in joined
    assert a.argv.count("-i") == 2 and "concat=n=2:v=1:a=1" in joined
    assert "{" not in a.ass_text.split("[Events]")[1].split("evil")[1].split("\n")[0]
    assert a.duration == 35.0


def test_mute_drops_audio():
    p = apply_ops(initial_plan(SRC), parse_ops([{"op": "set_audio", "mute": True}]))
    spec = build_render(p, "/x/s.mp4")
    assert "-an" in spec.argv and "[aout]" not in " ".join(spec.argv)


def test_render_real_file(sample_video, tmp_path):
    src = SourceInfo(asset_id="c" * 32, duration=6.0, width=640, height=360, has_audio=True)
    p = apply_ops(initial_plan(src), parse_ops([
        {"op": "set_clip_range", "clip_id": "clip_1", "source_in": 1, "source_out": 3.5},
        {"op": "add_caption", "start": 0, "end": 1.2, "text": "Hello captions"},
        {"op": "add_title", "text": "Title", "start": 0, "end": 2},
        {"op": "set_output", "ratio": "9:16", "resolution": 480},
        {"op": "set_audio", "gain_db": -6, "fade_in": 0.3, "fade_out": 0.3},
    ]))
    spec = build_render(p, sample_video, threads=2)
    (tmp_path / "overlay.ass").write_text(spec.ass_text)
    subprocess.run(spec.argv, cwd=tmp_path, check=True, stdout=subprocess.DEVNULL)
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,width,height:format=duration",
         "-of", "csv=p=0", str(tmp_path / "out.mp4")], capture_output=True, text=True, check=True).stdout
    assert "480,852" in out.replace("video,", "")
    assert "audio" in out
    duration = float(out.strip().splitlines()[-1])
    assert abs(duration - 2.5) < 0.15
