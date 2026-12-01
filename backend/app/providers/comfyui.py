"""ComfyUI adapter (image, and video through custom workflows).

Uses ComfyUI's own HTTP API: POST /upload/image, POST /prompt, GET /history/{id}, GET /view,
GET /queue, POST /interrupt, GET /object_info, GET /system_stats. Nothing here is specific to one
model family: built-in workflows cover Stable-Diffusion-style checkpoints (txt2img, img2img, optional
LoRA such as LCM, optional IP-Adapter reference conditioning). Any other model (SDXL, Flux, video
models such as LTX-Video or Wan) runs through a user-supplied API-format workflow in the model config.

Model config (`ai_models.config`), all optional:
  checkpoint            checkpoint file (default: the model name)
  steps, cfg, sampler, scheduler, denoise (img2img strength, default 0.6)
  lora                  {"name": "lcm-lora-sdv1-5.safetensors", "strength": 1.0}
  reference             {"preset": "STANDARD (medium strength)", "weight": 0.7, "end_at": 1.0}
                        -> enables reference conditioning (needs the IPAdapter_plus nodes)
  native_long_side      generation size on the long edge (default 768); output is resized to the request
  workflow_api          API-format workflow JSON with placeholders {{prompt}} {{negative_prompt}} {{seed}}
                        {{width}} {{height}} {{steps}} {{cfg}} {{init_image}} {{reference_image}}
                        {{duration_s}} {{fps}} {{frames}}
  modes                 declare what a custom workflow does, e.g. ["image_to_video"]
  max_clip_seconds      video workflows: longest clip the workflow can make
Provider config: poll_seconds (1.0), max_wait_seconds (3600), headers.
"""

from __future__ import annotations

import asyncio
import copy
import io
import json
import math
import re
import uuid
from pathlib import Path
from typing import Any

import httpx
from PIL import Image, ImageStat

from app.providers.base import (
    Capabilities,
    DiscoveredModel,
    GeneratedMedia,
    HealthResult,
    ImageProvider,
    ImageRequest,
    Provider,
    ProviderError,
    VideoProvider,
    VideoRequest,
)
from app.providers.http import Timer, health_from_exception, make_client, raise_for, wrap_transport_error

DEFAULT_URL = "http://127.0.0.1:8188"
_PLACEHOLDER = re.compile(r"\{\{(\w+)\}\}")


class _ComfyMixin(Provider):
    adapter = "comfyui"
    version = 1

    def _client(self) -> httpx.AsyncClient:
        return make_client(self.ctx, default_base=DEFAULT_URL)

    async def _req(self, method: str, path: str, what: str, **kw: Any) -> httpx.Response:
        async with self._client() as c:
            try:
                resp = await c.request(method, path, **kw)
            except httpx.HTTPError as exc:
                raise wrap_transport_error(exc, what) from exc
        if resp.status_code == 400 and path == "/prompt":
            raise ProviderError(f"ComfyUI rejected the workflow: {_node_errors(resp)}", retryable=False,
                                kind="configuration")
        raise_for(resp, what)
        return resp

    async def health_check(self) -> HealthResult:
        try:
            with Timer() as t:
                stats = (await self._req("GET", "/system_stats", "system stats")).json()
                ckpts = await self._checkpoints()
        except Exception as exc:  # noqa: BLE001
            return health_from_exception(exc)
        version = (stats.get("system") or {}).get("comfyui_version")
        dev = ", ".join(d.get("type", "?") for d in stats.get("devices", []))
        if self.model and not self.ctx.model_config.get("workflow_api") and self._checkpoint() not in ckpts:
            return HealthResult("configuration_error", f"ComfyUI {version} is up but checkpoint "
                                f"'{self._checkpoint()}' is not installed", t.ms, version)
        return HealthResult("online", f"ComfyUI {version} on {dev or 'unknown device'}, {len(ckpts)} checkpoint(s)",
                            t.ms, version)

    async def _checkpoints(self) -> list[str]:
        info = (await self._req("GET", "/object_info/CheckpointLoaderSimple", "object info")).json()
        try:
            return list(info["CheckpointLoaderSimple"]["input"]["required"]["ckpt_name"][0])
        except (KeyError, IndexError, TypeError):
            return []

    async def _has_node(self, node: str) -> bool:
        async with self._client() as c:
            try:
                r = await c.get(f"/object_info/{node}")
            except httpx.HTTPError:
                return False
        return r.status_code == 200 and node in (r.json() or {})

    async def discover_models(self) -> list[DiscoveredModel]:
        refs = await self._has_node("IPAdapterUnifiedLoader")
        out = []
        for ck in await self._checkpoints():
            cfg: dict[str, Any] = {"checkpoint": ck}
            sd15 = "v1-5" in ck or "sd15" in ck.lower() or "sd-1" in ck.lower()
            if refs and sd15:
                cfg["reference"] = {"preset": "STANDARD (medium strength)", "weight": 0.7}
            out.append(DiscoveredModel(ck, "image", ck, config=cfg, details={"source": "ComfyUI checkpoint"}))
        return out

    def _checkpoint(self) -> str:
        return self.ctx.model_config.get("checkpoint") or self.model

    def model_version(self) -> str | None:
        cfg = self.ctx.model_config
        parts = [self._checkpoint()]
        if cfg.get("lora"):
            parts.append(f"lora={cfg['lora'].get('name')}")
        if cfg.get("workflow_api"):
            parts.append("workflow=" + str(abs(hash(json.dumps(cfg["workflow_api"], sort_keys=True))) % 10**8))
        return "; ".join(parts)

    # ------------------------------------------------------------ queue mechanics

    async def _upload(self, path: Path) -> str:
        with path.open("rb") as f:
            resp = await self._req("POST", "/upload/image", "upload image",
                                   files={"image": (f"studio_{uuid.uuid4().hex[:8]}{path.suffix}", f, "image/png")},
                                   data={"type": "input", "overwrite": "true"})
        d = resp.json()
        return f"{d['subfolder']}/{d['name']}" if d.get("subfolder") else d["name"]

    async def _run(self, graph: dict[str, Any]) -> dict[str, Any]:
        """Queue a workflow and wait for its outputs. Cancels the ComfyUI job if we are cancelled."""
        client_id = uuid.uuid4().hex
        sub = (await self._req("POST", "/prompt", "queue workflow",
                               json={"prompt": graph, "client_id": client_id})).json()
        if sub.get("node_errors"):
            raise ProviderError(f"ComfyUI rejected the workflow: {sub['node_errors']}"[:600], retryable=False,
                                kind="configuration")
        pid = sub["prompt_id"]
        poll = float(self.ctx.provider_config.get("poll_seconds", 1.0))
        deadline = asyncio.get_running_loop().time() + float(self.ctx.provider_config.get("max_wait_seconds", 3600))
        try:
            while True:
                hist = (await self._req("GET", f"/history/{pid}", "job status")).json().get(pid)
                if hist:
                    status = hist.get("status") or {}
                    if status.get("status_str") == "error":
                        raise ProviderError(f"ComfyUI job failed: {_execution_error(status)}"[:600], retryable=False,
                                            kind="error")
                    if status.get("completed", True):
                        self._last_job = {"prompt_id": pid, "status": status.get("status_str")}
                        return hist.get("outputs") or {}
                if asyncio.get_running_loop().time() > deadline:
                    raise ProviderError("ComfyUI job did not finish in time", retryable=True, kind="unavailable")
                await asyncio.sleep(poll)
        except (asyncio.CancelledError, ProviderError):
            await self._cancel(pid)
            raise

    async def _cancel(self, pid: str) -> None:
        try:
            q = (await self._req("GET", "/queue", "queue")).json()
            running = [item[1] for item in q.get("queue_running", [])]
            await self._req("POST", "/queue", "dequeue", json={"delete": [pid]})
            if pid in running:
                await self._req("POST", "/interrupt", "interrupt", json={"prompt_id": pid})
        except Exception:  # noqa: BLE001 - best effort
            pass

    async def _fetch(self, item: dict[str, Any]) -> bytes:
        resp = await self._req("GET", "/view", "download output", params={
            "filename": item["filename"], "subfolder": item.get("subfolder", ""), "type": item.get("type", "output")})
        return resp.content

    # ------------------------------------------------------------ workflows

    def _gen_size(self, width: int, height: int) -> tuple[int, int]:
        long_side = int(self.ctx.model_config.get("native_long_side", 768))
        scale = long_side / max(width, height)
        return (max(64, int(round(width * scale / 8)) * 8), max(64, int(round(height * scale / 8)) * 8))

    def _params(self) -> dict[str, Any]:
        c = self.ctx.model_config
        lcm = bool(c.get("lora")) and "lcm" in str(c["lora"].get("name", "")).lower()
        return {"steps": int(c.get("steps", 6 if lcm else 25)), "cfg": float(c.get("cfg", 1.5 if lcm else 7.0)),
                "sampler": c.get("sampler", "lcm" if lcm else "dpmpp_2m"),
                "scheduler": c.get("scheduler", "sgm_uniform" if lcm else "karras")}

    def _builtin_graph(self, *, prompt: str, negative: str, seed: int, width: int, height: int,
                       init_image: str | None, reference: str | None, denoise: float) -> dict[str, Any]:
        c, p = self.ctx.model_config, self._params()
        g: dict[str, Any] = {"ckpt": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": self._checkpoint()}}}
        model, clip = ["ckpt", 0], ["ckpt", 1]
        if c.get("lora"):
            g["lora"] = {"class_type": "LoraLoader", "inputs": {
                "model": model, "clip": clip, "lora_name": c["lora"]["name"],
                "strength_model": float(c["lora"].get("strength", 1.0)),
                "strength_clip": float(c["lora"].get("strength", 1.0))}}
            model, clip = ["lora", 0], ["lora", 1]
        if reference:
            ref = c.get("reference") or {}
            g["ref_img"] = {"class_type": "LoadImage", "inputs": {"image": reference}}
            g["ipa_loader"] = {"class_type": "IPAdapterUnifiedLoader", "inputs": {
                "model": model, "preset": ref.get("preset", "STANDARD (medium strength)")}}
            g["ipa"] = {"class_type": "IPAdapter", "inputs": {
                "model": ["ipa_loader", 0], "ipadapter": ["ipa_loader", 1], "image": ["ref_img", 0],
                "weight": float(ref.get("weight", 0.7)), "start_at": 0.0, "end_at": float(ref.get("end_at", 1.0)),
                "weight_type": ref.get("weight_type", "standard")}}
            model = ["ipa", 0]
        g["pos"] = {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": clip}}
        g["neg"] = {"class_type": "CLIPTextEncode", "inputs": {"text": negative, "clip": clip}}
        if init_image:
            g["init"] = {"class_type": "LoadImage", "inputs": {"image": init_image}}
            g["init_scaled"] = {"class_type": "ImageScale", "inputs": {
                "image": ["init", 0], "upscale_method": "lanczos", "width": width, "height": height, "crop": "center"}}
            g["latent"] = {"class_type": "VAEEncode", "inputs": {"pixels": ["init_scaled", 0], "vae": ["ckpt", 2]}}
        else:
            g["latent"] = {"class_type": "EmptyLatentImage", "inputs": {"width": width, "height": height, "batch_size": 1}}
        g["sample"] = {"class_type": "KSampler", "inputs": {
            "model": model, "positive": ["pos", 0], "negative": ["neg", 0], "latent_image": ["latent", 0],
            "seed": seed, "steps": p["steps"], "cfg": p["cfg"], "sampler_name": p["sampler"],
            "scheduler": p["scheduler"], "denoise": denoise if init_image else 1.0}}
        g["decode"] = {"class_type": "VAEDecode", "inputs": {"samples": ["sample", 0], "vae": ["ckpt", 2]}}
        g["save"] = {"class_type": "SaveImage", "inputs": {"images": ["decode", 0], "filename_prefix": "studio"}}
        return g

    def _custom_graph(self, values: dict[str, Any]) -> dict[str, Any]:
        def fill(node: Any) -> Any:
            if isinstance(node, dict):
                return {k: fill(v) for k, v in node.items()}
            if isinstance(node, list):
                return [fill(v) for v in node]
            if isinstance(node, str):
                whole = _PLACEHOLDER.fullmatch(node)
                if whole:  # keep the value's type (int seed, float cfg…)
                    return values.get(whole.group(1), node)
                return _PLACEHOLDER.sub(lambda m: str(values.get(m.group(1), m.group(0))), node)
            return node

        graph = fill(copy.deepcopy(self.ctx.model_config["workflow_api"]))
        left = sorted(set(_PLACEHOLDER.findall(json.dumps(graph))))
        if left:
            raise ProviderError(f"Workflow placeholders without a value: {left}", retryable=False, kind="configuration")
        return graph


class ComfyImage(_ComfyMixin, ImageProvider):
    def capabilities(self) -> Capabilities:
        c = self.ctx.model_config
        modes = c.get("modes") or (["text_to_image", "image_to_image"]
                                   + (["reference_conditioning"] if c.get("reference") else []))
        return Capabilities(aspect_ratios=["*"], reference_images="reference_conditioning" in modes, modes=modes,
                            notes="ComfyUI workflow" + (" (custom)" if c.get("workflow_api") else ""))

    async def generate(self, request: ImageRequest, out_dir: Path) -> GeneratedMedia:
        c = self.ctx.model_config
        gw, gh = self._gen_size(request.width, request.height)
        init = request.extra.get("init_image")
        refs = [Path(p) for p in request.reference_images][:1]
        use_ref = bool(refs) and self.capabilities().reference_images
        init_name = await self._upload(Path(init)) if init else None
        ref_name = await self._upload(refs[0]) if use_ref else None
        denoise = float(request.extra.get("denoise", c.get("denoise", 0.6)))
        if c.get("workflow_api"):
            p = self._params()
            graph = self._custom_graph({
                "prompt": request.prompt, "negative_prompt": request.negative_prompt, "seed": request.seed,
                "width": gw, "height": gh, "steps": p["steps"], "cfg": p["cfg"], "denoise": denoise,
                "init_image": init_name or "", "reference_image": ref_name or ""})
        else:
            graph = self._builtin_graph(prompt=request.prompt, negative=request.negative_prompt, seed=request.seed,
                                        width=gw, height=gh, init_image=init_name, reference=ref_name, denoise=denoise)
        outputs = await self._run(graph)
        item = next((img for o in outputs.values() for img in o.get("images", [])), None)
        if item is None:
            raise ProviderError("ComfyUI finished without an image output", retryable=False, kind="invalid_output")
        data = await self._fetch(item)
        img = validate_image(data)
        native = img.size
        if img.size != (request.width, request.height):
            img = img.resize((request.width, request.height), Image.Resampling.LANCZOS)
        out = out_dir / f"comfy_{uuid.uuid4().hex}.png"
        img.save(out, "PNG")
        return GeneratedMedia(out, "image/png", self.name, self.model, request.seed, meta={
            "comfy_prompt_id": getattr(self, "_last_job", {}).get("prompt_id"),
            "generated_size": f"{native[0]}x{native[1]}", "output_size": f"{request.width}x{request.height}",
            "resized": native != (request.width, request.height),
            "mode": "image_to_image" if init_name else "text_to_image",
            "reference_conditioned": bool(ref_name),
            "references_ignored": len(request.reference_images) - (1 if ref_name else 0),
            "params": self._params() | {"denoise": denoise if init_name else 1.0}})


class ComfyVideo(_ComfyMixin, VideoProvider):
    """Video through a custom ComfyUI workflow (e.g. LTX-Video or Wan image-to-video)."""

    def capabilities(self) -> Capabilities:
        c = self.ctx.model_config
        return Capabilities(max_clip_seconds=c.get("max_clip_seconds"), aspect_ratios=["*"],
                            reference_images=False, modes=c.get("modes", ["image_to_video"]),
                            notes="ComfyUI video workflow")

    async def generate(self, request: VideoRequest, out_dir: Path) -> GeneratedMedia:
        c = self.ctx.model_config
        if not c.get("workflow_api"):
            raise ProviderError("ComfyUI video needs a workflow_api in the model config", retryable=False,
                                kind="configuration")
        modes = self.capabilities().modes
        if request.init_image is None and "text_to_video" not in modes:
            raise ProviderError("This workflow needs an init image (image_to_video)", retryable=False,
                                kind="configuration")
        init_name = await self._upload(request.init_image) if request.init_image and "image_to_video" in modes else ""
        gw, gh = self._gen_size(request.width, request.height)
        p = self._params()
        graph = self._custom_graph({
            "prompt": request.prompt, "negative_prompt": request.negative_prompt, "seed": request.seed,
            "width": gw, "height": gh, "steps": p["steps"], "cfg": p["cfg"], "init_image": init_name,
            "duration_s": request.duration_s, "fps": request.fps,
            "frames": int(math.ceil(request.duration_s * request.fps)) + 1})
        outputs = await self._run(graph)
        item = next((v for o in outputs.values() for key in ("videos", "gifs", "images") for v in o.get(key, [])
                     if str(v.get("filename", "")).lower().endswith((".mp4", ".webm", ".mov", ".gif", ".webp"))), None)
        if item is None:
            raise ProviderError("ComfyUI finished without a video output", retryable=False, kind="invalid_output")
        ext = Path(item["filename"]).suffix.lower()
        out = out_dir / f"comfy_{uuid.uuid4().hex}{ext}"
        out.write_bytes(await self._fetch(item))
        mime = {".mp4": "video/mp4", ".webm": "video/webm", ".mov": "video/quicktime", ".gif": "image/gif",
                ".webp": "image/webp"}[ext]
        return GeneratedMedia(out, mime, self.name, self.model, request.seed, meta={
            "comfy_prompt_id": getattr(self, "_last_job", {}).get("prompt_id"),
            "mode": "image_to_video" if init_name else "text_to_video", "generated_size": f"{gw}x{gh}"})


def validate_image(data: bytes) -> Image.Image:
    """Decode and sanity-check a generated image (blank/NaN outputs decode as flat black frames)."""
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
    except Exception as exc:  # noqa: BLE001
        raise ProviderError(f"ComfyUI returned an unreadable image: {exc}", retryable=True,
                            kind="invalid_output") from exc
    img = img.convert("RGB")
    if min(img.size) < 32:
        raise ProviderError(f"ComfyUI returned a tiny image {img.size}", retryable=False, kind="invalid_output")
    if max(ImageStat.Stat(img).stddev) < 2.0:
        raise ProviderError("ComfyUI returned a blank (flat) image", retryable=True, kind="invalid_output")
    return img


def _node_errors(resp: httpx.Response) -> str:
    try:
        d = resp.json()
    except ValueError:
        return resp.text[:400]
    errs = [f"{nid}: {e.get('message', '')} {', '.join(x.get('details', '') for x in e.get('errors', []))}".strip()
            for nid, e in (d.get("node_errors") or {}).items()]
    return "; ".join(errs) or str(d.get("error", d))[:400]


def _execution_error(status: dict[str, Any]) -> str:
    for kind, msg in status.get("messages", []):
        if kind == "execution_error":
            return f"{msg.get('node_type', '?')}: {msg.get('exception_message', '').strip()}"
    return "unknown error"
