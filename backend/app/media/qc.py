"""Quality control: verify real media, never trust a provider's 'success'."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from app.media.ffmpeg import MediaError, MediaInfo, decode_check, measure_loudness, probe
from app.media.subtitles import Cue
from app.styles.registry import RenderProfile

DURATION_TOLERANCE_S = 0.25


@dataclass
class Check:
    name: str
    ok: bool
    detail: str = ""
    severity: str = "error"  # error | warning


@dataclass
class QCReport:
    checks: list[Check] = field(default_factory=list)

    def add(self, name: str, ok: bool, detail: str = "", severity: str = "error") -> None:
        self.checks.append(Check(name, ok, detail, severity))

    @property
    def passed(self) -> bool:
        return all(c.ok for c in self.checks if c.severity == "error")

    def to_dict(self) -> dict[str, Any]:
        return {"passed": self.passed, "checks": [asdict(c) for c in self.checks]}


@dataclass
class TimelineSegment:
    id: str
    start: float
    duration: float
    asset_ok: bool = True


def check_timeline(segments: Sequence[TimelineSegment], report: QCReport) -> None:
    if not segments:
        report.add("timeline.non_empty", False, "Timeline has no shots")
        return
    report.add("timeline.non_empty", True, f"{len(segments)} shots")
    bad_dur = [s.id for s in segments if s.duration <= 0]
    report.add("timeline.durations", not bad_dur, f"zero/negative durations: {bad_dur}" if bad_dur else "")
    missing = [s.id for s in segments if not s.asset_ok]
    report.add("timeline.assets", not missing, f"missing media for shots: {missing}" if missing else "")
    ordered = sorted(segments, key=lambda s: s.start)
    overlaps, gaps = [], []
    for a, b in zip(ordered, ordered[1:], strict=False):
        end = a.start + a.duration
        if b.start < end - 1e-3:
            overlaps.append((a.id, b.id))
        elif b.start > end + 1e-3:
            gaps.append((a.id, b.id))
    report.add("timeline.no_overlap", not overlaps, f"overlaps: {overlaps}" if overlaps else "")
    report.add("timeline.no_gaps", not gaps, f"gaps: {gaps}" if gaps else "", severity="warning")


def check_cues(cues: Sequence[Cue], total: float, report: QCReport) -> None:
    out_of_range = [i for i, c in enumerate(cues) if c.start < 0 or c.end > total + DURATION_TOLERANCE_S]
    report.add("subtitles.in_range", not out_of_range,
               f"cues outside video duration: {out_of_range[:10]}" if out_of_range else f"{len(cues)} cues")
    non_mono = [i for i in range(1, len(cues)) if cues[i].start < cues[i - 1].end - 1e-3]
    report.add("subtitles.monotonic", not non_mono, f"overlapping cues: {non_mono[:10]}" if non_mono else "")
    empty = [i for i, c in enumerate(cues) if c.end <= c.start or not c.text.strip()]
    report.add("subtitles.non_empty", not empty, f"empty cues: {empty[:10]}" if empty else "")


def check_output_info(
    info: MediaInfo, profile: RenderProfile, expected_duration: float, report: QCReport
) -> None:
    v, a = info.video, info.audio
    report.add("output.container", "mp4" in info.format_name, info.format_name)
    report.add("output.video_stream", v is not None)
    report.add("output.audio_stream", a is not None)
    if v:
        want_codec = "h264" if profile.video_codec == "h264" else "hevc"
        report.add("output.video_codec", v.codec_name == want_codec, v.codec_name)
        report.add("output.resolution", (v.width, v.height) == (profile.width, profile.height),
                   f"{v.width}x{v.height} (want {profile.width}x{profile.height})")
        report.add("output.fps", v.fps is not None and abs(v.fps - profile.fps) < 0.01, f"{v.fps}")
        report.add("output.pix_fmt", v.pix_fmt == "yuv420p", f"{v.pix_fmt}")
        if v.width and v.height:
            ar_ok = abs(v.width / v.height - profile.width / profile.height) < 0.01
            report.add("output.aspect_ratio", ar_ok, profile.aspect)
    if a:
        report.add("output.audio_codec", a.codec_name == "aac", a.codec_name)
        report.add("output.sample_rate", a.sample_rate == profile.sample_rate, f"{a.sample_rate}")
    diff = abs(info.duration - expected_duration)
    report.add("output.duration", diff <= max(DURATION_TOLERANCE_S, expected_duration * 0.005),
               f"{info.duration:.3f}s (timeline {expected_duration:.3f}s)")


async def validate_output(
    path: Path,
    profile: RenderProfile,
    expected_duration: float,
    *,
    segments: Sequence[TimelineSegment] = (),
    cues: Sequence[Cue] = (),
    full_decode: bool = True,
) -> QCReport:
    report = QCReport()
    if segments:
        check_timeline(segments, report)
    if cues:
        check_cues(cues, expected_duration, report)
    if not path.exists() or path.stat().st_size == 0:
        report.add("output.exists", False, "output file missing or empty")
        return report
    report.add("output.exists", True, f"{path.stat().st_size} bytes")
    try:
        info = await probe(path)
    except MediaError as exc:
        report.add("output.probe", False, str(exc)[:500])
        return report
    check_output_info(info, profile, expected_duration, report)
    try:
        await decode_check(path, max_seconds=None if full_decode else 20)
        report.add("output.decodes", True)
    except MediaError as exc:
        report.add("output.decodes", False, str(exc)[:500])
    if info.audio:
        try:
            check_loudness(await measure_loudness(path), profile.loudness_lufs, report)
        except MediaError as exc:
            report.add("audio.loudness", False, str(exc)[:300], severity="warning")
    return report


def check_loudness(m: dict[str, float], target_lufs: float, report: QCReport) -> None:
    """Clipping is an error; loudness off-target is a warning (quiet intros/outros are legitimate)."""
    i, tp = m.get("integrated_lufs"), m.get("true_peak_dbtp")
    if i is None or i == float("-inf"):
        report.add("audio.loudness", False, "silent or unmeasurable audio track")
        return
    report.add("audio.loudness", abs(i - target_lufs) <= 2.0,
               f"{i:.1f} LUFS (target {target_lufs:.1f} ±2), LRA {m.get('range_lu', 0):.1f} LU", severity="warning")
    if tp is not None:
        report.add("audio.true_peak", tp <= 0.0, f"{tp:.1f} dBTP (must not exceed 0; mix targets -1)")
