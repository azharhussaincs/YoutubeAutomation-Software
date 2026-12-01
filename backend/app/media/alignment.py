"""Word-level alignment of a known script to measured transcription timestamps.

A transcription model (e.g. Whisper) listens to the generated narration and reports when each
word it *heard* starts and ends. Those are real measurements. This module maps them onto the words
of the *original* script, which is what subtitles must show (the transcript may differ in spelling,
punctuation or numbers: "48" vs "forty-eight").

- Matched script words take the measured times of the transcript word they match.
- Unmatched script words (rare) are placed between their matched neighbours and flagged
  `"interpolated": true`, so they are never presented as measured.
- If too few words match (default < 60 %), the alignment is rejected: the audio probably does not say
  the script (TTS failure, wrong language) and estimated timings must not masquerade as alignment.
"""

from __future__ import annotations

import difflib
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any

_SPACELESS = re.compile(r"[぀-ヿ㐀-䶿一-鿿가-힯฀-๿]")


def tokens(text: str) -> list[str]:
    """Script tokens as shown in subtitles. Scripts written without spaces split per character."""
    if _SPACELESS.search(text) and " " not in text.strip():
        return [c for c in text if not c.isspace()]
    return text.split()


def norm(word: str) -> str:
    w = unicodedata.normalize("NFKC", word).casefold()
    return "".join(ch for ch in w if ch.isalnum())


@dataclass
class Alignment:
    words: list[dict[str, Any]]
    coverage: float  # share of script tokens matched to a measured transcript word
    matched: int
    total: int
    accepted: bool
    issues: list[str] = field(default_factory=list)


def align(script: str, heard: list[dict[str, Any]], duration: float, *, min_coverage: float = 0.6) -> Alignment:
    script_toks = tokens(script)
    if not script_toks:
        return Alignment([], 0.0, 0, 0, False, ["empty script"])
    heard = [w for w in heard if norm(str(w.get("word", "")))]
    # Expand transcript words for spaceless scripts (Whisper may emit multi-character tokens).
    if len(script_toks) > 1 and all(len(t) == 1 for t in script_toks):
        expanded = []
        for w in heard:
            chars = [c for c in str(w["word"]) if not c.isspace()]
            step = (float(w["end"]) - float(w["start"])) / max(1, len(chars))
            expanded += [{"word": c, "start": float(w["start"]) + i * step, "end": float(w["start"]) + (i + 1) * step}
                         for i, c in enumerate(chars)]
        heard = expanded
    a, b = [norm(t) for t in script_toks], [norm(str(w["word"])) for w in heard]
    times: list[tuple[float, float] | None] = [None] * len(script_toks)
    for blk in difflib.SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks():
        for k in range(blk.size):
            w = heard[blk.b + k]
            times[blk.a + k] = (float(w["start"]), float(w["end"]))
    matched = sum(t is not None for t in times)
    coverage = matched / len(script_toks)
    issues: list[str] = []
    if coverage < min_coverage:
        issues.append(f"only {matched}/{len(script_toks)} script words found in the audio")
        return Alignment([], coverage, matched, len(script_toks), False, issues)

    out: list[dict[str, Any]] = []
    i = 0
    while i < len(script_toks):
        if times[i] is not None:
            s, e = times[i]
            out.append({"word": script_toks[i], "start": s, "end": e})
            i += 1
            continue
        j = i
        while j < len(script_toks) and times[j] is None:
            j += 1
        left = out[-1]["end"] if out else 0.0
        right = times[j][0] if j < len(script_toks) else duration
        right = max(right, left)
        step = (right - left) / (j - i)
        for k in range(i, j):
            out.append({"word": script_toks[k], "start": left + (k - i) * step, "end": left + (k - i + 1) * step,
                        "interpolated": True})
        i = j
    return Alignment(sanitize(out, duration), coverage, matched, len(script_toks), True, issues)


def sanitize(words: list[dict[str, Any]], duration: float) -> list[dict[str, Any]]:
    """Clamp to [0, duration], force monotonic non-overlapping order, keep every word ≥ 1 ms long."""
    out: list[dict[str, Any]] = []
    prev_end = 0.0
    for w in words:
        s = min(max(float(w["start"]), prev_end, 0.0), duration)
        e = min(max(float(w["end"]), s + 0.001), duration)
        if e <= s:  # word at the very end of the audio
            s = max(0.0, e - 0.001)
        out.append(w | {"start": round(s, 3), "end": round(e, 3)})
        prev_end = out[-1]["end"]
    return out


def validate(words: list[dict[str, Any]], duration: float) -> list[str]:
    problems = []
    prev = 0.0
    for i, w in enumerate(words):
        if w["start"] < 0 or w["end"] < 0:
            problems.append(f"word {i} negative time")
        if w["end"] < w["start"]:
            problems.append(f"word {i} negative duration")
        if w["start"] < prev - 1e-6:
            problems.append(f"word {i} overlaps previous")
        if w["end"] > duration + 1e-3:
            problems.append(f"word {i} ends after the audio")
        prev = w["end"]
    return problems
