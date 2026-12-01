"""Thin, testable wrappers around ffmpeg / ffprobe.

Every function takes explicit paths and parameters; nothing trusts filenames
coming from clients. All commands are executed without a shell.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from app.config import get_settings

log = logging.getLogger(__name__)

# Intermediate format shared by every normalized clip so concat is lossless & exact.
INTERMEDIATE_PIX_FMT = "yuv420p"
AUDIO_RATE = 48000


class MediaError(RuntimeError):
    pass


async def run(args: Sequence[str | Path], *, timeout: float | None = 3600) -> str:
    cmd = [str(a) for a in args]
    log.debug("exec %s", " ".join(cmd))
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        raise MediaError(f"{cmd[0]} timed out") from None
    if proc.returncode != 0:
        tail = err.decode(errors="replace")[-2000:]
        raise MediaError(f"{Path(cmd[0]).name} failed ({proc.returncode}): {tail}")
    return out.decode(errors="replace")


def _ff() -> list[str]:
    s = get_settings()
    base = [s.ffmpeg_bin, "-hide_banner", "-nostdin", "-y", "-loglevel", "error"]
    if s.ffmpeg_threads:
        base += ["-threads", str(s.ffmpeg_threads)]
    return base


# ---------------------------------------------------------------- probe


@dataclass
class StreamInfo:
    codec_type: str
    codec_name: str
    width: int | None = None
    height: int | None = None
    fps: float | None = None
    sample_rate: int | None = None
    channels: int | None = None
    pix_fmt: str | None = None
    duration: float | None = None


@dataclass
class MediaInfo:
    format_name: str
    duration: float
    size_bytes: int
    streams: list[StreamInfo] = field(default_factory=list)

    @property
    def video(self) -> StreamInfo | None:
        return next((s for s in self.streams if s.codec_type == "video"), None)

    @property
    def audio(self) -> StreamInfo | None:
        return next((s for s in self.streams if s.codec_type == "audio"), None)


def _parse_rate(rate: str | None) -> float | None:
    if not rate or rate == "0/0":
        return None
    if "/" in rate:
        n, d = rate.split("/")
        return float(n) / float(d) if float(d) else None
    return float(rate)


async def probe(path: Path) -> MediaInfo:
    s = get_settings()
    out = await run(
        [s.ffprobe_bin, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", path],
        timeout=120,
    )
    data = json.loads(out)
    fmt = data.get("format", {})
    streams = []
    for st in data.get("streams", []):
        streams.append(
            StreamInfo(
                codec_type=st.get("codec_type", ""),
                codec_name=st.get("codec_name", ""),
                width=st.get("width"),
                height=st.get("height"),
                fps=_parse_rate(st.get("avg_frame_rate")) or _parse_rate(st.get("r_frame_rate")),
                sample_rate=int(st["sample_rate"]) if st.get("sample_rate") else None,
                channels=st.get("channels"),
                pix_fmt=st.get("pix_fmt"),
                duration=float(st["duration"]) if st.get("duration") else None,
            )
        )
    duration = float(fmt.get("duration") or 0.0)
    if not duration:
        duration = max((st.duration or 0.0) for st in streams) if streams else 0.0
    return MediaInfo(
        format_name=fmt.get("format_name", ""),
        duration=duration,
        size_bytes=int(fmt.get("size") or path.stat().st_size),
        streams=streams,
    )


async def decode_check(path: Path, *, max_seconds: float | None = None) -> None:
    """Fully decode (or decode the first N seconds of) a file; raises on corruption."""
    args = [*_ff()[:-2], "-loglevel", "error", "-xerror", "-i", path]
    if max_seconds:
        args += ["-t", f"{max_seconds:.3f}"]
    args += ["-f", "null", "-"]
    await run(args, timeout=1800)


async def measure_loudness(path: Path) -> dict[str, float]:
    """EBU R128 integrated loudness (LUFS), loudness range (LU) and true peak (dBTP) of the audio track."""
    s = get_settings()
    cmd = [s.ffmpeg_bin, "-hide_banner", "-nostdin", "-i", str(path), "-vn", "-af", "ebur128=peak=true",
           "-f", "null", "-"]
    proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    _, err = await asyncio.wait_for(proc.communicate(), timeout=1800)
    if proc.returncode != 0:
        raise MediaError(f"loudness measurement failed: {err.decode(errors='replace')[-500:]}")
    summary = err.decode(errors="replace").rsplit("Summary:", 1)[-1]
    out: dict[str, float] = {}
    for key, pat in (("integrated_lufs", r"I:\s+(-?[\d.]+|-inf)\s+LUFS"), ("range_lu", r"LRA:\s+(-?[\d.]+)\s+LU"),
                     ("true_peak_dbtp", r"Peak:\s+(-?[\d.]+|-inf)\s+dBFS")):
        m = re.search(pat, summary)
        if m:
            out[key] = float("-inf") if m.group(1) == "-inf" else float(m.group(1))
    return out


# ---------------------------------------------------------------- video


def reframe_filter(width: int, height: int, mode: str = "blur") -> str:
    """Fit any input into width x height.

    blur: scale to fit, fill the rest with a blurred, zoomed copy (no content lost).
    crop: scale to cover then center-crop.
    pad:  scale to fit with black bars.
    """
    if mode == "crop":
        return (
            f"scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},setsar=1"
        )
    if mode == "pad":
        return (
            f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1"
        )
    return (
        f"split=2[bg][fg];"
        f"[bg]scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height},"
        f"boxblur=20:2[bgb];"
        f"[fg]scale={width}:{height}:force_original_aspect_ratio=decrease[fgs];"
        f"[bgb][fgs]overlay=(W-w)/2:(H-h)/2,setsar=1"
    )


async def normalize_clip(
    src: Path,
    dst: Path,
    *,
    width: int,
    height: int,
    fps: int,
    duration: float,
    fit: str = "blur",
    fade_in: float = 0.0,
) -> None:
    """Re-encode a clip to the intermediate format at an exact duration.

    Shorter sources are extended by holding the last frame (never silently cut
    narration short); longer sources are trimmed.
    """
    vf = reframe_filter(width, height, fit)
    vf += f",fps={fps},tpad=stop_mode=clone:stop_duration={duration:.3f},trim=duration={duration:.3f}"
    if fade_in > 0:
        vf += f",fade=t=in:st=0:d={fade_in:.3f}"
    vf += f",format={INTERMEDIATE_PIX_FMT}"
    await run(
        [
            *_ff(), "-i", src, "-filter_complex", f"[0:v]{vf}[v]", "-map", "[v]", "-an",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "16", "-r", str(fps),
            "-video_track_timescale", str(fps * 1000), dst,
        ]
    )


async def concat_videos(parts: Sequence[Path], dst: Path, *, workdir: Path) -> None:
    """Lossless concat of clips that share codec parameters (from normalize_clip)."""
    if not parts:
        raise MediaError("Nothing to concatenate")
    listfile = workdir / f"{dst.stem}.concat.txt"
    listfile.write_text("".join(f"file '{p.resolve().as_posix()}'\n" for p in parts))
    await run([*_ff(), "-f", "concat", "-safe", "0", "-i", listfile, "-c", "copy", dst])


# ---------------------------------------------------------------- audio


async def make_silence(dst: Path, seconds: float) -> None:
    await run(
        [*_ff(), "-f", "lavfi", "-i", f"anullsrc=r={AUDIO_RATE}:cl=stereo", "-t", f"{seconds:.3f}",
         "-c:a", "pcm_s16le", dst]
    )


async def to_pcm(src: Path, dst: Path) -> None:
    await run([*_ff(), "-i", src, "-ar", str(AUDIO_RATE), "-ac", "2", "-c:a", "pcm_s16le", dst])


async def build_segment_audio(
    lines: Sequence[tuple[Path, float]], dst: Path, *, total: float, workdir: Path
) -> None:
    """Place line audio files at given start offsets inside a segment of `total` seconds.

    Uses sample-accurate adelay + amix with normalize=0 so levels are untouched.
    """
    if not lines:
        await make_silence(dst, total)
        return
    inputs: list[str | Path] = []
    filters = []
    for i, (path, start) in enumerate(lines):
        inputs += ["-i", path]
        delay_ms = int(round(start * 1000))
        filters.append(
            f"[{i}:a]aresample={AUDIO_RATE},aformat=channel_layouts=stereo,adelay={delay_ms}:all=1[a{i}]"
        )
    mix_inputs = "".join(f"[a{i}]" for i in range(len(lines)))
    filters.append(
        f"{mix_inputs}amix=inputs={len(lines)}:normalize=0:dropout_transition=0,"
        f"apad=whole_dur={total:.3f},atrim=duration={total:.3f}[out]"
    )
    await run(
        [*_ff(), *inputs, "-filter_complex", ";".join(filters), "-map", "[out]",
         "-ar", str(AUDIO_RATE), "-ac", "2", "-c:a", "pcm_s16le", dst]
    )


async def concat_audio(parts: Sequence[Path], dst: Path, *, workdir: Path) -> None:
    listfile = workdir / f"{dst.stem}.aconcat.txt"
    listfile.write_text("".join(f"file '{p.resolve().as_posix()}'\n" for p in parts))
    await run([*_ff(), "-f", "concat", "-safe", "0", "-i", listfile, "-c:a", "pcm_s16le", dst])


@dataclass
class MusicBed:
    path: Path
    start: float
    duration: float
    gain_db: float = -14.0
    duck: bool = True


@dataclass
class SfxHit:
    path: Path
    start: float
    gain_db: float = -8.0


async def mix_program_audio(
    voice: Path,
    dst: Path,
    *,
    total: float,
    music: Sequence[MusicBed] = (),
    sfx: Sequence[SfxHit] = (),
    loudness_lufs: float = -14.0,
) -> None:
    """Mix voice + music + SFX. Music ducks under voice (sidechain); final EBU R128 loudnorm."""
    inputs: list[str | Path] = ["-i", voice]
    filters = [f"[0:a]aresample={AUDIO_RATE},aformat=channel_layouts=stereo,asplit=2[voice][vkey]"]
    idx = 1
    music_labels = []
    for m in music:
        inputs += ["-stream_loop", "-1", "-i", m.path]
        lbl = f"m{idx}"
        filters.append(
            f"[{idx}:a]aresample={AUDIO_RATE},aformat=channel_layouts=stereo,"
            f"atrim=duration={m.duration:.3f},afade=t=in:d=1.5,"
            f"afade=t=out:st={max(0.0, m.duration - 2):.3f}:d=2,volume={m.gain_db}dB,"
            f"adelay={int(m.start * 1000)}:all=1[{lbl}]"
        )
        music_labels.append(lbl)
        idx += 1
    sfx_labels = []
    for s in sfx:
        inputs += ["-i", s.path]
        lbl = f"s{idx}"
        filters.append(
            f"[{idx}:a]aresample={AUDIO_RATE},aformat=channel_layouts=stereo,volume={s.gain_db}dB,"
            f"adelay={int(s.start * 1000)}:all=1[{lbl}]"
        )
        sfx_labels.append(lbl)
        idx += 1

    beds = []
    if music_labels:
        filters.append(
            "".join(f"[{l}]" for l in music_labels)
            + f"amix=inputs={len(music_labels)}:normalize=0,apad=whole_dur={total:.3f}[musicbus]"
        )
        # Duck the music bus whenever narration/dialogue is present.
        filters.append(
            "[musicbus][vkey]sidechaincompress=threshold=0.02:ratio=8:attack=20:release=400:makeup=1[ducked]"
        )
        beds.append("[ducked]")
    else:
        filters.append("[vkey]anullsink")
    if sfx_labels:
        filters.append(
            "".join(f"[{l}]" for l in sfx_labels) + f"amix=inputs={len(sfx_labels)}:normalize=0[sfxbus]"
        )
        beds.append("[sfxbus]")

    all_in = "[voice]" + "".join(beds)
    filters.append(
        f"{all_in}amix=inputs={1 + len(beds)}:normalize=0:duration=first,"
        f"apad=whole_dur={total:.3f},atrim=duration={total:.3f},"
        f"loudnorm=I={loudness_lufs}:TP=-1.0:LRA=11,aresample={AUDIO_RATE}[out]"
    )
    await run(
        [*_ff(), *inputs, "-filter_complex", ";".join(filters), "-map", "[out]",
         "-ar", str(AUDIO_RATE), "-ac", "2", "-c:a", "pcm_s16le", dst]
    )


# ---------------------------------------------------------------- final encode


def _escape_filter_path(p: Path) -> str:
    s = p.resolve().as_posix()
    return s.replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'").replace(",", "\\,")


async def encode_final(
    video: Path,
    audio: Path,
    dst: Path,
    *,
    codec: str = "h264",
    crf: int = 18,
    preset: str = "medium",
    fps: int = 30,
    audio_bitrate: str = "192k",
    subtitles_ass: Path | None = None,
    fonts_dir: Path | None = None,
) -> None:
    vf = []
    if subtitles_ass is not None:
        sub = f"subtitles=filename='{_escape_filter_path(subtitles_ass)}'"
        if fonts_dir:
            sub += f":fontsdir='{_escape_filter_path(fonts_dir)}'"
        vf.append(sub)
    vf.append(f"format={INTERMEDIATE_PIX_FMT}")
    vcodec = ["-c:v", "libx264", "-profile:v", "high"] if codec == "h264" else ["-c:v", "libx265", "-tag:v", "hvc1"]
    await run(
        [
            *_ff(), "-i", video, "-i", audio, "-map", "0:v:0", "-map", "1:a:0",
            "-vf", ",".join(vf), *vcodec, "-preset", preset, "-crf", str(crf), "-r", str(fps),
            "-g", str(fps * 2), "-c:a", "aac", "-b:a", audio_bitrate, "-ar", str(AUDIO_RATE),
            "-movflags", "+faststart", "-shortest", dst,
        ]
    )


async def extract_frame(src: Path, dst: Path, at: float = 0.0, width: int = 480) -> None:
    await run([*_ff(), "-ss", f"{at:.3f}", "-i", src, "-frames:v", "1", "-vf", f"scale={width}:-2", dst])
