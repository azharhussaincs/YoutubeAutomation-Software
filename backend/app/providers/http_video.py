"""Generic HTTP video adapter - "Studio Video Protocol v1".

Lets any custom inference server (a local video model behind FastAPI, a GPU box,
or a thin wrapper around a cloud video API) plug in without changing the pipeline.

    POST {base}/generate      JSON VideoRequest (+ init_image_b64, reference_images_b64)
         -> {"job_id": "..."}                    (async)   or
         -> {"video_b64": "...", "model_version": "..."} (sync)
    GET  {base}/jobs/{job_id}
         -> {"status": "queued|running|completed|failed", "progress": 0..1,
             "video_url": "...", "video_b64": "...", "error": "...", "model_version": "..."}
    GET  {base}/health -> {"status": "ok", "version": "...", "models": [...]}

The same protocol shape is reused by `http_image` style servers via `/generate`.
"""

from __future__ import annotations

import asyncio
import base64
import time
import uuid
from dataclasses import asdict
from pathlib import Path
from typing import Any

import httpx

from app.providers.base import (
    Capabilities,
    DiscoveredModel,
    GeneratedMedia,
    HealthResult,
    ProviderError,
    VideoProvider,
    VideoRequest,
)
from app.providers.http import Timer, health_from_exception, make_client, raise_for, wrap_transport_error


def _b64(p: Path) -> str:
    return base64.b64encode(p.read_bytes()).decode()


class HTTPVideo(VideoProvider):
    adapter = "http_video"
    version = 1

    def capabilities(self) -> Capabilities:
        cfg = self.ctx.model_config
        return Capabilities(max_clip_seconds=cfg.get("max_clip_seconds"),
                            aspect_ratios=cfg.get("aspect_ratios", ["16:9", "9:16", "1:1"]),
                            reference_images=bool(cfg.get("reference_images", False)),
                            notes="Studio Video Protocol v1 over HTTP")

    def _client(self) -> httpx.AsyncClient:
        return make_client(self.ctx)

    async def health_check(self) -> HealthResult:
        try:
            async with self._client() as c:
                with Timer() as t:
                    r = await c.get("/health")
            raise_for(r, "health")
            d = r.json()
        except Exception as exc:  # noqa: BLE001
            return health_from_exception(exc)
        return HealthResult("online" if d.get("status") in ("ok", "online") else "offline",
                            str(d.get("detail", "")), t.ms, d.get("version"))

    async def discover_models(self) -> list[DiscoveredModel]:
        async with self._client() as c:
            r = await c.get("/health")
        raise_for(r, "health")
        return [DiscoveredModel(m, "video", m) for m in r.json().get("models", [])]

    async def generate(self, request: VideoRequest, out_dir: Path) -> GeneratedMedia:
        body: dict[str, Any] = {k: v for k, v in asdict(request).items()
                                if k not in ("init_image", "reference_images", "extra")}
        body |= {"model": self.model, "extra": self.ctx.model_config.get("params", {}) | request.extra}
        if request.init_image:
            body["init_image_b64"] = _b64(request.init_image)
        if request.reference_images and self.capabilities().reference_images:
            body["reference_images_b64"] = [_b64(p) for p in request.reference_images[:4]]
        poll_s = float(self.ctx.provider_config.get("poll_seconds", 3))
        deadline = time.monotonic() + float(self.ctx.provider_config.get("max_wait_seconds", 3600))
        async with self._client() as c:
            try:
                r = await c.post("/generate", json=body)
                raise_for(r, "video submit")
                data = r.json()
                while "job_id" in data and data.get("status") not in ("completed", "failed"):
                    if time.monotonic() > deadline:
                        raise ProviderError("Video generation timed out", retryable=True, kind="unavailable")
                    await asyncio.sleep(poll_s)
                    r = await c.get(f"/jobs/{data['job_id']}")
                    raise_for(r, "video status")
                    data = r.json() | {"job_id": data["job_id"]}
                if data.get("status") == "failed":
                    raise ProviderError(f"Video server failed: {data.get('error', 'unknown')}", retryable=True)
                out = out_dir / f"clip_{uuid.uuid4().hex}.mp4"
                if data.get("video_b64"):
                    out.write_bytes(base64.b64decode(data["video_b64"]))
                elif data.get("video_url"):
                    dl = await c.get(data["video_url"])
                    raise_for(dl, "video download")
                    out.write_bytes(dl.content)
                else:
                    raise ProviderError("Video server returned no video", kind="invalid_output")
            except httpx.HTTPError as exc:
                raise wrap_transport_error(exc, "video generation") from exc
        self._last_model_version = data.get("model_version")
        return GeneratedMedia(out, "video/mp4", self.name, self.model, request.seed,
                              meta={"server_job_id": data.get("job_id")})
