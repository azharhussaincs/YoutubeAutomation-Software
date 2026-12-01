"""Best-effort hardware detection for local model routing. Never guesses: unknown stays unknown."""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from typing import Any

_cache: tuple[float, dict[str, Any]] | None = None


def _meminfo() -> dict[str, float]:
    out: dict[str, float] = {}
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                k, v = line.split(":", 1)
                if k in ("MemTotal", "MemAvailable"):
                    out[k] = round(int(v.split()[0]) / 1024 / 1024, 1)
    except OSError:
        pass
    return out


def _nvidia() -> list[dict[str, Any]]:
    if not shutil.which("nvidia-smi"):
        return []
    try:
        res = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.total,memory.free", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=5, check=True)
    except (OSError, subprocess.SubprocessError):
        return []
    gpus = []
    for line in res.stdout.strip().splitlines():
        name, total, free = (x.strip() for x in line.split(","))
        gpus.append({"vendor": "nvidia", "name": name, "vram_total_gb": round(float(total) / 1024, 1),
                     "vram_free_gb": round(float(free) / 1024, 1)})
    return gpus


def detect(max_age_s: float = 60) -> dict[str, Any]:
    global _cache
    if _cache and time.monotonic() - _cache[0] < max_age_s:
        return _cache[1]
    mem = _meminfo()
    gpus = _nvidia()
    info = {"cpu_count": os.cpu_count(), "ram_total_gb": mem.get("MemTotal"),
            "ram_available_gb": mem.get("MemAvailable"), "gpus": gpus, "cuda": bool(gpus),
            "vram_total_gb": max((g["vram_total_gb"] for g in gpus), default=0.0),
            "gpu_detection": "nvidia-smi" if shutil.which("nvidia-smi") else "none available"}
    _cache = (time.monotonic(), info)
    return info


def check_requirements(req: dict[str, Any], hw: dict[str, Any]) -> str | None:
    """Return a reason string if the requirements are NOT met, else None."""
    if not req:
        return None
    if req.get("gpu") and not hw["gpus"]:
        return "requires a GPU; none detected"
    if (vram := req.get("min_vram_gb")) and hw["vram_total_gb"] < float(vram):
        return f"requires {vram} GB VRAM; {hw['vram_total_gb']} GB detected"
    if (ram := req.get("min_ram_gb")) and hw["ram_total_gb"] is not None and hw["ram_total_gb"] < float(ram):
        return f"requires {ram} GB RAM; {hw['ram_total_gb']} GB detected"
    return None
