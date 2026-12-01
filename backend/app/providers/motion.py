"""Image animation (procedural, NOT AI video).

Turns a still keyframe into a clip with a camera move (push-in, pan, tilt) using FFmpeg. It is a real,
deterministic production technique, useful when no AI video model is available (for example on CPU-only
machines), but it creates no new content: the motion is a camera move over one image.

It declares `generative=False`, so every asset it makes is recorded and shown as "procedural", never as
AI-generated video.
"""

from __future__ import annotations

import uuid
from pathlib import Path

from app.media.ffmpeg import _ff, run
from app.providers.base import (
    Capabilities,
    CostEstimate,
    GeneratedMedia,
    HealthResult,
    ProviderError,
    VideoProvider,
    VideoRequest,
)
from app.providers.dev import _camera_zoompan


class ImageMotion(VideoProvider):
    adapter = "image_motion"
    version = 1

    def capabilities(self) -> Capabilities:
        return Capabilities(max_clip_seconds=None, aspect_ratios=["*"], reference_images=False, generative=False,
                            modes=["image_animation"],
                            notes="Camera move over the keyframe via FFmpeg. Procedural, not AI video.")

    def estimate_cost(self, seconds: float) -> CostEstimate:
        return CostEstimate(0.0, "second", "local FFmpeg")

    async def health_check(self) -> HealthResult:
        try:
            await run([*_ff()[:-2], "-loglevel", "error", "-version"], timeout=20)
        except Exception as exc:  # noqa: BLE001
            return HealthResult("configuration_error", f"FFmpeg not usable: {exc}")
        return HealthResult("online", "FFmpeg available")

    async def generate(self, request: VideoRequest, out_dir: Path) -> GeneratedMedia:
        if request.init_image is None:
            raise ProviderError("Image animation needs a keyframe (init image)", retryable=False, kind="configuration")
        strength = float(self.ctx.model_config.get("motion_strength", 1.0))
        out = out_dir / f"motion_{uuid.uuid4().hex}.mp4"
        frames = max(1, round(request.duration_s * request.fps))
        camera = dict(request.camera or {})
        if strength <= 0:
            camera["movement"] = "static"
        zp = _camera_zoompan(camera, frames, request.width, request.height)
        vf = f"scale={request.width * 2}:{request.height * 2}:flags=lanczos,{zp},fps={request.fps},format=yuv420p"
        await run([*_ff(), "-loop", "1", "-i", request.init_image, "-vf", vf, "-frames:v", str(frames),
                   "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-r", str(request.fps), out])
        return GeneratedMedia(out, "video/mp4", self.name, self.model, request.seed,
                              meta={"mode": "image_animation", "generative": False,
                                    "movement": camera.get("movement", "")})
