"""Subtitle cue building and serialization (SRT, WebVTT, ASS).

Timing always derives from the resolved timeline, whose line start times and
durations come from measured TTS audio. When the TTS provider returns
word-level timings those are used directly; otherwise text within a measured
line is distributed proportionally by character count (inside the real
measured bounds of the line, never invented globally).
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

MAX_CHARS_PER_CUE = 84  # ~2 lines of 42 chars
MAX_CUE_SECONDS = 6.0
MIN_CUE_SECONDS = 0.7


@dataclass
class Cue:
    start: float
    end: float
    text: str


@dataclass
class TimedLine:
    start: float  # absolute timeline seconds
    duration: float  # measured audio duration
    text: str
    word_timings: list[dict[str, Any]] | None = None  # [{"word", "start", "end"}] relative to line


_SENTENCE_SPLIT = re.compile(r"(?<=[.!?。！？؟۔])\s+")


def _chunks(text: str, max_chars: int) -> list[str]:
    """Split text into readable chunks, preferring sentence then word boundaries."""
    out: list[str] = []
    for sentence in _SENTENCE_SPLIT.split(text.strip()):
        sentence = sentence.strip()
        if not sentence:
            continue
        if len(sentence) <= max_chars:
            out.append(sentence)
            continue
        words = sentence.split()
        if len(words) <= 1:  # scripts without spaces (zh/ja): split by characters
            out.extend(sentence[i : i + max_chars] for i in range(0, len(sentence), max_chars))
            continue
        cur: list[str] = []
        for w in words:
            if cur and len(" ".join([*cur, w])) > max_chars:
                out.append(" ".join(cur))
                cur = []
            cur.append(w)
        if cur:
            out.append(" ".join(cur))
    return out


def cues_for_line(line: TimedLine, max_chars: int = MAX_CHARS_PER_CUE) -> list[Cue]:
    if line.duration <= 0 or not line.text.strip():
        return []
    if line.word_timings:
        return _cues_from_words(line, max_chars)
    parts = _chunks(line.text, max_chars)
    total_chars = sum(len(p) for p in parts) or 1
    cues: list[Cue] = []
    t = line.start
    for p in parts:
        d = line.duration * len(p) / total_chars
        cues.append(Cue(t, t + d, p))
        t += d
    cues[-1].end = line.start + line.duration
    return cues


def _cues_from_words(line: TimedLine, max_chars: int) -> list[Cue]:
    cues: list[Cue] = []
    cur: list[dict[str, Any]] = []

    def flush() -> None:
        if cur:
            text = " ".join(w["word"] for w in cur)
            cues.append(Cue(line.start + float(cur[0]["start"]), line.start + float(cur[-1]["end"]), text))
            cur.clear()

    for w in line.word_timings or []:
        candidate = " ".join(x["word"] for x in [*cur, w])
        too_long = len(candidate) > max_chars
        too_slow = cur and float(w["end"]) - float(cur[0]["start"]) > MAX_CUE_SECONDS
        if cur and (too_long or too_slow):
            flush()
        cur.append(w)
        if str(w["word"]).endswith((".", "!", "?", "。", "؟", "۔")):
            flush()
    flush()
    return cues


def build_cues(lines: Sequence[TimedLine], max_chars: int = MAX_CHARS_PER_CUE) -> list[Cue]:
    cues: list[Cue] = []
    for line in sorted(lines, key=lambda l: l.start):
        cues.extend(cues_for_line(line, max_chars))
    # Enforce monotonic, non-overlapping cues and a readable minimum duration
    for i, c in enumerate(cues):
        if c.end - c.start < MIN_CUE_SECONDS:
            nxt = cues[i + 1].start if i + 1 < len(cues) else c.start + MIN_CUE_SECONDS
            c.end = min(c.start + MIN_CUE_SECONDS, max(nxt, c.end))
        if i + 1 < len(cues) and c.end > cues[i + 1].start:
            c.end = cues[i + 1].start
    return [c for c in cues if c.end > c.start]


# ---------------------------------------------------------------- serialization


def _ts(seconds: float, sep: str) -> str:
    ms = int(round(max(0.0, seconds) * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}{sep}{ms:03d}"


def to_srt(cues: Sequence[Cue]) -> str:
    blocks = [f"{i}\n{_ts(c.start, ',')} --> {_ts(c.end, ',')}\n{c.text}\n" for i, c in enumerate(cues, 1)]
    return "\n".join(blocks)


def to_vtt(cues: Sequence[Cue]) -> str:
    body = "\n".join(f"{_ts(c.start, '.')} --> {_ts(c.end, '.')}\n{c.text}\n" for c in cues)
    return "WEBVTT\n\n" + body


@dataclass
class SubtitleStyle:
    font: str = "Noto Sans"
    size: int = 0  # 0 = auto from video height
    primary_color: str = "#FFFFFF"
    outline_color: str = "#000000"
    background: bool = False  # opaque box behind text
    background_color: str = "#000000"
    background_opacity: float = 0.55
    outline: float = 2.5
    position: str = "bottom"  # bottom | middle | top
    margin_v: int = 0  # 0 = auto
    bold: bool = True
    animation: str = "none"  # none | fade

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> SubtitleStyle:
        d = d or {}
        known = {k: v for k, v in d.items() if k in cls.__dataclass_fields__}
        return cls(**known)


def _ass_color(hex_color: str, alpha: float = 0.0) -> str:
    h = hex_color.lstrip("#")
    if len(h) != 6 or not re.fullmatch(r"[0-9a-fA-F]{6}", h):
        h = "FFFFFF"
    r, g, b = h[0:2], h[2:4], h[4:6]
    a = int(round(max(0.0, min(1.0, alpha)) * 255))
    return f"&H{a:02X}{b}{g}{r}".upper()


def _ass_ts(seconds: float) -> str:
    cs = int(round(max(0.0, seconds) * 100))
    h, cs = divmod(cs, 360_000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _ass_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}").replace("\n", "\\N")


def to_ass(cues: Sequence[Cue], *, width: int, height: int, style: SubtitleStyle, rtl: bool = False) -> str:
    size = style.size or max(18, round(height * (0.055 if height > width else 0.048)))
    margin_v = style.margin_v or round(height * (0.12 if height > width else 0.06))
    alignment = {"bottom": 2, "middle": 5, "top": 8}.get(style.position, 2)
    border_style = 3 if style.background else 1
    back = _ass_color(style.background_color, 1 - style.background_opacity) if style.background else "&H80000000"
    outline_col = back if style.background else _ass_color(style.outline_color)
    font = style.font.replace(",", " ")
    header = (
        "[Script Info]\nScriptType: v4.00+\nWrapStyle: 0\nScaledBorderAndShadow: yes\n"
        f"PlayResX: {width}\nPlayResY: {height}\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
        "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: Default,{font},{size},{_ass_color(style.primary_color)},&H000000FF,{outline_col},{back},"
        f"{-1 if style.bold else 0},0,0,0,100,100,0,0,{border_style},{style.outline},0,{alignment},"
        f"{round(width * 0.06)},{round(width * 0.06)},{margin_v},1\n\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )
    fx = "{\\fad(120,120)}" if style.animation == "fade" else ""
    events = []
    for c in cues:
        text = _ass_escape(c.text)
        if rtl:
            text = "\u202b" + text + "\u202c"  # RTL embedding for libass/fribidi
        events.append(f"Dialogue: 0,{_ass_ts(c.start)},{_ass_ts(c.end)},Default,,0,0,0,,{fx}{text}")
    return header + "\n".join(events) + "\n"
