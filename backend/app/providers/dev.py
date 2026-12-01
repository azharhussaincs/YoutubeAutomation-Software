"""Development providers.

THESE ARE NOT AI GENERATORS. They produce real, valid, deterministic media with
FFmpeg (labelled "DEV PREVIEW") so the full production pipeline — planning,
timing, subtitles, mixing, assembly, QC — can run and be tested end to end
without paid APIs or GPUs. Every asset they create is flagged
`is_dev_placeholder=True` and the UI shows it as such.
"""

from __future__ import annotations

import hashlib
import math
import random
import re
import subprocess
import textwrap
import uuid
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.config import get_settings
from app.languages.registry import estimate_speech_seconds, get_language
from app.media.ffmpeg import AUDIO_RATE, run
from app.providers.base import (
    Capabilities,
    CostEstimate,
    GeneratedMedia,
    HealthResult,
    ImageProvider,
    ImageRequest,
    LLMProvider,
    MusicProvider,
    MusicRequest,
    SFXProvider,
    SFXRequest,
    SpeechResult,
    StructuredRequest,
    StructuredResult,
    T,
    TextRequest,
    TextResult,
    TTSProvider,
    TTSRequest,
    VideoProvider,
    VideoRequest,
)

DEV_MODEL = "dev-ffmpeg-1"


@lru_cache
def _font_file(bold: bool = True) -> str | None:
    try:
        pattern = "DejaVu Sans:bold" if bold else "DejaVu Sans"
        out = subprocess.run(["fc-match", "-f", "%{file}", pattern], capture_output=True, text=True, timeout=5)
        path = out.stdout.strip()
        return path if path and Path(path).exists() else None
    except (OSError, subprocess.SubprocessError):
        return None


def _color_from(text: str, offset: int = 0) -> str:
    h = hashlib.sha256(text.encode()).digest()
    r, g, b = (h[offset] // 2 + 20, h[offset + 1] // 2 + 20, h[offset + 2] // 2 + 40)
    return f"0x{r:02x}{g:02x}{b:02x}"


def _drawtext_escape(s: str) -> str:
    return (
        s.replace("\\", "\\\\").replace(":", "\\:").replace("'", "’").replace("%", "\\%")
        .replace(",", "\\,").replace("[", "(").replace("]", ")").replace(";", "\\;")
    )


def _ff() -> list[str]:
    return [get_settings().ffmpeg_bin, "-hide_banner", "-nostdin", "-y", "-loglevel", "error"]


# ---------------------------------------------------------------- LLM (deterministic planner)


class DevLLM(LLMProvider):
    adapter = "dev"
    """Deterministic planner that returns schema-valid plans derived from the inputs.

    It does not 'write' a real script: narration lines are templated so their
    length matches the requested duration, which exercises pacing and timing.
    """

    name = "dev"
    model = "dev-planner-1"

    def capabilities(self) -> Capabilities:
        return Capabilities(is_dev=True, notes="Deterministic templated planner for development and tests")

    def estimate_cost(self, input_tokens: int, output_tokens: int) -> CostEstimate:
        return CostEstimate(0.0, "request", "dev provider is free")

    async def generate(self, request: TextRequest) -> TextResult:
        return TextResult(text=f"[dev planner] {request.prompt[:200]}")

    async def generate_structured(self, request: StructuredRequest[T]) -> StructuredResult[T]:
        handler = getattr(self, f"_task_{request.task}", None)
        if handler is None:
            raise NotImplementedError(f"DevLLM has no task '{request.task}'")
        data = handler(request.context)
        return StructuredResult(output=request.schema.model_validate(data))

    # -- tasks

    @staticmethod
    def _topic(ctx: dict[str, Any]) -> str:
        prompts = ctx.get("prompts") or [ctx.get("title", "the topic")]
        first = re.sub(r"\s+", " ", prompts[0]).strip()
        return first[:160]

    def _task_brief(self, ctx: dict[str, Any]) -> dict[str, Any]:
        topic = self._topic(ctx)
        return {
            "working_title": ctx.get("title") or topic[:80],
            "logline": f"A {ctx.get('duration_label', '')} {ctx.get('style_name', '3D')} video: {topic}",
            "audience": "General YouTube audience, curious viewers aged 16+",
            "tone": "Clear, engaging, cinematic",
            "narrative_approach": "Documentary narration with illustrative 3D sequences",
            "key_messages": [p[:120] for p in (ctx.get("prompts") or [topic])][:8],
            "visual_direction": ctx.get("style_prompt", ""),
            "audio_direction": "Warm narrator voice, ambient score that ducks under narration, subtle SFX",
            "originality_notes": "All script text, visuals and music are generated for this project.",
        }

    def _task_outline(self, ctx: dict[str, Any]) -> dict[str, Any]:
        total = float(ctx["target_duration_s"])
        prompts: list[str] = ctx.get("prompts") or [self._topic(ctx)]
        start_index = int(ctx.get("prompt_offset", 0))
        if len(prompts) > 1:
            chapters = [
                {"title": f"Part {i + 1}: {p[:60]}", "summary": p, "target_duration_s": total / len(prompts),
                 "prompt_index": start_index + i}
                for i, p in enumerate(prompts)
            ]
        else:
            n = max(1, min(40, round(total / 90)))
            chapters = [
                {"title": f"Chapter {i + 1}", "summary": f"Part {i + 1} of {n}: {prompts[0][:200]}",
                 "target_duration_s": total / n, "prompt_index": start_index}
                for i in range(n)
            ]
        existing_chars = ctx.get("existing_characters") or []
        characters = [] if existing_chars else [{
            "key": "guide", "name": "Nova", "role": "on-screen guide",
            "description": "A friendly holographic guide who appears in key moments",
            "appearance": "translucent blue humanoid figure with soft glowing edges",
            "clothing": "sleek light-woven suit", "colors": "cyan, white", "personality": "curious, warm",
            "age_category": "adult",
        }]
        environments = [
            {"key": "main_set", "name": "Main set", "description": f"Primary setting for: {prompts[0][:120]}",
             "lighting": "soft key light with rim highlights", "time_of_day": "dusk", "weather": "clear",
             "palette": "deep blue, amber accents"},
            {"key": "detail_lab", "name": "Detail lab", "description": "Abstract space for close-up explanations",
             "lighting": "even studio lighting", "time_of_day": "n/a", "weather": "n/a",
             "palette": "graphite, cyan"},
        ]
        return {"chapters": chapters, "characters": characters, "environments": environments,
                "music_moods": ["curious", "tense", "hopeful"]}

    def _task_chapter(self, ctx: dict[str, Any]) -> dict[str, Any]:
        budget = float(ctx["chapter"]["target_duration_s"])
        max_shot = float(ctx.get("max_shot_s", 6.0))
        lang = ctx.get("language", "en")
        envs = [e["key"] for e in ctx.get("environments", [])] or ["main_set"]
        chars = [c["key"] for c in ctx.get("characters", [])]
        n_scenes = max(1, round(budget / 40))
        scene_budget = budget / n_scenes
        rnd = random.Random(ctx["chapter"]["title"])
        cams = [("wide", "slow push-in"), ("medium", "pan right"), ("close-up", "static"),
                ("aerial", "pull-out"), ("medium", "orbit"), ("wide", "pan left")]
        scenes = []
        chapter_no = int(ctx.get("chapter_index", 0)) + 1
        for si in range(n_scenes):
            n_shots = max(1, math.ceil(scene_budget / max_shot))
            shot_d = scene_budget / n_shots
            shots = []
            for sh in range(n_shots):
                shot_type, move = cams[(si + sh) % len(cams)]
                line = _filler_text(lang, shot_d * 0.85, f"{ctx['chapter']['summary']}", chapter_no, si + 1, sh + 1)
                shots.append({
                    "action": f"{ctx['chapter']['title']} - scene {si + 1}, shot {sh + 1}: "
                              f"{ctx['chapter']['summary'][:140]}",
                    "camera": {"shot_type": shot_type, "movement": move, "lens": "35mm"},
                    "characters": chars[:1] if chars and sh % 3 == 0 else [],
                    "target_duration_s": round(shot_d, 2),
                    "lines": [{"speaker": "narrator", "text": line, "delivery": "calm, clear"}],
                    "sfx": ["soft whoosh"] if sh == 0 else [],
                    "transition_in": "fade_from_black" if (si == 0 and sh == 0 and chapter_no == 1)
                    else ("crossfade" if sh == 0 else "cut"),
                })
            scenes.append({
                "title": f"Scene {si + 1}", "summary": ctx["chapter"]["summary"][:200],
                "environment": envs[rnd.randrange(len(envs))], "mood": rnd.choice(["curious", "tense", "hopeful"]),
                "continuity": "Keep lighting and palette consistent with the environment bible.",
                "shots": shots,
            })
        return {"scenes": scenes, "chapter_summary_for_continuity": ctx["chapter"]["summary"][:300]}

    def _task_translate(self, ctx: dict[str, Any]) -> dict[str, Any]:
        target = ctx["target_language"]
        return {"lines": [{"id": l["id"], "text": f"[{target}] {l['text']}"} for l in ctx["lines"]]}

    def _task_metadata(self, ctx: dict[str, Any]) -> dict[str, Any]:
        title = ctx.get("title", "Untitled")
        words = [w.lower() for w in re.findall(r"[A-Za-z]{4,}", " ".join(ctx.get("prompts", [title])))]
        tags = list(dict.fromkeys(words))[:12]
        return {
            "title": title[:100],
            "description": f"{ctx.get('logline', title)}\n\nCreated with original AI-assisted 3D visuals.",
            "tags": tags,
            "hashtags": [f"#{t}" for t in tags[:3]],
            "thumbnail_prompt": f"Bold cinematic 3D key art for '{title}', high contrast, single focal subject",
        }


_FILLER = {
    "en": "This development narration stands in for the real script and keeps the pacing of the final video.",
}


def _filler_text(lang: str, seconds: float, summary: str, ch: int, sc: int, sh: int) -> str:
    """Produce narration whose estimated spoken length roughly matches `seconds`."""
    base = f"Chapter {ch}, scene {sc}, shot {sh}. {summary.strip()}"
    filler = _FILLER.get(lang, _FILLER["en"])
    text = base
    while estimate_speech_seconds(text, lang) < seconds:
        text += " " + filler
    words = text.split()
    while len(words) > 4 and estimate_speech_seconds(" ".join(words), lang) > seconds * 1.15:
        words.pop()
    out = " ".join(words).rstrip(",;:")
    return out if out.endswith((".", "!", "?")) else out + "."


# ---------------------------------------------------------------- image


class DevImage(ImageProvider):
    adapter = "dev"
    name = "dev"
    model = DEV_MODEL

    def capabilities(self) -> Capabilities:
        return Capabilities(aspect_ratios=["*"], reference_images=False, is_dev=True,
                            notes="Title-card keyframes rendered with FFmpeg")

    def estimate_cost(self, count: int) -> CostEstimate:
        return CostEstimate(0.0, "image", "dev provider is free")

    async def generate(self, request: ImageRequest, out_dir: Path) -> GeneratedMedia:
        out = out_dir / f"img_{uuid.uuid4().hex}.png"
        w, h = request.width, request.height
        c1, c2 = _color_from(request.prompt), _color_from(request.prompt, 5)
        wrap = max(20, int(w / (h * 0.03) / 0.6)) if w else 40
        body = "\n".join(textwrap.wrap(request.prompt, width=min(wrap, 70))[:6])
        font = _font_file()
        fontopt = f"fontfile='{font}':" if font else ""
        fs_big, fs = max(14, h // 18), max(10, h // 34)
        vf = (
            f"drawtext={fontopt}text='DEV PREVIEW':x=(w-tw)/2:y=h*0.08:fontsize={fs_big}:fontcolor=white@0.85,"
            f"drawtext={fontopt}text='{_drawtext_escape(request.label or 'shot')}':x=(w-tw)/2:y=h*0.2:"
            f"fontsize={fs}:fontcolor=white@0.9,"
            f"drawtext={fontopt}text='{_drawtext_escape(body)}':x=(w-tw)/2:y=h*0.35:fontsize={fs}:"
            f"fontcolor=white@0.75:line_spacing={fs // 3}"
        )
        await run([
            *_ff(), "-f", "lavfi", "-i",
            f"gradients=s={w}x{h}:c0={c1}:c1={c2}:x0=0:y0=0:x1={w}:y1={h}:seed={request.seed % 2**31}",
            "-vf", vf, "-frames:v", "1", out,
        ])
        return GeneratedMedia(out, "image/png", self.name, self.model, request.seed, is_dev=True)


# ---------------------------------------------------------------- video


def _camera_zoompan(camera: dict[str, Any], frames: int, w: int, h: int) -> str:
    move = str(camera.get("movement", "static")).lower()
    f = max(frames, 1)
    if "push" in move or "zoom in" in move:
        z, x, y = f"1+0.25*on/{f}", "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"
    elif "pull" in move or "zoom out" in move:
        z, x, y = f"1.25-0.25*on/{f}", "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"
    elif "pan left" in move:
        z, x, y = "1.2", f"(iw-iw/zoom)*(1-on/{f})", "ih/2-(ih/zoom/2)"
    elif "pan" in move or "orbit" in move or "track" in move:
        z, x, y = "1.2", f"(iw-iw/zoom)*on/{f}", "ih/2-(ih/zoom/2)"
    elif "crane" in move or "tilt" in move:
        z, x, y = "1.2", "iw/2-(iw/zoom/2)", f"(ih-ih/zoom)*(1-on/{f})"
    else:
        z, x, y = f"1+0.04*on/{f}", "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"
    return f"zoompan=z='{z}':x='{x}':y='{y}':d={f}:s={w}x{h}"


class DevVideo(VideoProvider):
    adapter = "dev"
    name = "dev"
    model = DEV_MODEL

    def capabilities(self) -> Capabilities:
        return Capabilities(max_clip_seconds=None, aspect_ratios=["*"], reference_images=False, is_dev=True,
                            notes="Animates the keyframe with camera moves (Ken Burns) via FFmpeg")

    def estimate_cost(self, seconds: float) -> CostEstimate:
        return CostEstimate(0.0, "second", "dev provider is free")

    async def generate(self, request: VideoRequest, out_dir: Path) -> GeneratedMedia:
        if request.init_image is None:
            raise ValueError("DevVideo requires an init_image (keyframe)")
        out = out_dir / f"clip_{uuid.uuid4().hex}.mp4"
        frames = max(1, round(request.duration_s * request.fps))
        # Upscale first so zoompan has pixels to work with and does not jitter.
        zp = _camera_zoompan(request.camera, frames, request.width, request.height)
        vf = f"scale={request.width * 2}:{request.height * 2},{zp},fps={request.fps},format=yuv420p"
        await run([
            *_ff(), "-loop", "1", "-i", request.init_image, "-vf", vf, "-frames:v", str(frames),
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-r", str(request.fps), out,
        ])
        return GeneratedMedia(out, "video/mp4", self.name, self.model, request.seed, is_dev=True)


# ---------------------------------------------------------------- TTS


class DevTTS(TTSProvider):
    adapter = "dev"
    """Synthesizes a speech-like tone pattern, one 'syllable burst' per word.

    The audio is real and its word timings are exact for that audio, so the
    subtitle/timeline pipeline is exercised faithfully. It is not speech.
    """

    name = "dev"
    model = "dev-tone-voice-1"

    VOICES = [
        {"id": "dev-narrator", "name": "Dev Narrator", "gender": "neutral"},
        {"id": "dev-low", "name": "Dev Low", "gender": "male"},
        {"id": "dev-high", "name": "Dev High", "gender": "female"},
    ]

    def capabilities(self) -> Capabilities:
        return Capabilities(languages=[], voices=self.VOICES, word_timings=True, is_dev=True,
                            notes="Tone bursts per word with exact word timings; not real speech")

    def estimate_cost(self, characters: int) -> CostEstimate:
        return CostEstimate(0.0, "character", "dev provider is free")

    async def synthesize(self, request: TTSRequest, out_dir: Path) -> SpeechResult:
        lang = get_language(request.language)
        tokens = request.text.split()
        if lang.chars_per_minute or len(tokens) <= 1:
            # Languages without spaces: treat each group of 2 chars as a unit
            chars = [c for c in request.text if not c.isspace()]
            tokens = ["".join(chars[i : i + 2]) for i in range(0, len(chars), 2)] or [request.text]
        total = estimate_speech_seconds(request.text, request.language)
        per = total / max(1, len(tokens))
        base_freq = {"dev-low": 140, "dev-high": 260}.get(request.voice_id or "", 190)
        timings: list[dict[str, Any]] = []
        exprs: list[str] = []
        t = 0.0
        for tok in tokens:
            dur = per * 0.82
            timings.append({"word": tok, "start": round(t, 3), "end": round(t + dur, 3)})
            exprs.append(f"between(t,{t:.3f},{t + dur:.3f})")
            t += per
        gate = "+".join(exprs) if exprs else "0"
        expr = f"0.35*({gate})*sin(2*PI*{base_freq}*t)*(0.6+0.4*sin(2*PI*4*t))"
        out = out_dir / f"tts_{uuid.uuid4().hex}.wav"
        await run([
            *_ff(), "-f", "lavfi", "-i", f"aevalsrc='{expr}':s={AUDIO_RATE}:d={t:.3f}",
            "-ac", "1", "-c:a", "pcm_s16le", out,
        ])
        media = GeneratedMedia(out, "audio/wav", self.name, self.model, is_dev=True,
                               meta={"voice_id": request.voice_id or "dev-narrator"})
        return SpeechResult(media=media, word_timings=timings)


# ---------------------------------------------------------------- music


class DevMusic(MusicProvider):
    adapter = "dev"
    name = "dev"
    model = "dev-pad-1"

    def capabilities(self) -> Capabilities:
        return Capabilities(is_dev=True, notes="Synth pad chord loops via FFmpeg")

    def estimate_cost(self, seconds: float) -> CostEstimate:
        return CostEstimate(0.0, "second", "dev provider is free")

    async def generate(self, request: MusicRequest, out_dir: Path) -> GeneratedMedia:
        roots = {"tense": 110.0, "hopeful": 196.0, "curious": 146.83, "epic": 98.0, "calm": 174.61}
        root = roots.get(request.mood.lower(), 130.81)
        fifth, octave = root * 1.5, root * 2
        third = root * (1.2 if request.mood.lower() in ("tense", "sad") else 1.25)
        d = max(4.0, min(request.duration_s, 120.0))
        expr = (
            f"0.08*(sin(2*PI*{root}*t)+0.7*sin(2*PI*{third}*t)+0.6*sin(2*PI*{fifth}*t)"
            f"+0.3*sin(2*PI*{octave}*t))*(0.75+0.25*sin(2*PI*0.25*t))"
        )
        out = out_dir / f"music_{uuid.uuid4().hex}.wav"
        await run([
            *_ff(), "-f", "lavfi", "-i", f"aevalsrc='{expr}|{expr}':s={AUDIO_RATE}:d={d:.3f}",
            "-c:a", "pcm_s16le", out,
        ])
        return GeneratedMedia(out, "audio/wav", self.name, self.model, request.seed, is_dev=True,
                              meta={"mood": request.mood, "loopable": True})


class DevSFX(SFXProvider):
    adapter = "dev"
    name = "dev"
    model = "dev-noise-1"

    def capabilities(self) -> Capabilities:
        return Capabilities(is_dev=True, notes="Filtered noise sweeps via FFmpeg")

    async def generate(self, request: SFXRequest, out_dir: Path) -> GeneratedMedia:
        path = await dev_sfx(request.description, out_dir)
        return GeneratedMedia(path, "audio/wav", self.name, self.model, request.seed, is_dev=True,
                              meta={"description": request.description})


async def _dev_health(self) -> HealthResult:  # noqa: ARG001
    return HealthResult("online", "built-in development provider (FFmpeg)")


for _cls in (DevLLM, DevImage, DevVideo, DevTTS, DevMusic, DevSFX):
    _cls.health_check = _dev_health  # type: ignore[method-assign]


async def dev_sfx(description: str, out_dir: Path) -> Path:
    """Tiny synthesized SFX (noise sweep) for development."""
    out = out_dir / f"sfx_{uuid.uuid4().hex}.wav"
    await run([
        *_ff(), "-f", "lavfi", "-i", f"anoisesrc=d=0.8:c=pink:r={AUDIO_RATE}:a=0.3",
        "-af", "afade=t=in:d=0.2,afade=t=out:st=0.3:d=0.5,highpass=f=300", "-ac", "2", out,
    ])
    return out
