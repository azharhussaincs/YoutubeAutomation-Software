from __future__ import annotations

import uuid
from pathlib import Path

import pytest

from app.languages.registry import estimate_speech_seconds, get_language, is_supported, list_languages
from app.media.qc import QCReport, TimelineSegment, check_cues, check_timeline
from app.media.subtitles import Cue, SubtitleStyle, TimedLine, build_cues, to_ass, to_srt, to_vtt
from app.models import Character, Environment
from app.services.assets import input_hash
from app.services.prompt_compiler import compile_shot_prompt
from app.services.timeline import GAP_S, LEAD_IN_S, TAIL_S, line_offsets, shot_duration, voice_span
from app.services.uploads import safe_display_name, sniff
from app.storage.backend import LocalStorage, StorageError
from app.styles.registry import get_profile, get_style


def test_language_registry_extensible_and_rtl():
    codes = {l.code for l in list_languages()}
    assert {"en", "ur", "ar", "hi", "es", "fr", "de", "zh", "ja", "ko", "pt", "tr", "fa", "bn"} <= codes
    assert get_language("ar").direction == "rtl"
    assert get_language("zh-CN").code == "zh"
    assert not is_supported("xx")
    # CJK paced by characters
    assert estimate_speech_seconds("你好世界" * 30, "zh") > 10


def test_timeline_math_never_cuts_narration():
    d = [2.0, 3.0]
    span = voice_span(d)
    assert span == pytest.approx(LEAD_IN_S + 5.0 + GAP_S + TAIL_S)
    assert line_offsets(d) == [LEAD_IN_S, LEAD_IN_S + 2.0 + GAP_S]
    assert shot_duration(4.0, None, d) == pytest.approx(span)  # voice longer than plan
    assert shot_duration(10.0, None, d) == 10.0  # plan longer than voice
    assert shot_duration(4.0, 12.0, []) == 12.0  # real clip duration wins


def test_subtitles_use_word_timings_and_are_monotonic():
    words = [{"word": w, "start": i * 0.5, "end": i * 0.5 + 0.4}
             for i, w in enumerate("Hello there. General idea.".split())]
    cues = build_cues([TimedLine(start=10.0, duration=2.0, text="Hello there. General idea.", word_timings=words)])
    assert [c.text for c in cues] == ["Hello there.", "General idea."]
    assert cues[0].start == pytest.approx(10.0) and cues[1].end == pytest.approx(11.9)
    for a, b in zip(cues, cues[1:], strict=False):
        assert a.end <= b.start


def test_subtitles_proportional_within_measured_line():
    text = "First sentence here. " + "word " * 30
    cues = build_cues([TimedLine(start=5.0, duration=8.0, text=text)])
    assert cues[0].start == 5.0 and cues[-1].end == pytest.approx(13.0)
    assert all(len(c.text) <= 84 for c in cues)


def test_subtitle_serializers():
    cues = [Cue(0.0, 1.5, "Hello"), Cue(61.25, 63.0, "World")]
    srt = to_srt(cues)
    assert "1\n00:00:00,000 --> 00:00:01,500\nHello" in srt and "00:01:01,250" in srt
    assert to_vtt(cues).startswith("WEBVTT") and "00:01:01.250" in to_vtt(cues)
    ass = to_ass(cues, width=1080, height=1920, style=SubtitleStyle(background=True, animation="fade"), rtl=True)
    assert "PlayResY: 1920" in ass and "\\fad(120,120)" in ass and "‫" in ass
    last_event = to_ass([Cue(0, 1, "{bad}")], width=640, height=360, style=SubtitleStyle()).splitlines()[-1]
    assert "\\{bad\\}" in last_event  # override-tag injection is escaped


def test_qc_detects_overlaps_and_bad_cues():
    r = QCReport()
    check_timeline([TimelineSegment("a", 0, 5), TimelineSegment("b", 4, 5, asset_ok=False)], r)
    names = {c.name: c.ok for c in r.checks}
    assert names["timeline.no_overlap"] is False and names["timeline.assets"] is False
    r2 = QCReport()
    check_cues([Cue(0, 2, "a"), Cue(1, 3, "b"), Cue(9, 20, "c")], total=10, report=r2)
    assert not r2.passed


def test_prompt_compiler_is_deterministic_and_uses_bibles():
    style = get_style("cinematic-3d")
    hero = Character(id=uuid.uuid4(), name="Ava", appearance="short silver hair", clothing="red jacket",
                     colors="red, silver", age_category="adult", consistency_notes="scar on left cheek", seed=42)
    env = Environment(name="Harbor", description="foggy harbor", lighting="sodium lamps", time_of_day="night",
                      weather="fog", palette="orange, teal")
    kw = dict(style=style, action="Ava looks out to sea", camera={"shot_type": "close-up", "movement": "static"},
              environment=env, continuity={"notes": "lamp on the left"}, characters=[hero], base_seed=7)
    a, b = compile_shot_prompt(**kw), compile_shot_prompt(**kw)
    assert a == b
    assert "red jacket" in a.prompt and "sodium lamps" in a.prompt and style.prompt_prefix in a.prompt
    assert a.seed == 42  # character seed keeps identity stable across shots


def test_input_hash_stable():
    assert input_hash("a", {"x": 1, "y": 2}) == input_hash("a", {"y": 2, "x": 1})
    assert input_hash("a", 1) != input_hash("a", 2)


def test_storage_blocks_traversal(tmp_path: Path):
    st = LocalStorage(tmp_path)
    for bad in ("../etc/passwd", "/etc/passwd", "projects/../../x", "a\\b"):
        with pytest.raises(StorageError):
            st.local_path(bad)
    with pytest.raises(StorageError):
        st.new_key(uuid.uuid4(), "image", ".exe")
    src = tmp_path / "f.png"
    src.write_bytes(b"x")
    key = st.put_file(src, project_id=uuid.uuid4(), kind="image", ext=".png", move=False)
    assert st.local_path(key).read_bytes() == b"x" and ".." not in key


def test_upload_sniffing_and_names():
    assert sniff(b"\x89PNG\r\n\x1a\n" + b"0" * 24) == "image/png"
    assert sniff(b"RIFF\x00\x00\x00\x00WEBPVP8 ") == "image/webp"
    assert sniff(b"<?php echo 1; ?>" + b"0" * 16) is None
    assert safe_display_name("../../etc/passwd") == "passwd"
    assert safe_display_name("my <script>.png") == "my _script_.png"


def test_profiles():
    assert get_profile("shorts-1080").aspect == "9:16"
    assert get_profile("youtube-1080p").aspect == "16:9"
    assert get_profile("portrait-4x5").aspect == "4:5"
