"""Deterministic shot-prompt construction.

The LLM writes only the shot-specific action and camera. Style, environment
and character identity blocks come verbatim from the bibles, so descriptions
cannot drift between scenes — the core of the consistency strategy.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from app.models import Character, Environment
from app.styles.registry import VisualStyle


def character_identity(c: Character) -> str:
    parts = [f"{c.name}"]
    for label, value in (
        ("appearance", c.appearance), ("clothing", c.clothing), ("colors", c.colors),
        ("age", c.age_category), ("consistency", c.consistency_notes),
    ):
        if value:
            parts.append(f"{label}: {value}")
    return "; ".join(parts)


def environment_block(e: Environment | None, continuity: dict[str, Any] | None = None) -> str:
    if e is None:
        return ""
    parts = [e.name, e.description]
    for label, value in (("lighting", e.lighting), ("time of day", e.time_of_day), ("weather", e.weather),
                         ("palette", e.palette)):
        if value and value.lower() != "n/a":
            parts.append(f"{label}: {value}")
    if continuity and continuity.get("notes"):
        parts.append(f"continuity: {continuity['notes']}")
    return "; ".join(p for p in parts if p)


def camera_block(camera: dict[str, Any]) -> str:
    return ", ".join(str(camera[k]) for k in ("shot_type", "movement", "lens") if camera.get(k))


@dataclass
class CompiledPrompt:
    prompt: str
    negative_prompt: str
    seed: int


def compile_shot_prompt(
    *,
    style: VisualStyle,
    action: str,
    camera: dict[str, Any],
    environment: Environment | None,
    continuity: dict[str, Any] | None,
    characters: Sequence[Character],
    base_seed: int,
) -> CompiledPrompt:
    blocks = [style.prompt_prefix]
    env = environment_block(environment, continuity)
    if env:
        blocks.append(f"Setting: {env}")
    for c in characters:
        blocks.append(f"Character: {character_identity(c)}")
    blocks.append(f"Action: {action}")
    cam = camera_block(camera)
    if cam:
        blocks.append(f"Camera: {cam}")
    # Seed: stable per primary character when present (identity), else per shot.
    seed = characters[0].seed if characters else base_seed
    return CompiledPrompt(prompt=". ".join(b.strip().rstrip(".") for b in blocks if b) + ".",
                          negative_prompt=style.negative_prompt, seed=int(seed) % (2**31))
