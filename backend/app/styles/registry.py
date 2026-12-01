"""Visual style registry and render profiles (configurable data, not hardcoded logic)."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from fractions import Fraction


@dataclass(frozen=True)
class VisualStyle:
    slug: str
    name: str
    description: str
    prompt_prefix: str
    negative_prompt: str = "blurry, low quality, distorted anatomy, watermark, text artifacts"
    palette_hint: str = ""


_STYLES = [
    VisualStyle("cinematic-3d", "Cinematic 3D",
                "Film-grade CGI with dramatic lighting and shallow depth of field.",
                "cinematic 3D CGI render, physically based lighting, volumetric light, "
                "anamorphic lens, shallow depth of field, high detail", palette_hint="teal and orange"),
    VisualStyle("realistic-3d", "Realistic 3D", "Photoreal 3D rendering.",
                "photorealistic 3D render, ray-traced global illumination, realistic materials, 8k detail"),
    VisualStyle("family-animation", "Family Animation",
                "Warm, expressive feature-animation look with appealing stylized characters (original designs).",
                "stylized 3D feature animation, soft subsurface skin, expressive original characters, "
                "warm bounce light, vibrant colors"),
    VisualStyle("stylized-cartoon", "Stylized Cartoon", "Bold shapes, toon shading.",
                "stylized cartoon 3D, toon shading, bold outlines, playful proportions"),
    VisualStyle("low-poly", "Low Poly", "Faceted geometric low-poly look.",
                "low-poly 3D, flat shaded facets, geometric minimal, soft gradient sky"),
    VisualStyle("futuristic-cgi", "Futuristic CGI", "Sleek sci-fi tech aesthetic.",
                "futuristic CGI, holographic interfaces, neon rim lighting, glossy materials"),
    VisualStyle("documentary-viz", "Documentary Visualization",
                "Clean explanatory 3D visualization for documentaries.",
                "documentary 3D visualization, clean infographic overlays, cutaway diagrams, neutral lighting"),
    VisualStyle("educational-3d", "Educational 3D", "Clear, friendly explanatory visuals.",
                "educational 3D animation, clear readable shapes, labeled components, bright even lighting"),
    VisualStyle("science-viz", "Science Visualization", "Microscopic to cosmic scientific imagery.",
                "scientific 3D visualization, accurate scale cues, macro detail, dark background, glow accents"),
    VisualStyle("historical-viz", "Historical Visualization", "Period-accurate reconstructions.",
                "historically accurate 3D reconstruction, period architecture and costume, natural light, "
                "atmospheric haze"),
    VisualStyle("fantasy", "Fantasy", "Epic magical worlds.",
                "epic fantasy 3D, painterly lighting, magical particles, grand scale environments"),
    VisualStyle("sci-fi", "Sci-Fi", "Space and future worlds.",
                "sci-fi 3D, hard surface design, space vistas, cinematic scale, lens flares"),
]
_STYLE_BY_SLUG = {s.slug: s for s in _STYLES}


def list_styles() -> list[VisualStyle]:
    return list(_STYLES)


def get_style(slug: str) -> VisualStyle:
    try:
        return _STYLE_BY_SLUG[slug]
    except KeyError as exc:
        raise KeyError(f"Unknown visual style: {slug}") from exc


# ---------------------------------------------------------------- aspect ratios & profiles

ASPECT_RATIOS = {
    "16:9": "YouTube landscape",
    "9:16": "YouTube Shorts / vertical",
    "1:1": "Square",
    "4:5": "Portrait feed",
    "21:9": "Cinematic ultrawide",
}


def aspect_fraction(aspect: str) -> Fraction:
    w, h = aspect.split(":")
    return Fraction(int(w), int(h))


@dataclass(frozen=True)
class RenderProfile:
    slug: str
    name: str
    width: int
    height: int
    fps: int = 30
    video_codec: str = "h264"  # h264 | h265
    crf: int = 18
    preset: str = "medium"
    audio_bitrate: str = "192k"
    sample_rate: int = 48000
    loudness_lufs: float = -14.0

    @property
    def aspect(self) -> str:
        f = Fraction(self.width, self.height)
        return f"{f.numerator}:{f.denominator}"

    def to_dict(self) -> dict:
        return asdict(self) | {"aspect": self.aspect}


_PROFILES = [
    RenderProfile("youtube-1080p", "YouTube 1080p (16:9)", 1920, 1080),
    RenderProfile("youtube-720p", "YouTube 720p (16:9)", 1280, 720),
    RenderProfile("youtube-4k", "YouTube 4K (16:9)", 3840, 2160, crf=20, preset="slow"),
    RenderProfile("shorts-1080", "YouTube Shorts (9:16)", 1080, 1920),
    RenderProfile("square-1080", "Square (1:1)", 1080, 1080),
    RenderProfile("portrait-4x5", "Portrait (4:5)", 1080, 1350),
    # Small profile for fast previews and tests.
    RenderProfile("preview-360p", "Preview 360p (16:9)", 640, 360, fps=24, crf=28, preset="veryfast",
                  audio_bitrate="96k"),
    RenderProfile("preview-vertical", "Preview vertical (9:16)", 360, 640, fps=24, crf=28,
                  preset="veryfast", audio_bitrate="96k"),
]
_PROFILE_BY_SLUG = {p.slug: p for p in _PROFILES}


def list_profiles() -> list[RenderProfile]:
    return list(_PROFILES)


def get_profile(slug: str) -> RenderProfile:
    try:
        return _PROFILE_BY_SLUG[slug]
    except KeyError as exc:
        raise KeyError(f"Unknown render profile: {slug}") from exc


def profile_from_dict(d: dict) -> RenderProfile:
    d = {k: v for k, v in d.items() if k != "aspect"}
    return RenderProfile(**d)
