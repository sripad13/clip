import pytest
from pydantic import ValidationError

from app.editplan import (
    EditPlan, PlanError, PlanHistory, SourceInfo, apply_ops, initial_plan, parse_ops,
)

SRC = SourceInfo(asset_id="a" * 32, duration=120.0, width=1920, height=1080, has_audio=True)


def plan() -> EditPlan:
    return initial_plan(SRC)


def test_initial_plan_has_all_track_kinds():
    p = plan()
    assert [t.kind for t in p.tracks.video] == ["video"]
    assert p.tracks.captions[0].kind == "caption"
    assert p.tracks.motion[0].kind == "motion"
    assert p.tracks.audio[0].kind == "audio"
    assert p.tracks.camera[0].kind == "camera"
    assert p.edit_duration() == 30.0


def test_unknown_operation_rejected():
    with pytest.raises(ValidationError):
        parse_ops([{"op": "run_shell", "cmd": "rm -rf /"}])


def test_unknown_field_rejected():
    with pytest.raises(ValidationError):
        parse_ops([{"op": "add_caption", "start": 0, "end": 1, "text": "hi", "shell": "x"}])


def test_unknown_field_in_plan_rejected():
    doc = plan().model_dump()
    doc["tracks"]["video"][0]["clips"][0]["filter"] = "drawtext=..."
    with pytest.raises(ValidationError):
        EditPlan.model_validate(doc)


def test_clip_past_source_end_rejected():
    with pytest.raises(PlanError):
        apply_ops(plan(), parse_ops([{"op": "set_clip_range", "clip_id": "clip_1", "source_in": 100, "source_out": 130}]))


def test_reversed_range_rejected():
    with pytest.raises(PlanError):
        apply_ops(plan(), parse_ops([{"op": "add_caption", "start": 5, "end": 2, "text": "x"}]))
    with pytest.raises(PlanError):
        apply_ops(plan(), parse_ops([{"op": "set_clip_range", "clip_id": "clip_1", "source_in": 10, "source_out": 9}]))


def test_apply_is_pure_and_ids_are_deterministic():
    p = plan()
    ops = parse_ops([
        {"op": "add_caption", "start": 0, "end": 1.5, "text": "Hello"},
        {"op": "add_caption", "start": 2, "end": 3, "text": "  world\x07 "},
        {"op": "add_title", "text": "Big idea", "start": 0, "end": 3},
        {"op": "set_audio", "gain_db": -3, "fade_out": 1},
        {"op": "set_output", "ratio": "1:1", "resolution": 720},
    ])
    p2 = apply_ops(p, ops)
    assert p.tracks.captions[0].items == []  # original untouched
    assert [c.id for c in p2.tracks.captions[0].items] == ["cap_1", "cap_2"]
    assert p2.tracks.captions[0].items[1].text == "world"  # control chars stripped
    assert p2.tracks.motion[0].items[0].id == "title_1"
    assert p2.tracks.audio[0].gain_db == -3
    assert p2.output.ratio == "1:1" and p2.output.resolution == 720
    assert apply_ops(p, ops) == p2  # deterministic


def test_missing_target_rejected():
    with pytest.raises(PlanError):
        apply_ops(plan(), parse_ops([{"op": "remove_caption", "caption_id": "cap_9"}]))
    with pytest.raises(PlanError):
        apply_ops(plan(), parse_ops([{"op": "add_caption", "track_id": "nope", "start": 0, "end": 1, "text": "x"}]))


def test_history_undo_redo_and_branch_discard():
    h = PlanHistory.start(plan())
    h.apply(parse_ops([{"op": "add_caption", "start": 0, "end": 1, "text": "one"}]))
    h.apply(parse_ops([{"op": "add_caption", "start": 1, "end": 2, "text": "two"}]))
    assert h.current.version == 3 and len(h.current.plan.tracks.captions[0].items) == 2
    h.undo()
    assert h.current.version == 2 and h.can_redo
    h.redo()
    assert h.current.version == 3
    h.undo()
    h.apply(parse_ops([{"op": "set_output", "ratio": "16:9"}]))
    assert not h.can_redo
    assert [v.version for v in h.versions] == [1, 2, 4]
    h.undo(); h.undo()
    with pytest.raises(PlanError):
        h.undo()


def test_history_roundtrips_json():
    h = PlanHistory.start(plan())
    h.apply(parse_ops([{"op": "add_title", "text": "T", "start": 0, "end": 1}]))
    again = PlanHistory.model_validate_json(h.model_dump_json())
    assert again == h


def test_failed_apply_leaves_history_unchanged():
    h = PlanHistory.start(plan())
    with pytest.raises(PlanError):
        h.apply(parse_ops([{"op": "remove_clip", "clip_id": "clip_1"}]))  # would leave no clips
    assert h.current.version == 1 and len(h.versions) == 1
